from typing import Any

import reversion  # type: ignore[import-untyped]
from django.conf import settings
from django.core.management.base import BaseCommand
from main_app.models import Source, Segment


class Command(BaseCommand):
    def handle(self, *args: Any, **options: Any) -> None:
        ccdb_segment = Segment.objects.get(id=settings.CCDB_SEGMENT_ID)
        canadian_sources = Source.objects.filter(holding_institution__country="Canada")
        for source in canadian_sources:
            # Commands run outside the revision middleware (issue #1659).
            with reversion.create_revision():
                source.segment_m2m.add(ccdb_segment)
                source.save()
                reversion.set_comment("populate_canadian_chant_db (issue #1659)")
