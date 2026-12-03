"""
Cantus IDs that Cantus Index has merged into another one (issue #2197).

Cantus Index lists every merge at /json-merged-chants: an old Cantus ID, the
ID it was merged into, and the date. Some merges were later merged again
(A into B, then B into C), so each old ID is followed to the ID it ends up as.
A few old IDs were merged into more than one ID; those need a person.

Used by the audit_merged_cantus_ids command (a report of every record that
still uses a merged ID) and by the data checks, which replace the IDs of
merges made since settings.CANTUS_ID_MERGES_SINCE. Earlier merges are left
for the editors: some old IDs were reused on purpose. Records whose ID was
merged into more than one ID, at any date, are never changed; the data checks
list them every week for the editors to review.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Optional

import reversion  # type: ignore[import-untyped]
from django.conf import settings
from django.db import transaction
from reversion.models import Version  # type: ignore[import-untyped]

from cantusindex import get_merged_cantus_ids
from main_app.models import Chant, Sequence, Source

# The list is about 170 KB; Cantus Index can take a while to send it.
FETCH_TIMEOUT = 60

# Each replacement saves two revisions with these comments; the report is
# built from them (see replacements_since).
BEFORE_COMMENT = "Merged Cantus ID: before (issue #2197)"
REPLACED_COMMENT = "Merged Cantus ID replaced from Cantus Index (issue #2197)"

MODELS = ((Chant, "chant", "c_sequence"), (Sequence, "sequence", "s_sequence"))


@dataclass
class Merge:
    old: str
    # the ID(s) Cantus Index merged `old` into, with the date of each merge
    new: dict[str, str] = field(default_factory=dict)

    @property
    def ambiguous(self) -> bool:
        return len(self.new) > 1


def _merge_date(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(value))
    except ValueError:  # e.g. "0000-00-00"
        return None


def read_merges(events: list[Any], since: Optional[date] = None) -> dict[str, Merge]:
    """Group Cantus Index's merge events by old Cantus ID; with `since`, keep
    only merges made on or after that date."""
    merges: dict[str, Merge] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        old = str(event.get("old") or "").strip()
        new = str(event.get("new") or "").strip()
        if not old or not new or old == new:
            continue
        if since is not None:
            made = _merge_date(event.get("date"))
            if made is None or made < since:
                continue
        merge = merges.setdefault(old, Merge(old))
        merge.new[new] = str(event.get("date") or "")
    return merges


def follow(old: str, merges: dict[str, Merge]) -> tuple[list[str], str]:
    """
    Follow `old` through later merges to the ID it ends up as.

    Returns the chain of IDs (starting with `old`) and a note: "" when the
    chain ends at a single ID, otherwise why it stops early (an ID merged into
    more than one ID, or a loop).
    """
    chain = [old]
    while chain[-1] in merges:
        merge = merges[chain[-1]]
        if merge.ambiguous:
            options = ", ".join(sorted(merge.new))
            return chain, f"{merge.old} was merged into more than one ID ({options})"
        (next_id,) = merge.new
        if next_id in chain:
            return chain, "the merges form a loop"
        chain.append(next_id)
    return chain, ""


def records_using(
    merges: dict[str, Merge], include_sequences: bool, source_id: Optional[int] = None
) -> list[dict[str, Any]]:
    """Every chant (and sequence) whose Cantus ID is an old ID in `merges`,
    with the ID it should become ("" when someone has to choose)."""
    rows = []
    for model, kind, order_field in MODELS if include_sequences else MODELS[:1]:
        records = model.objects.filter(cantus_id__in=list(merges))
        if source_id is not None:
            records = records.filter(source_id=source_id)
        for record in records.values(
            "id", "cantus_id", "folio", order_field, "incipit", "source_id"
        ):
            rows.append(_row(kind, record, order_field, merges))
    return _add_sources(rows)


def _row(
    kind: str,
    record: dict[str, Any],
    order_field: str,
    merges: dict[str, Merge],
    new_cantus_id: Optional[str] = None,
) -> dict[str, Any]:
    """A report row for a record whose Cantus ID is `record["cantus_id"]`.
    `new_cantus_id` is the ID it was given, for a record already replaced."""
    old = record["cantus_id"]
    chain, note = follow(old, merges)
    if new_cantus_id is None:
        new_cantus_id = "" if note else chain[-1]
    else:
        note = ""
        if chain[-1] != new_cantus_id:
            # Cantus Index couldn't be reached, or has changed the merge since
            chain = [old, new_cantus_id]
    merge = merges.get(old)
    return {
        "kind": kind,
        "id": record["id"],
        "source_id": record["source_id"],
        "folio": record["folio"] or "",
        "order": record[order_field] or "",
        "incipit": record["incipit"] or "",
        "cantus_id": old,
        "new_cantus_id": new_cantus_id,
        "chain": " → ".join(chain),
        "merged": ", ".join(sorted(set(merge.new.values()))) if merge else "",
        "note": note,
    }


def _add_sources(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sources = Source.objects.select_related("holding_institution").in_bulk(
        {row["source_id"] for row in rows}
    )
    for row in rows:
        source = sources.get(row["source_id"])
        row["source"] = source.short_heading if source else ""
        row["published"] = bool(source and source.published)
    rows.sort(key=lambda row: (row["cantus_id"], row["source"], row["kind"], row["id"]))
    return rows


def replacements_since(
    since: Optional[datetime], merges: dict[str, Merge]
) -> list[dict[str, Any]]:
    """
    Every record whose merged Cantus ID was replaced after `since` (every one,
    without it), read from the revisions saved with each replacement.

    The data checks report these rather than what their own run changed: the
    revisions are saved with the changes, so if a run fails before its report
    is built, the next report still lists them.
    """
    rows = []
    for model, kind, order_field in MODELS:
        replaced = Version.objects.get_for_model(model).filter(
            revision__comment=REPLACED_COMMENT
        )
        if since is not None:
            replaced = replaced.filter(revision__date_created__gt=since)
        replaced_versions = list(replaced)
        if not replaced_versions:
            continue
        befores: dict[str, list[Version]] = {}
        for version in Version.objects.get_for_model(model).filter(
            revision__comment=BEFORE_COMMENT,
            object_id__in={version.object_id for version in replaced_versions},
        ):
            befores.setdefault(version.object_id, []).append(version)
        for version in replaced_versions:
            # the "before" revision is saved just ahead of its "after" one
            before = max(
                (
                    candidate
                    for candidate in befores.get(version.object_id, [])
                    if candidate.revision_id < version.revision_id
                ),
                key=lambda candidate: candidate.revision_id,
                default=None,
            )
            if before is None:
                continue
            after = version.field_dict
            record = {**after, "cantus_id": before.field_dict["cantus_id"]}
            rows.append(_row(kind, record, order_field, merges, after["cantus_id"]))
    return _add_sources(rows)


def replace_merged_cantus_ids(since: Optional[datetime] = None) -> dict[str, Any]:
    """
    Replace the Cantus IDs of merges made since settings.CANTUS_ID_MERGES_SINCE.

    Each changed record gets its own "before" and "after" revision, and only
    the Cantus ID is written, so last-modified dates stay as they were.
    Returns the records replaced after `since` (by this run or an earlier
    one), those that need a person (merged into more than one ID) and an
    error message if Cantus Index couldn't be reached.
    """
    events = get_merged_cantus_ids(timeout=FETCH_TIMEOUT)
    if not events:
        return {
            "replaced": replacements_since(since, {}),
            "needs_decision": [],
            "error": "Couldn't get the list of merged Cantus IDs from Cantus Index.",
        }
    include_sequences = settings.CANTUS_ID_MERGES_INCLUDE_SEQUENCES

    # An ID Cantus Index has merged into more than one ID, at any date, is
    # never replaced automatically: every record using one is listed for the
    # editors to review, each week until it's fixed.
    all_merges = read_merges(events)
    ambiguous = {old: merge for old, merge in all_merges.items() if merge.ambiguous}
    needs_decision = records_using(ambiguous, include_sequences)

    recent = {
        old: merge
        for old, merge in read_merges(
            events, since=settings.CANTUS_ID_MERGES_SINCE
        ).items()
        if old not in ambiguous
    }
    replaced = []
    for row in records_using(recent, include_sequences):
        if not row["new_cantus_id"]:
            continue
        if row["new_cantus_id"] in ambiguous:
            # the merge leads to an ID that was itself merged two ways
            target = ambiguous[row["new_cantus_id"]]
            options = ", ".join(sorted(target.new))
            row["note"] = (
                f"{row['new_cantus_id']} was merged into more than one ID ({options})"
            )
            row["new_cantus_id"] = ""
            needs_decision.append(row)
        else:
            replaced.append(row)

    with transaction.atomic():
        for model, kind in ((Chant, "chant"), (Sequence, "sequence")):
            # the ID each record had when it was read, and the ID it becomes
            targets = {
                row["id"]: (row["cantus_id"], row["new_cantus_id"])
                for row in replaced
                if row["kind"] == kind
            }
            if not targets:
                continue
            # lock the rows, and skip any whose ID changed since they were read
            records = [
                record
                for record in model.objects.select_for_update().filter(id__in=targets)
                if record.cantus_id == targets[record.id][0]
            ]
            for record in records:
                with reversion.create_revision():
                    reversion.set_comment(BEFORE_COMMENT)
                    reversion.add_to_revision(record)
                record.cantus_id = targets[record.id][1]
                with reversion.create_revision():
                    reversion.set_comment(REPLACED_COMMENT)
                    reversion.add_to_revision(record)
            # bulk_update writes only the Cantus ID and skips save(), so the
            # records' and sources' last-modified dates are left alone
            model.objects.bulk_update(records, ["cantus_id"], batch_size=500)
    return {
        "replaced": replacements_since(since, recent),
        "needs_decision": needs_decision,
        "error": None,
    }
