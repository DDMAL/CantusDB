"""
Clean up chant modes as Anna set out in #2023 (comment of 24 Aug 2026):

- a star goes before the number, as the guidelines say ("8*" becomes "*8");
- letter modes go in brackets ("Gd" becomes "[Gd]"). They are kept for the
  inventories that use them (San Pietro B.79, Benedicamus Domino) but marked
  legacy, so they aren't offered for other chants (#2232);
- "7,8" becomes "7/8";
- lowercase modifiers become uppercase ("4t" becomes "4T");
- "M" (polyphony, not a mode) and the placeholders "todo"/"td" are removed;
- from Anna's answers of 14 Dec: "VIII"/"VII"/"Mode 8" become "8"/"7"/"8",
  "F major" becomes "[F]", and modes given as two in the manuscript
  ("2 - 1") become their own bracketed value ("[2-1]"); "?4" becomes "4?";
  "01", "02", "3.2" and "10" were positions typed into Mode: the mode is
  cleared and the value moves into Position if that is empty.

Values not listed here are left alone, including the ones still waiting on an
answer in #2023. They're listed at the end of every run.

Each changed chant gets two revisions, one with its mode before and one after,
so it can be restored from its own admin history without touching any other
chant. The changes are written with `bulk_update`, which skips the chant save
signals: they would recount each source's chants and bump its "last
modified" date for an edit no user made (#2304).

Modes no chant uses any more stay on the Mode list, marked legacy so they
aren't offered for any chant: each changed chant's "mode before" revision
points to its old Mode, and restoring that revision needs the Mode to exist.

Usage:
    python manage.py clean_up_modes --dry-run
    python manage.py clean_up_modes
"""

import argparse
from collections import Counter, defaultdict
from typing import Any, Optional

import reversion  # type: ignore[import-untyped]
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Max

from main_app.models import Chant, Mode, Sequence

STAR_FIRST = {
    "1*": "*1",
    "2*": "*2",
    "3*": "*3",
    "4*": "*4",
    "5*": "*5",
    "6*": "*6",
    "7*": "*7",
    "8*": "*8",
    "2T*": "*2T",
    "5T*": "*5T",
    "6T*": "*6T",
    "5*?": "*5?",
    "7*?": "*7?",
}

LETTER_MODES = [
    "G", "Gd", "Gc", "Ga", "Ge",
    "D", "Da", "DE", "DF", "DG",
    "E", "EE", "Ea", "Eb", "Ec", "EG",
    "F", "Fa", "Fc", "FC",
    "C", "CF", "c", "cd", "a", "ac", "ad",
    "4A", "5C", "8C",
]  # fmt: skip

EITHER = {"1,2": "1/2", "3,4": "3/4", "5,6": "5/6", "7,8": "7/8"}

CASE = {"4t": "4T", "4s": "4S", "R": "r", "?4": "4?"}

REMOVE = ["M", "todo", "td"]

# Anna's answers in #2023 (14 Dec 2026).
ROMAN_AND_WORDS = {"VIII": "8", "VII": "7", "Mode 8": "8"}
# "F major" may be outside the modal system, like the Benedicamus Domino
# chants: filed with the letter modes.
OUTSIDE_MODES = {"F major": "[F]"}
# Two modes really given in the manuscript (both are correct): kept as their
# own bracketed values for now, to be sorted out case by case.
TWO_IN_SOURCE = {"2 - 1": "[2-1]", "8 - 7": "[8-7]", "6-5": "[6-5]"}
# Positions typed into Mode by mistake: the mode is cleared, and the value
# moves into Position when the chant's Position is empty.
POSITIONS = ["01", "02", "3.2", "10"]

# old value -> new value; None removes the mode.
MAPPING: dict[str, Optional[str]] = {
    **STAR_FIRST,
    **{value: f"[{value}]" for value in LETTER_MODES},
    **EITHER,
    **CASE,
    **ROMAN_AND_WORDS,
    **OUTSIDE_MODES,
    **TWO_IN_SOURCE,
    **{value: None for value in REMOVE},
    **{value: None for value in POSITIONS},
}


def is_legacy(value: str) -> bool:
    """Bracketed letter modes stay on their chants but aren't offered."""
    return value.startswith("[")


