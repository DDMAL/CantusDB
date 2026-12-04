from typing import Any

import reversion  # type: ignore[import-untyped]
from django.conf import settings
from django.core.management.base import BaseCommand
from main_app.models import Source, Segment


class Command(BaseCommand):
    def handle(self, *args: Any, **options: Any) -> None:
        ccdb_segment = Segment.objects.get(id=settings.CCDB_SEGMENT_ID)
        # only sources not in the segment yet, so a rerun changes nothing
        canadian_sources = Source.objects.filter(
            holding_institution__country="Canada"
        ).exclude(segment_m2m=ccdb_segment)
        for source in canadian_sources:
            # Commands run outside the revision middleware (issue #1659).
            # Adding a segment doesn't need save(), which would also reset the
            # source's last-modified date.
            with reversion.create_revision(manage_manually=True):
                source.segment_m2m.add(ccdb_segment)
                reversion.add_to_revision(source)
                reversion.set_comment("populate_canadian_chant_db (issue #1659)")
