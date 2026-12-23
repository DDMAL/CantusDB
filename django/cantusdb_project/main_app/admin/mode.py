from django import forms
from django.contrib import admin
from django.db.models import Count

from main_app.admin.base_admin import BaseModelAdmin
from main_app.models import Mode


@admin.register(Mode)
class ModeAdmin(BaseModelAdmin):
    """
    The list of allowed modes (#2023). Descriptions show as hover text on the
    chant page (#1118); legacy modes stay on their chants but aren't offered
    for others (#2232). A mode used by any chant can't be deleted.
    """

    list_display = ("value", "description", "legacy", "order", "chant_count")
    list_editable = ("description", "legacy", "order")
    list_filter = ("legacy",)
    search_fields = ("value", "description")
    ordering = ("order", "value")

    def has_delete_permission(self, request, obj=None):
        # A mode chants use can't be deleted (it's protected), and Django's
        # delete page would list every one of its chants (72,000+ for "8").
        if obj is not None and (obj.chants.exists() or obj.sequences.exists()):
            return False
        return super().has_delete_permission(request, obj)

    def get_actions(self, request):
        # "Delete selected" would also try to list every chant of each mode.
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def get_changelist_form(self, request, **kwargs):
        # One line per mode in the list; the full edit page keeps the big box.
        kwargs.setdefault(
            "widgets", {"description": forms.TextInput(attrs={"size": 50})}
        )
        return super().get_changelist_form(request, **kwargs)

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .annotate(chant_count=Count("chants", distinct=True))
        )

    @admin.display(description="Chants", ordering="chant_count")
    def chant_count(self, mode: Mode) -> int:
        return mode.chant_count