class Command(BaseCommand):
    help = (
        "Clean up chant modes as agreed in #2023. Use --dry-run to list the "
        "changes without writing."
    )

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List the changes without writing any data.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        dry_run: bool = options["dry_run"]

        with transaction.atomic():
            changes = []  # (record, old value, new value or None)
            for model in (Chant, Sequence):
                records = model.objects.filter(
                    mode__value__in=MAPPING.keys()
                ).select_related("mode")
                if not dry_run:
                    # Lock the rows so an edit made while this runs isn't lost.
                    records = records.select_for_update(of=("self",))
                for record in records.order_by("source_id", "pk"):
                    old = record.mode.value
                    changes.append((record, old, MAPPING[old]))

            self._report(changes, dry_run)
            if changes and not dry_run:
                self._apply(changes)
            self._report_unresolved()

    def _report(self, changes: list, dry_run: bool) -> None:
        per_mapping: Counter = Counter()
        sources_per_mapping: dict = defaultdict(set)
        per_source: Counter = Counter()
        for record, old, new in changes:
            per_mapping[(old, new)] += 1
            sources_per_mapping[(old, new)].add(record.source_id)
            per_source[record.source_id] += 1

        for (old, new), count in sorted(
            per_mapping.items(), key=lambda item: (-item[1], item[0][0])
        ):
            shown = f'"{new}"' if new is not None else "no mode"
            if old in POSITIONS:
                shown += " (the value goes to Position if that is empty)"
            sources = sorted(sources_per_mapping[(old, new)])
            listed = ", ".join(str(source) for source in sources[:10])
            more = f" and {len(sources) - 10} more" if len(sources) > 10 else ""
            self.stdout.write(
                f'"{old}" -> {shown}: {count} chant(s), source(s) {listed}{more}'
            )

        if per_source:
            self.stdout.write("\nChants per source:")
            for source_id, count in per_source.most_common():
                self.stdout.write(f"  source {source_id}: {count}")

        targets = {new for _, _, new in changes if new is not None}
        missing = sorted(
            targets
            - set(
                Mode.objects.filter(value__in=targets).values_list("value", flat=True)
            )
        )
        if missing:
            verb = "Would add" if dry_run else "Added"
            self.stdout.write(
                f"\n{verb} to the Mode list: "
                + ", ".join(
                    f"{value}{' (legacy)' if is_legacy(value) else ''}"
                    for value in missing
                )
            )

        verb = "Would change" if dry_run else "Changed"
        self.stdout.write(
            self.style.SUCCESS(
                f"\n{verb} {len(changes)} chant(s) in {len(per_source)} source(s)."
            )
        )

    def _target_modes(self, changes: list) -> dict[str, Mode]:
        values = {new for _, _, new in changes if new is not None}
        modes = {mode.value: mode for mode in Mode.objects.filter(value__in=values)}
        next_order = (Mode.objects.aggregate(Max("order"))["order__max"] or 0) + 10
        for value in sorted(values - modes.keys()):
            modes[value] = Mode.objects.create(
                value=value, legacy=is_legacy(value), order=next_order
            )
            next_order += 10
        return modes

    def _apply(self, changes: list) -> None:
        modes = self._target_modes(changes)
        old_modes = {record.mode for record, _, _ in changes}
        # One pair of revisions per chant: restoring a chant from its history
        # reverts its whole revision, so a revision shared by every chant
        # would also revert all the others.
        for record, old, new in changes:
            with reversion.create_revision():
                reversion.set_comment("clean_up_modes: mode before (#2023)")
                reversion.add_to_revision(record)
            record.mode = modes[new] if new is not None else None
            if old in POSITIONS and not (record.position or "").strip():
                record.position = old
            with reversion.create_revision():
                reversion.set_comment("clean_up_modes: mode cleaned up (#2023)")
                reversion.add_to_revision(record)
        for model in (Chant, Sequence):
            records = [record for record, _, _ in changes if isinstance(record, model)]
            if records:
                model.objects.bulk_update(records, ["mode", "position"], batch_size=500)

        # Kept, not deleted: the "mode before" revisions above point to these
        # Modes, so restoring one needs them. Legacy keeps them out of every
        # dropdown.
        unused = [
            mode
            for mode in old_modes
            if not mode.chants.exists() and not mode.sequences.exists()
        ]
        Mode.objects.filter(pk__in=[mode.pk for mode in unused]).update(legacy=True)
        if unused:
            self.stdout.write(
                "No chant uses these any more; kept on the list as legacy so "
                "History can restore them: "
                + ", ".join(sorted(mode.value for mode in unused))
            )

    def _report_unresolved(self) -> None:
        """Legacy modes in use that this command doesn't map: still to decide."""
        unresolved = (
            Mode.objects.filter(legacy=True)
            .exclude(value__in=MAPPING.keys())
            .exclude(value__startswith="[")
            .order_by("value")
        )
        rows = [
            (mode.value, mode.chants.count() + mode.sequences.count())
            for mode in unresolved
        ]
        rows = [(value, count) for value, count in rows if count]
        if rows:
            self.stdout.write(
                "\nLeft as they are (not decided yet in #2023): "
                + ", ".join(f'"{value}" ({count})' for value, count in rows)
            )
