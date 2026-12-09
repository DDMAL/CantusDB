"""Save nothing from a request that ends in a server error (#2020)."""

from collections.abc import Callable

from django.db import connection, transaction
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
    page mean that nothing was saved.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        def rollback_on_server_error(request: HttpRequest) -> HttpResponse:
            response = get_response(request)
            # Only editing requests run inside the parent's transaction
            if response.status_code >= 500 and connection.in_atomic_block:
                transaction.set_rollback(True)
            return response

        super().__init__(rollback_on_server_error)
