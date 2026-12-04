from django.conf import settings
from django.contrib import admin
from django.db.models import Count
from django.urls import reverse
from django.utils.html import format_html, format_html_join

from main_app.admin.base_admin import BaseModelAdmin, READ_ONLY
from main_app.forms import AdminNotationForm
from main_app.models import Notation


@admin.register(Notation)
class NotationAdmin(BaseModelAdmin):
    search_fields = ("name",)
    form = AdminNotationForm
    list_display = ("name", "source_count")
    readonly_fields = READ_ONLY + ("used_by",)

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(num_sources=Count("sources"))

    @admin.display(description="Sources", ordering="num_sources")
    def source_count(self, obj):
        return obj.num_sources

    @admin.display(description="Used by")
    def used_by(self, obj):
        # Each notation is used by a few sources at most, so list them all,
        # flagging any that aren't in the Clavis Sequentiarum (#2214).
        if obj.pk is None:
            return "-"
        sources = obj.sources.select_related("holding_institution").prefetch_related(
            "segment_m2m"
        )
        if not sources:
            return "No sources"
        return format_html_join(
            format_html("<br>"),
            '<a href="{}">{}</a>{}',
            (
                (
                    reverse("admin:main_app_source_change", args=[source.pk]),
                    source.short_heading,
                    (
                        ""
                        if any(
                            segment.id == settings.BOWER_SEGMENT_ID
                            for segment in source.segment_m2m.all()
                        )
                        else " (not a Clavis Sequentiarum source)"
                    ),
                )
                for source in sources
            ),
        )
