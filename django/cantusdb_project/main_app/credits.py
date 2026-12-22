"""The people credited on a source, in the order they were added.

A many-to-many field has no order of its own, so `source.proofreaders.all()` can
come back in any order: PostgreSQL 17 returned some of them differently from 14
(#2423). The link table's row id records the order the names were added, which is
the order the site has been showing, so we read the links in that order.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from main_app.models import Source
    from users.models import User

CREDIT_FIELDS = (
    "inventoried_by",
    "full_text_entered_by",
    "melodies_entered_by",
    "description_entered_by",
    "proofreaders",
    "other_editors",
    "source_data_contributed_by",
)


def _links(source: "Source", field_name: str):  # type: ignore[no-untyped-def]
    if field_name not in CREDIT_FIELDS:
        raise ValueError(f"{field_name} is not a credit field of Source")
    through = source._meta.get_field(field_name).remote_field.through
    return through.objects.filter(source_id=source.pk).order_by("id")


def credited_in_order(source: "Source", field_name: str) -> list["User"]:
    """Users credited in one of the source's people fields, first added first."""
    if source.pk is None:
        return []
    return [link.user for link in _links(source, field_name).select_related("user")]


def credited_ids_in_order(source: "Source", field_name: str) -> list[int]:
    """The ids of those users, first added first."""
    if source.pk is None:
        return []
    return list(_links(source, field_name).values_list("user_id", flat=True))
