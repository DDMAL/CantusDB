from typing import Any, Dict

from django.views.generic import DetailView
from main_app.models import Notation, Source
from main_app.permissions import CustomAccessMixin


class NotationDetailView(CustomAccessMixin, DetailView):  # type: ignore[type-arg]
    """
    Lists the sources that use a Clavis Sequentiarum notation term.

    The terms aren't cleaned up yet, so they're kept off public pages: the
    source and chant sidebars don't show the notation (#1995, #2307), and this
    page is only for editors, global viewers and superusers. For now it's
    reached from "View on site" on a notation's admin page (which also lists
    its sources, #2214). Once the terms are cleaned up and the notation is
    shown again on Sequence Database sources, those links can point here.
    """

    model = Notation
    context_object_name = "notation"
    template_name = "notation_detail.html"

    def test_func(self) -> bool:
        return self.user_is_editor or self.user_is_global_viewer

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        notation = self.get_object()
        if self.user.is_superuser or self.user_is_global_viewer:
            sources = Source.objects.all()
        else:
            sources = self.published_and_assigned_sources
        sources = sources.filter(notation=notation).select_related(
            "holding_institution"
        )
        sources = sources.order_by("holding_institution__siglum", "shelfmark")
        context["sources"] = sources

        return context
