import csv
import io
import logging
import time
import zipfile

from concurrent.futures import (
    ThreadPoolExecutor,
    as_completed,
    TimeoutError as FuturesTimeoutError,
)
from datetime import timedelta
from typing import List, Dict, Any, Optional
from urllib.parse import quote

import reversion  # type: ignore[import-untyped]
from celery import shared_task, Task
from django.conf import settings
from django.contrib.postgres.aggregates import ArrayAgg
from django.core.files.base import ContentFile
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from cantusindex import get_json_from_ci_api
from main_app.cantus_id_merges import replace_merged_cantus_ids
from main_app.models import Chant, Sequence, Source
from main_app.models.data_check_config import DataCheckConfig
from main_app.models.data_check_report import DataCheckReport
from main_app.forms import BrowseChantsBulkEditFormset
from main_app.permissions import CustomAccessMixin, user_is_editor
from users.models import User

CI_WORKERS = 10
CI_REQUEST_DELAY = 0.2  # seconds between requests per worker, so we don't hammer CI
CI_BATCH_TIMEOUT = 4500  # overall seconds allotted to fetch CI genres for one check run


def _site_base_url() -> str:
    """
    The scheme+host to build report links against. Sourced from
    `CANTUSDB_HOST` (already used for ALLOWED_HOSTS/CSRF_TRUSTED_ORIGINS) so
    links point at whichever environment (production/staging) actually ran
    the check, instead of always pointing at production.
    """
    return f"https://{settings.CANTUSDB_HOST}"


logger = logging.getLogger(__name__)


def get_all_ci_ids() -> set[str] | None:
    """
    Fetches the full set of Cantus IDs from Cantus Index in a single request.
    Returns None if the request fails.
    """
    data = get_json_from_ci_api("/json-cids", timeout=30)
    if not isinstance(data, list):
        logger.error("Failed to fetch or parse Cantus Index /json-cids")
        return None

    return {
        entry["cid"] for entry in data if isinstance(entry, dict) and entry.get("cid")
    }


def check_cantus_ids_not_in_ci(chant_ids: Optional[List[int]] = None) -> dict:
    """
    Returns chants whose cantus_id does not exist in Cantus Index,
    split into published and unpublished. settings.RESERVED_CANTUS_IDS are skipped.
    """
    ci_ids = get_all_ci_ids()
    if ci_ids is None:
        return {
            "published": None,
            "unpublished": None,
            "error": "Failed to fetch CI IDs",
        }

    qs = (
        Chant.objects.filter(id__in=chant_ids)
        if chant_ids is not None
        else Chant.objects.all()
    )

    local_ids: set[str] = set(
        qs.exclude(cantus_id__isnull=True)
        .exclude(cantus_id="")
        .values_list("cantus_id", flat=True)
        .distinct()
    )

    invalid_ids = local_ids - ci_ids - settings.RESERVED_CANTUS_IDS

    base_qs = qs.filter(cantus_id__in=invalid_ids).select_related(
        "source__holding_institution", "genre"
    )
    return {
        "published": list(base_qs.filter(source__published=True).order_by("cantus_id")),
        "unpublished": list(
            base_qs.filter(source__published=False).order_by("cantus_id")
        ),
    }


def check_duplicate_folio_sequence(
    chant_ids: Optional[List[int]] = None,
    sequence_ids: Optional[List[int]] = None,
) -> dict:
    """
    Returns groups where (source, folio, sequence) is duplicated.
    Each row is one unique combination with a count of how many chants/sequences
    share it, plus the ids of the individual records so reviewers can look them up.
    """
    base_qs = (
        Chant.objects.filter(id__in=chant_ids)
        if chant_ids is not None
        else Chant.objects.all()
    )
    seq_qs = (
        Sequence.objects.filter(id__in=sequence_ids)
        if sequence_ids is not None
        else Sequence.objects.all()
    )

    chant_dups = list(
        base_qs.exclude(folio__isnull=True)
        .exclude(c_sequence__isnull=True)
        .values("source_id", "source__published", "folio", "c_sequence")
        .annotate(count=Count("id"), chant_ids=ArrayAgg("id", order_by="id"))
        .filter(count__gt=1)
        .order_by("source_id", "folio", "c_sequence")
    )
    seq_dups = list(
        seq_qs.exclude(folio__isnull=True)
        .exclude(s_sequence__isnull=True)
        .values("source_id", "source__published", "folio", "s_sequence")
        .annotate(count=Count("id"), sequence_ids=ArrayAgg("id", order_by="id"))
        .filter(count__gt=1)
        .order_by("source_id", "folio", "s_sequence")
    )
    published = [g for g in chant_dups if g["source__published"]] + [
        g for g in seq_dups if g["source__published"]
    ]
    unpublished = [g for g in chant_dups if not g["source__published"]] + [
        g for g in seq_dups if not g["source__published"]
    ]

    return {"published": published, "unpublished": unpublished}


