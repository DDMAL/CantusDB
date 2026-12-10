from django.db.models import CharField, F, OuterRef, QuerySet, Subquery
from django.db.models.functions import Cast
from reversion.models import Version

from main_app.models import Source
from users.models import User


def order_by_users_latest_edit(
    sources: QuerySet[Source], user: User
) -> QuerySet[Source]:
    """
    Order a user's sources by their latest edit to the source or one of its
    chants or sequences, most recent first (issue #2304). Sources the user
    hasn't edited follow, ordered by their own last-modified date.

    The edits are read from the revision history, which records who made
    each save. Saving a chant or sequence also saves its source (to recount
    its chants), so every edit made on the site leaves a revision of the
    source credited to its editor. The source's own last-modified date and
    person can't be used: before #2304 was fixed, every chant save moved the
    date without changing the person. Saves by management commands carry no
    user, so they don't count for anyone.
    """
    # Revision ids grow with time, so the newest is found by walking the
    # (db, content type, object id, revision id) index backwards.
    users_latest_revision = (
        Version.objects.get_for_model(Source)
        .filter(object_id=Cast(OuterRef("pk"), CharField()), revision__user=user)
        .order_by("-revision_id")
        .values("revision__date_created")[:1]
    )
    return sources.annotate(users_latest_edit=Subquery(users_latest_revision)).order_by(
        F("users_latest_edit").desc(nulls_last=True), "-date_updated"
    )
