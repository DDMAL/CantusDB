from django.db.models import Case, F, OuterRef, QuerySet, Subquery, When
from django.db.models.functions import Greatest

from main_app.models import Chant, Sequence, Source
from users.models import User


def order_by_users_latest_edit(
    sources: QuerySet[Source], user: User
) -> QuerySet[Source]:
    """
    Order a user's sources by the last time they edited the source or one of
    its chants or sequences, most recent first.

    A chant edit doesn't change its source's own last-modified date (issue
    #2304), and it's credited to whoever made it: editing chants moves a
    source up for that person only. Sources the user hasn't edited follow,
    ordered by their own last-modified date.
    """

    def latest_edit_of(model: type[Chant] | type[Sequence]) -> Subquery:
        return Subquery(
            model.objects.filter(source=OuterRef("pk"), last_updated_by=user)
            .order_by("-date_updated")
            .values("date_updated")[:1]
        )

    # Postgres's GREATEST skips nulls, so it's null only if none apply.
    return sources.annotate(
        users_latest_edit=Greatest(
            Case(When(last_updated_by=user, then=F("date_updated"))),
            latest_edit_of(Chant),
            latest_edit_of(Sequence),
        )
    ).order_by(F("users_latest_edit").desc(nulls_last=True), "-date_updated")