def _fetch_ci_genre(cantus_id: str) -> tuple[str, Optional[str]]:
    """Fetch the genre for a single cantus_id from CI. Returns (cantus_id, genre_or_None)."""
    time.sleep(CI_REQUEST_DELAY)
    data = get_json_from_ci_api(f"/json-cid/{cantus_id}", timeout=10)
    if isinstance(data, dict) and data.get("info"):
        return cantus_id, data["info"].get("field_genre")
    if data is None:
        logger.warning("Failed to fetch CI genre for cantus_id=%s", cantus_id)
    return cantus_id, None


def check_cantus_ids_genre_mismatch(chant_ids: Optional[List[int]] = None) -> dict:
    """
    Returns chants where the genre stored in CantusDB does not match
    the genre CI has for the same cantus_id, split into published and unpublished.

    Uses 10 parallel workers to fetch CI genres efficiently.
    """
    qs = (
        Chant.objects.filter(id__in=chant_ids)
        if chant_ids is not None
        else Chant.objects.all()
    )

    ci_ids = get_all_ci_ids()
    if ci_ids is None:
        return {
            "published": None,
            "unpublished": None,
            "error": "Failed to fetch CI IDs",
        }

    # Collect distinct (cantus_id, local_genre) pairs, limited to IDs that exist in CI
    pairs = list(
        qs.exclude(cantus_id__isnull=True)
        .exclude(cantus_id="")
        .exclude(genre__isnull=True)
        .filter(cantus_id__in=ci_ids)
        .values_list("cantus_id", "genre__name")
        .distinct()
    )
    distinct_cids = {cid for cid, _ in pairs}

    # Fetch CI genres in parallel, bounded by an overall deadline so a slow
    # or unresponsive CI can't stall this check indefinitely
    ci_genres: dict[str, Optional[str]] = {}
    with ThreadPoolExecutor(max_workers=CI_WORKERS) as executor:
        futures = {executor.submit(_fetch_ci_genre, cid): cid for cid in distinct_cids}
        try:
            for future in as_completed(futures, timeout=CI_BATCH_TIMEOUT):
                cid, ci_genre = future.result()
                ci_genres[cid] = ci_genre
        except FuturesTimeoutError:
            logger.warning(
                "Genre mismatch check hit the %ss batch timeout; %d/%d cantus_ids were not checked",
                CI_BATCH_TIMEOUT,
                len(futures) - len(ci_genres),
                len(futures),
            )
            executor.shutdown(cancel_futures=True)

    # Determine mismatched (cantus_id, local_genre) pairs in Python. Iterate over
    # `pairs` directly (not a cid-keyed dict) so cantus_ids with more than one local
    # genre are checked against CI individually rather than collapsing to a single genre.
    mismatched_pairs = {
        (cid, local_genre)
        for cid, local_genre in pairs
        if ci_genres.get(cid) is not None and ci_genres[cid] != local_genre
    }

    if not mismatched_pairs:
        return {"published": [], "unpublished": []}

    # Narrow down with a single `cantus_id__in` lookup, then match the exact
    # (cantus_id, genre) pair in Python. Building a Q object with one OR clause per
    # mismatched pair (as before) creates a query with as many terms as there are
    # mismatches, which can balloon into hundreds of thousands of nodes and OOM on
    # a large dataset — a plain IN lookup stays a single cheap query regardless.
    mismatched_cids = {cid for cid, _ in mismatched_pairs}
    candidates = (
        qs.filter(cantus_id__in=mismatched_cids)
        .select_related("source__holding_institution", "genre")
        .order_by("cantus_id")
    )
    matches = [
        chant
        for chant in candidates.iterator(chunk_size=2000)
        if (chant.cantus_id, getattr(chant.genre, "name", None)) in mismatched_pairs
    ]

    return {
        "published": [c for c in matches if c.source.published],
        "unpublished": [c for c in matches if not c.source.published],
    }


