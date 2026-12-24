"""
Keep two chants from ending up on the same folio and sequence of a source
(#2253) when saves happen at the same time.

Each form checks that the folio/sequence is free before saving, but two
requests for the same source (a double-clicked Save, a page submitted twice
while slow, a bulk edit running alongside) could both pass that check before
either had saved. Production had pairs of identical chants created 0–3
seconds apart. Locking the source row makes those saves take turns: the
second waits until the first has saved, then its check sees that chant.
"""

from typing import Iterable

from main_app.models import Source


def lock_sources(source_ids: Iterable[int]) -> None:
    """
    Lock the given sources' rows until the current transaction ends. Must be
    called inside `transaction.atomic()`, before the folio/sequence check.
    Sources are locked in id order so two saves can't wait on each other.
    """
    list(
        Source.objects.select_for_update()
        .filter(pk__in=list(source_ids))
        .order_by("pk")
        .values_list("pk", flat=True)
    )
