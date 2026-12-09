"""Save nothing from a request that ends in a server error (#2020)."""

from collections.abc import Callable

from django.db import transaction
from django.http import HttpRequest, HttpResponse
from reversion.middleware import RevisionMiddleware


class RollbackOnServerErrorRevisionMiddleware(RevisionMiddleware):
    """
    django-reversion's middleware, but a 5xx response rolls back the request.

    The parent wraps every editing request (anything but GET, HEAD and
    OPTIONS) in a transaction. Django turns an exception raised in a view into
    a 500 response before the response reaches this middleware, so the parent
    sees an ordinary response and commits: whatever the view had saved before
    it failed stays saved, while the editor is shown an error. They then
    redo the edit, which can leave duplicates behind.

    Marking the transaction for rollback on a 5xx response makes an error
    page mean that nothing was saved. Messages the request queued, such as
    "Chant updated successfully!", are dropped with it, so the next page
    doesn't report an edit that was undone.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        def rollback_on_server_error(request: HttpRequest) -> HttpResponse:
            response = get_response(request)
            # Only editing requests run inside the parent's transaction; any
            # other open transaction (a test's, say) isn't ours to roll back.
            if response.status_code >= 500 and self.request_creates_revision(request):
                transaction.set_rollback(True)
                drop_queued_messages(request)
            return response

        super().__init__(rollback_on_server_error)


def drop_queued_messages(request: HttpRequest) -> None:
    """
    Forget the messages `request` added. Messages left over from earlier
    requests stay, to be shown on the next page.
    """
    storage = getattr(request, "_messages", None)
    # Django's message storage keeps the messages added during this request
    # in `_queued_messages` until the response is sent; it has no public way
    # to discard them.
    if storage is not None:
        storage._queued_messages = []