def check_position_service_mismatch(chant_ids: Optional[List[int]] = None) -> dict:
    """
    Flags chants where position and service are inconsistent:
      - position "M" must only appear in Vespers (service V or V2)
      - position "B" must only appear in Lauds (service L)
    Split into published and unpublished.
    """
    qs = (
        Chant.objects.filter(id__in=chant_ids)
        if chant_ids is not None
        else Chant.objects.all()
    )

    invalid = qs.filter(
        Q(position="M") & (Q(service__isnull=True) | ~Q(service__name__in=["V", "V2"]))
        | Q(position="B") & (Q(service__isnull=True) | ~Q(service__name="L"))
    ).select_related("source__holding_institution", "genre", "service")

    return {
        "published": list(
            invalid.filter(source__published=True).order_by("position", "source_id")
        ),
        "unpublished": list(
            invalid.filter(source__published=False).order_by("position", "source_id")
        ),
    }


def check_blank_cantus_id(chant_ids: Optional[List[int]] = None) -> dict:
    """
    Returns chants with a blank or null cantus_id, split into published and unpublished.
    """
    qs = (
        Chant.objects.filter(id__in=chant_ids)
        if chant_ids is not None
        else Chant.objects.all()
    )
    invalid = qs.filter(Q(cantus_id__isnull=True) | Q(cantus_id="")).select_related(
        "source__holding_institution", "genre"
    )
    return {
        "published": list(invalid.filter(source__published=True).order_by("source_id")),
        "unpublished": list(
            invalid.filter(source__published=False).order_by("source_id")
        ),
    }


def check_blank_mode(chant_ids: Optional[List[int]] = None) -> dict:
    """
    Returns chants with a blank or null mode field, split into published and unpublished.
    """
    qs = (
        Chant.objects.filter(id__in=chant_ids)
        if chant_ids is not None
        else Chant.objects.all()
    )
    invalid = qs.filter(Q(mode__isnull=True) | Q(mode="")).select_related(
        "source__holding_institution", "genre"
    )
    return {
        "published": list(invalid.filter(source__published=True).order_by("source_id")),
        "unpublished": list(
            invalid.filter(source__published=False).order_by("source_id")
        ),
    }


def check_blank_invitatory_differentia(chant_ids: Optional[List[int]] = None) -> dict:
    """
    Returns invitatories (genre "I" or "IP") with a blank or null differentia field,
    split into published and unpublished.
    """
    qs = (
        Chant.objects.filter(id__in=chant_ids)
        if chant_ids is not None
        else Chant.objects.all()
    )
    invalid = (
        qs.filter(genre__name__in=["I", "IP"])
        .filter(Q(differentia__isnull=True) | Q(differentia=""))
        .select_related("source__holding_institution", "genre")
    )
    return {
        "published": list(
            invalid.filter(source__published=True).order_by(
                "source_id", "folio", "c_sequence"
            )
        ),
        "unpublished": list(
            invalid.filter(source__published=False).order_by(
                "source_id", "folio", "c_sequence"
            )
        ),
    }


# How long after the start of a run its merged Cantus IDs are replaced, at
# most; see run_data_checks.
MERGES_REPORTED_MARGIN = timedelta(hours=1)

FREQUENCY_DELTAS = {
    DataCheckConfig.Frequency.DAILY: timedelta(days=1),
    DataCheckConfig.Frequency.WEEKLY: timedelta(weeks=1),
    DataCheckConfig.Frequency.MONTHLY: timedelta(days=30),
}

CHECK_LABELS = {
    "cantus_ids_not_in_ci": "Cantus IDs not found in Cantus Index",
    "duplicate_folio_sequence": "Duplicate folio/sequence numbers",
    "genre_mismatch": "Genre mismatch with Cantus Index",
    "position_service_mismatch": "Position/service mismatch",
    "blank_cantus_id": "Blank Cantus ID",
    "blank_mode": "Blank mode",
    "blank_invitatory_differentia": "Blank differentia in invitatories (genre I or IP)",
}


