"""Who a source credits for their work on it (#1807, #1796)."""

from collections import defaultdict

from typing import Optional

from django.db.models import Q, QuerySet

from main_app.models import Source

# The Source fields that credit users for their work on it. They have nothing
# to do with permissions (that's Source.current_editors).
SOURCE_CREDIT_FIELDS = (
    "inventoried_by",
    "full_text_entered_by",
    "melodies_entered_by",
    "description_entered_by",
    "proofreaders",
    "other_editors",
    "source_data_contributed_by",
)


def credited_users_filter(sources: Optional[QuerySet[Source]] = None) -> Q:
    """A filter on users credited on any of ``sources`` (default: any source)."""
    credited = Q()
    for field in SOURCE_CREDIT_FIELDS:
        links = getattr(Source, field).through.objects.all()
        if sources is not None:
            links = links.filter(source__in=sources)
        credited |= Q(id__in=links.values("user_id"))
    return credited


def published_source_credits() -> dict[int, dict[str, set[int]]]:
    """
    For every user credited on a published source, the IDs of those sources
    by credit field: {user_id: {"inventoried_by": {source_id, ...}, ...}}.
    """
    credits: dict[int, dict[str, set[int]]] = defaultdict(lambda: defaultdict(set))
    for field in SOURCE_CREDIT_FIELDS:
        through = getattr(Source, field).through
        for user_id, source_id in through.objects.filter(
            source__published=True
        ).values_list("user_id", "source_id"):
            credits[user_id][field].add(source_id)
    return credits
