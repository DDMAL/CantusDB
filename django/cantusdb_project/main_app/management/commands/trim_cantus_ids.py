"""
Remove spaces before and after Cantus IDs (issue #2391).

Some chants and sequences have a Cantus ID such as " g01291 ", entered before
the forms trimmed it. With the spaces it doesn't match Cantus Index, so these
records show up in the not-in-Cantus-Index report and have no concordances.
Saving a chant or sequence now trims the ID; this command fixes the old ones.

Each changed record gets a "before" and an "after" revision in its history, so
it can be restored on its own. Only the Cantus ID is written: last-modified
dates and people stay as they were.

Usage:
    python manage.py trim_cantus_ids --dry-run      # report only
    python manage.py trim_cantus_ids
"""

import argparse
from typing import Any

import reversion  # type: ignore[import-untyped]
from django.core.management.base import BaseCommand
from django.db import transaction

from main_app.models import Chant, Sequence, Source

# spaces, tabs and line breaks (and non-breaking spaces) at either end
WHITESPACE_AT_EITHER_END = r"^[\s ]|[\s ]$"


class Command(BaseCommand):
    help = (
        "Remove spaces before and after the Cantus IDs of chants and sequences "
        "(#2391). Use --dry-run to list the changes without writing."
    )

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List the changes without writing any data.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        dry_run: bool = options["dry_run"]
        total = 0
        with transaction.atomic():
            for model in (Chant, Sequence):
                records = self._collect(model, lock=not dry_run)
                self._report(model, records)
                if not dry_run:
                    self._apply(model, records)
                total += len(records)
        if dry_run:
            self.stdout.write(
                f"\n{total} Cantus ID(s) would be trimmed. "
                "Nothing was changed (dry run)."
            )
        else:
            self.stdout.write(self.style.SUCCESS(f"\nTrimmed {total} Cantus ID(s)."))

    def _collect(self, model: type, lock: bool) -> list[Any]:
        records = model.objects.filter(cantus_id__regex=WHITESPACE_AT_EITHER_END)
        if lock:
            # Lock the rows so an edit made while this runs isn't overwritten.
            records = records.select_for_update(of=("self",))
        return [
            record
            for record in records.order_by("source_id", "id")
            if record.cantus_id != record.cantus_id.strip()
        ]

    def _report(self, model: type, records: list[Any]) -> None:
        name = model._meta.verbose_name_plural
        sources = Source.objects.select_related("holding_institution").in_bulk(
            {record.source_id for record in records}
        )
        self.stdout.write(f"\n{name}: {len(records)}")
        for record in records:
            source = sources.get(record.source_id)
            heading = source.short_heading if source else "no source"
            self.stdout.write(
                f"  {model._meta.verbose_name} {record.id} in {heading} "
                f"({record.source_id}) f. {record.folio or '?'}: "
                f"{record.cantus_id!r} -> {record.cantus_id.strip()!r}"
            )

    def _apply(self, model: type, records: list[Any]) -> None:
        # One pair of revisions per record: restoring a record from its history
        # reverts its whole revision, so a shared one would revert them all.
        for record in records:
            with reversion.create_revision():
                reversion.set_comment("trim_cantus_ids: before (issue #2391)")
                reversion.add_to_revision(record)
            record.cantus_id = record.cantus_id.strip()
            with reversion.create_revision():
                reversion.set_comment(
                    "trim_cantus_ids: spaces removed from the Cantus ID (issue #2391)"
                )
                reversion.add_to_revision(record)
        # bulk_update writes only the Cantus ID and skips save(), so the
        # records' and sources' last-modified dates are left alone.
        model.objects.bulk_update(records, ["cantus_id"], batch_size=500)
