"""
Suggest people for a source's "Proofread by" and "Other editors" fields,
from the work recorded on the source's chants (see issue #2149).
"""

from collections import Counter
from typing import Iterable, Union

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import CharField
from django.db.models.functions import Cast
from reversion.models import Version  # type: ignore[import-untyped]

from main_app.models import Chant, Sequence, Source
from main_app.segments import is_sequence_source


def _count_people(pairs: Iterable[tuple], already_listed: set[int]) -> list[tuple]:
    """
    Turn distinct (user id, chant id) rows into people and chant counts,
    most chants first, leaving out people the field already lists.
    """
    counts = Counter(
        user_id
        for user_id, _ in pairs
        if user_id is not None and user_id not in already_listed
    )
    users = get_user_model().objects.in_bulk(counts.keys())
    return sorted(
        (
            (users[user_id], count)
            for user_id, count in counts.items()
            # A user deleted since the ids were read has nothing to suggest.
            if user_id in users
            # Chants migrated from OldCantus are credited to a generic admin
            # account rather than the person who did the work.
            and (users[user_id].full_name or "").strip().lower()
            != settings.GENERIC_ADMIN_FULL_NAME
        ),
        key=lambda person: (-person[1], str(person[0]).lower()),
    )


def suggest_source_contributors(source: Source) -> dict[str, list[tuple]]:
    """
    For each of the source's "proofreaders" and "other_editors" fields, list
    `(user, number of chants)` for the people who did that work on the
    source's chants but aren't in the field yet.

    - Proofreaders come from each chant's "Proofread by".
    - Editors are whoever created a chant, last saved it, or appears in its
      revision history. Chants imported without a history only count the
      first two.
    - The generic admin account that migrated chants are credited to is
      never suggested.
    """
    model: type[Union[Chant, Sequence]] = (
        Sequence if is_sequence_source(source) else Chant
    )
    chants = model.objects.filter(source=source)
    model_name = model._meta.model_name

    proofread = (
        model.proofread_by.through.objects.filter(**{f"{model_name}__source": source})
        .values_list("user_id", f"{model_name}_id")
        .distinct()
    )

    chant_ids_as_text = chants.annotate(
        id_text=Cast("id", output_field=CharField())
    ).values("id_text")
    created = chants.values_list("created_by_id", "id")
    last_saved = chants.values_list("last_updated_by_id", "id")
    in_history = (
        Version.objects.get_for_model(model)
        .filter(object_id__in=chant_ids_as_text)
        .values_list("revision__user_id", "object_id")
        # Version's default ordering would keep one row per revision.
        .order_by()
        .distinct()
    )
    # A set counts each chant once per person, whichever of the three records
    # it shows up in; the revision history stores chant ids as text.
    edited = (
        set(created)
        | set(last_saved)
        | {(user_id, int(chant_id)) for user_id, chant_id in in_history}
    )

    return {
        "proofreaders": _count_people(
            proofread, set(source.proofreaders.values_list("id", flat=True))
        ),
        "other_editors": _count_people(
            edited, set(source.other_editors.values_list("id", flat=True))
        ),
    }
