from django.db.models import CharField, F, OuterRef, QuerySet, Subquery
from django.db.models.functions import Cast
from reversion.models import Version

from main_app.models import Institution, Source
from users.models import User


def work_on_source() -> QuerySet[Version]:
    """
    The revisions in which someone worked on the source `OuterRef("pk")`:
    edited it, or added, edited or deleted one of its chants or sequences
    (issue #2304).

    Saving or deleting a chant or sequence also saves its source (to recount
    its chants), so every such edit made on the site leaves a revision of the
    source credited to whoever made it. Saves by management commands carry no
    user, so they don't count. Editing an institution in the admin snapshots
    every source it holds without changing them, so those revisions don't
    count either.
    """
    institution_revisions = Version.objects.get_for_model(Institution).values(
        "revision_id"
    )
    return (
        Version.objects.get_for_model(Source)
        .filter(
            object_id=Cast(OuterRef("pk"), CharField()),
            revision__user__isnull=False,
        )
        .exclude(revision_id__in=institution_revisions)
    )


def order_by_users_latest_edit(
    sources: QuerySet[Source], user: User
) -> QuerySet[Source]:
    """
    Order a user's sources by their latest work on the source or its chants
    and sequences, as the revision history records it, most recent first.
    Sources the user hasn't worked on follow, ordered by their own
    last-modified date.

    The source's own last-modified date and person can't be used: before
    #2304 was fixed, every chant save moved the date without changing the
    person.
    """
    # Revisions get `date_created` when a request starts and `id` when it
    # commits, so select the newest by recorded date and break ties by id.
    users_latest_revision = (
        work_on_source()
        .filter(revision__user=user)
        .order_by("-revision__date_created", "-revision_id")
        .values("revision__date_created")[:1]
    )
    return sources.annotate(users_latest_edit=Subquery(users_latest_revision)).order_by(
        F("users_latest_edit").desc(nulls_last=True), "-date_updated", "-pk"
    )