MERGED_ID_COLUMNS = [
    "kind",
    "id",
    "link",
    "source",
    "published",
    "folio",
    "incipit",
    "cantus_id",
    "new_cantus_id",
    "chain",
    "merged",
    "note",
]


def _format_merged_ids_csv(rows: list[dict[str, Any]]) -> str:
    """One row per chant (or sequence) whose merged Cantus ID was replaced,
    or that needs a person because its ID was merged into more than one."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(MERGED_ID_COLUMNS)
    base = _site_base_url()
    for row in rows:
        path = "chant" if row["kind"] == "chant" else "sequence"
        values = {**row, "link": f"{base}/{path}/{row['id']}"}
        writer.writerow(
            [_csv_safe(values.get(column, "")) for column in MERGED_ID_COLUMNS]
        )
    return output.getvalue()


_FORMULA_TRIGGER_CHARS = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: Any) -> str:
    """
    Neutralize values that spreadsheet apps (Excel, Sheets, Numbers) could
    interpret as formulas when the CSV is opened, per OWASP CSV injection
    guidance. Contributor-editable fields (siglum, folio, genre, etc.) are
    free text and could start with a formula-trigger character.
    """
    text = "" if value is None else str(value)
    if text.startswith(_FORMULA_TRIGGER_CHARS):
        return f"'{text}"
    return text


def _format_check_csv(result: dict, check_key: Optional[str] = None) -> str:
    """
    CSV formatter for a single check's result: one row per item, with a
    `published` column (1/0) instead of separate published/unpublished
    sections. Handles both chant-style results (Chant model instances) and
    the duplicate_folio_sequence check's group dicts.
    """
    output = io.StringIO()
    writer = csv.writer(output)

    if "error" in result:
        writer.writerow(["error"])
        writer.writerow([result["error"]])
        return output.getvalue()

    sample = next(
        iter(result.get("published") or result.get("unpublished") or []), None
    )
    is_group_check = (
        check_key == "duplicate_folio_sequence"
        if check_key is not None
        else isinstance(sample, dict)
    )

    if is_group_check:
        writer.writerow(
            ["link", "source_id", "folio", "sequence", "count", "ids", "published"]
        )
        for published, items in (
            (1, result.get("published") or []),
            (0, result.get("unpublished") or []),
        ):
            for item in items:
                id_label = "chant_ids" if "chant_ids" in item else "sequence_ids"
                source_id = item.get("source_id")
                folio = item.get("folio")
                if id_label == "sequence_ids":
                    # Sequence-only sources (e.g. the Bower segment) have no
                    # chants, so SourceBrowseChantsView 404s; link to the
                    # source page instead, which does list sequences.
                    link_url = f"{_site_base_url()}/source/{source_id}/"
                else:
                    # Folio is free text; URL-quote it so it can't break out
                    # of the HYPERLINK formula's quoted URL argument.
                    link_url = f"{_site_base_url()}/source/{source_id}/chants/?folio={quote(str(folio), safe='')}"
                writer.writerow(
                    [
                        f'=HYPERLINK("{link_url}","{source_id}")',
                        _csv_safe(source_id),
                        _csv_safe(folio),
                        _csv_safe(item.get("c_sequence", item.get("s_sequence"))),
                        _csv_safe(item.get("count")),
                        _csv_safe(",".join(str(i) for i in item[id_label])),
                        published,
                    ]
                )
    else:
        show_position_service = check_key == "position_service_mismatch"
        writer.writerow(
            [
                "link",
                "source_id",
                "chant_id",
                "source",
                "folio",
                "cantus_id",
                "genre",
                *(["position", "service"] if show_position_service else ["mode"]),
                "published",
            ]
        )
        for published, items in (
            (1, result.get("published") or []),
            (0, result.get("unpublished") or []),
        ):
            for item in items:
                link_url = f"{_site_base_url()}/chant/{item.id}/"
                row = [
                    f'=HYPERLINK("{link_url}","{item.id}")',
                    _csv_safe(item.source_id),
                    _csv_safe(item.id),
                    # Current composed heading (institution siglum + shelfmark),
                    # not the frozen `siglum` column (#2025).
                    _csv_safe(item.source.short_heading),
                    _csv_safe(item.folio),
                    _csv_safe(item.cantus_id),
                    _csv_safe(getattr(item.genre, "name", "")),
                ]
                if show_position_service:
                    row += [
                        _csv_safe(item.position),
                        _csv_safe(getattr(item.service, "name", "")),
                    ]
                else:
                    row.append(_csv_safe(item.mode))
                row.append(published)
                writer.writerow(row)

    return output.getvalue()


@shared_task(name="cantusdb.run_data_checks")
def run_data_checks() -> None:
    if not settings.DATA_CHECKS_ENABLED:
        logger.info(
            "Data checks disabled in this environment "
            "(PROJECT_ENVIRONMENT=%s); skipping.",
            settings.PROJECT_ENVIRONMENT,
        )
        return

    config = DataCheckConfig.objects.order_by("-id").first()
    if config is None:
        return

    now = timezone.now()

    # Skip if not enough time has passed since the last run
    if config.last_run is not None:
        delta = FREQUENCY_DELTAS.get(config.frequency)
        if delta and now - config.last_run < delta:
            return

    # Determine which chants/sequences to check
    chant_ids = None
    sequence_ids = None
    if config.scope == DataCheckConfig.Scope.EDITED and config.last_run is not None:
        chant_ids = list(
            Chant.objects.filter(date_updated__gte=config.last_run).values_list(
                "id", flat=True
            )
        )
        sequence_ids = list(
            Sequence.objects.filter(date_updated__gte=config.last_run).values_list(
                "id", flat=True
            )
        )

    recipients = list(config.recipients.values_list("email", flat=True))
    if not recipients:
        logger.warning("Data check skipped: no recipients configured.")
        return

    # Replace Cantus IDs that Cantus Index has merged since the agreed date
    # first, so the checks below see the new IDs (#2197). The report lists
    # every replacement saved since an hour after the last completed run
    # started: that run made its own in its first minutes and reported them,
    # and a run that failed before its report didn't move last_run, so its
    # replacements are listed by the next one.
    merges = replace_merged_cantus_ids(
        since=config.last_run + MERGES_REPORTED_MARGIN if config.last_run else None
    )

    # Run all checks
    results = {
        "cantus_ids_not_in_ci": check_cantus_ids_not_in_ci(chant_ids),
        "duplicate_folio_sequence": check_duplicate_folio_sequence(
            chant_ids, sequence_ids
        ),
        "genre_mismatch": check_cantus_ids_genre_mismatch(chant_ids),
        "position_service_mismatch": check_position_service_mismatch(chant_ids),
        "blank_cantus_id": check_blank_cantus_id(chant_ids),
        "blank_mode": check_blank_mode(chant_ids),
        "blank_invitatory_differentia": check_blank_invitatory_differentia(chant_ids),
    }

    date_str = now.strftime("%Y-%m-%d")
    scope_note = (
        f"Scope: records edited since {config.last_run.strftime('%Y-%m-%d')}"
        if config.scope == DataCheckConfig.Scope.EDITED and config.last_run
        else "Scope: all records"
    )

    if merges["error"]:
        merge_note = (
            f"Merged Cantus IDs: {merges['error']} None were replaced this time."
        )
        if merges["replaced"]:
            merge_note += (
                f" {len(merges['replaced'])} record(s) replaced since the last "
                "run are listed in merged_cantus_ids_replaced.csv."
            )
    else:
        merge_note = (
            f"Merged Cantus IDs: replaced in {len(merges['replaced'])} record(s) "
            "since the last run "
            f"(merges since {settings.CANTUS_ID_MERGES_SINCE:%Y-%m-%d}); "
            "see merged_cantus_ids_replaced.csv."
        )
        if merges["needs_decision"]:
            merge_note += (
                f" {len(merges['needs_decision'])} record(s) use an ID merged "
                "into more than one ID and need a decision; see "
                "merged_cantus_ids_need_a_decision.csv."
            )

    email = EmailMessage(
        subject=f"CantusDB Data Check Report — {date_str}",
        body=(
            f"CantusDB Data Check Report — {date_str}\n{scope_note}\n\n"
            f"{merge_note}\n\nSee attached files for full results."
        ),
        to=recipients,
    )

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for key in CHECK_LABELS:
            zip_file.writestr(
                f"{key}.csv", _format_check_csv(results[key], check_key=key)
            )
        zip_file.writestr(
            "merged_cantus_ids_replaced.csv",
            _format_merged_ids_csv(merges["replaced"]),
        )
        if merges["needs_decision"]:
            zip_file.writestr(
                "merged_cantus_ids_need_a_decision.csv",
                _format_merged_ids_csv(merges["needs_decision"]),
            )
    zip_filename = f"data_check_report_{date_str}.zip"
    email.attach(zip_filename, zip_buffer.getvalue(), "application/zip")

    # Update last_run once the report is built, so a failure before this
    # re-runs the checks and re-lists the replaced IDs; and before sending, so
    # a mail failure doesn't trigger a re-run
    DataCheckConfig.objects.filter(pk=config.pk).update(last_run=now)

    try:
        DataCheckReport.objects.create(
            file=ContentFile(zip_buffer.getvalue(), name=zip_filename)
        )
    except Exception:
        logger.error("Failed to persist data check report.", exc_info=True)

    try:
        email.send()
    except Exception:
        logger.error("Failed to send data check report email.", exc_info=True)


PROOFREADING_LOCKED_BULK_EDIT_ERROR = (
    "This source was submitted for proofreading before your changes were "
    "saved, so they were not applied."
)


def _bulk_edit_locked_out(
    source_id: int, user_id: Optional[int], chant_ids: List[int]
) -> bool:
    """
    Re-check the proofreading lock when a queued bulk edit finally runs.

    The view authorises the edit when the request arrives, but the task can
    sit in the queue while the source is submitted and an editor corrects it;
    applying the stale edit then would overwrite those corrections (issue
    #1962). Must be called inside a transaction: the row lock taken here is
    held until the edit commits, so a submission racing the task waits
    behind it rather than slipping in between this check and the save.
    """
    # Lock the chants before the source. A single-chant edit locks its chant
    # and then the source (via the chant-count signal), so taking the source
    # first here would let the two deadlock; ordering by id keeps two bulk
    # edits from deadlocking on each other.
    list(
        Chant.objects.select_for_update()
        .filter(id__in=chant_ids)
        .order_by("id")
        .values_list("id", flat=True)
    )
    source = Source.objects.select_for_update().only("source_status").get(pk=source_id)
    if not CustomAccessMixin.source_locked_for_proofreading(source):
        return False
    user = User.objects.filter(pk=user_id).first()
    return user is None or not user_is_editor(user)


@shared_task(name="cantusdb.save_browse_chants_formset", bind=True)
def save_browse_chants_formset(
    self: Task,
    data: Dict[str, Any],
    chant_ids: List[int],
    source_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> Dict[str, Any]:
    self.update_state(state="PROCESSING")
    chants = Chant.objects.filter(id__in=chant_ids)
    user = User.objects.filter(pk=user_id).first() if user_id is not None else None
    formset = BrowseChantsBulkEditFormset(data=data, queryset=chants, user=user)
    text_warnings: list[dict[str, Any]] = []
    with transaction.atomic():
        if source_id is not None and _bulk_edit_locked_out(
            source_id, user_id, chant_ids
        ):
            return {
                "non_form_errors": [{"message": PROOFREADING_LOCKED_BULK_EDIT_ERROR}],
                "form_errors": [],
                "error_count": 1,
                "text_warnings": [],
            }
        if formset.is_valid():
            # The revision middleware only runs for web requests, so record
            # the bulk edit in the chants' history here.
            with reversion.create_revision():
                formset.save()
                if user is not None:
                    reversion.set_user(user)
                reversion.set_comment("Bulk edit")
            text_warnings = [
                {"form_num": form_num, **problem}
                for form_num, form in enumerate(formset.forms)
                for problem in form.text_problems
            ]
    non_form_errors = formset.non_form_errors().get_json_data(escape_html=True)
    form_errors = []
    for form_num, errors in enumerate(formset.errors):
        if errors:
            json_errors = errors.get_json_data(escape_html=True)
            form_errors.extend(
                [
                    (form_num, field, err[0]["message"])
                    for field, err in json_errors.items()
                ]
            )
    return {
        "non_form_errors": non_form_errors,
        "form_errors": form_errors,
        "error_count": formset.total_error_count(),
        "text_warnings": text_warnings,
    }
