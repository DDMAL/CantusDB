"""Merge the two Worcester F. 160 inventories into one source (issue #1952).

The facsimile inventory (123646) numbers chants by facsimile page and keeps
the manuscript folio in "Addendum". The hymnal inventory (123647) numbers
them by folio and keeps the page in "Addendum" as "P: 200". Anna's plan of
24 July 2026 merges both into source 1000555 in three steps, each one run
of this command. Chants are moved, not copied, so they keep their IDs,
links and edit history.

- ``move-facsimile``: move every facsimile chant into the new source. The
  page moves to "content structure", the folio from "Addendum" into
  "folio".
- ``move-hymnal-pages`` (after Anna has corrected those): move the hymnal
  chants that have a facsimile page into the new source, the page going to
  "content structure". A chant whose twin is already there (same folio and
  Cantus ID, and the same page or the one before or after) stays where it
  is; if its incipit differs, it is added to the twin's indexing notes.
- ``move-hymnal-rest`` (after Anna has proofread those): move the hymnal
  chants with no facsimile page (the hymnary and additamenta).

A hymnal chant whose folio and sequence are already taken in the new source
stays in the hymnal, listed for Anna to place by hand. Every step previews
with ``--dry-run``; a real run needs ``--expected-total`` to equal the dry
run's count.
"""

import argparse
import re
from collections import defaultdict
from types import SimpleNamespace
from typing import Optional

import reversion  # type: ignore[import-untyped]
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from main_app.models import Chant, Source
from main_app.signals import update_source_chant_count, update_source_melody_count

FACSIMILE_SOURCE_ID = 123646
HYMNAL_SOURCE_ID = 123647
TARGET_SOURCE_ID = 1000555

STEPS = ("move-facsimile", "move-hymnal-pages", "move-hymnal-rest")
# The hymnal inventory's Addendum holds the facsimile page as "P: 200"
HYMNAL_PAGE_RE = re.compile(r"^P:\s*(\S+)$")
# Pending Anna's OK on the wording (#1952)
HYMNAL_NOTE = "Hymnal: {incipit}"

Slot = tuple[Optional[str], Optional[int]]


def hymnal_page(addendum: Optional[str]) -> Optional[str]:
    """The facsimile page in a hymnal chant's Addendum, or None."""
    match = HYMNAL_PAGE_RE.match((addendum or "").strip())
    return match.group(1) if match else None


def next_to(page_a: Optional[str], page_b: Optional[str]) -> bool:
    """Whether two numbered pages are one apart ("123" and "124")."""
    if not (page_a or "").isdigit() or not (page_b or "").isdigit():
        return False
    return abs(int(page_a) - int(page_b)) == 1  # type: ignore[arg-type]


def same_incipit(a: Optional[str], b: Optional[str]) -> bool:
    """
    Whether two incipits say the same thing, ignoring case, spaces and
    punctuation. Two cues ("Alleluia*") must match exactly; otherwise the
    shorter only has to start the longer ("Stabunt justi" and "Stabunt justi
    in magna").
    """
    letters_a = re.sub(r"[^a-z]", "", (a or "").lower())
    letters_b = re.sub(r"[^a-z]", "", (b or "").lower())
    # An empty incipit starts every other one, so it only matches another
    # empty one
    if not letters_a or not letters_b:
        return letters_a == letters_b
    if (a or "").strip().endswith("*") and (b or "").strip().endswith("*"):
        return letters_a == letters_b
    shorter, longer = sorted((letters_a, letters_b), key=len)
    return longer.startswith(shorter)


class Command(BaseCommand):
    help = (
        "Merge the Worcester F. 160 facsimile and hymnal inventories into one "
        "source (issue #1952), one step at a time: "
        + ", ".join(STEPS)
        + ". Run each step with --dry-run first."
    )

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("step", choices=STEPS)
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List what the step would do without changing anything.",
        )
        parser.add_argument(
            "--expected-total",
            type=int,
            help="Required for a real run: the number of chants the dry run reported.",
        )
        parser.add_argument("--facsimile", type=int, default=FACSIMILE_SOURCE_ID)
        parser.add_argument("--hymnal", type=int, default=HYMNAL_SOURCE_ID)
        parser.add_argument("--target", type=int, default=TARGET_SOURCE_ID)

    def handle(self, *args, **options) -> None:
        if not options["dry_run"] and options["expected_total"] is None:
            raise CommandError(
                "--expected-total is required for a real run. "
                "Run with --dry-run first to see the count."
            )
        self.dry_run: bool = options["dry_run"]
        self.target = self._source(options["target"])
        step = options["step"]

        notes: list[tuple[Chant, str]] = []
        if step == "move-facsimile":
            chants, problems = self._plan_facsimile(self._source(options["facsimile"]))
            problems += self._take_clashes(chants)
        else:
            chants, notes = self._plan_hymnal(
                self._source(options["hymnal"]),
                with_page=step == "move-hymnal-pages",
            )
            problems = []
            for clash in self._take_clashes(chants):
                self.stdout.write(
                    self.style.WARNING(f"{clash}; it stays in the hymnal")
                )

        for chant, note in notes:
            self.stdout.write(f"Chant {chant.id} (f. {chant.folio}): add note {note!r}")
        self.stdout.write(
            f"\n{step}: {len(chants)} chants to move"
            + (f", {len(notes)} indexing notes to add" if notes else "")
        )
        for problem in problems:
            self.stdout.write(self.style.ERROR(problem))
        if self.dry_run:
            self.stdout.write(self.style.SUCCESS("Dry run: nothing was changed."))
            return
        if problems:
            raise CommandError(
                f"Refusing to run: {len(problems)} problem(s) listed above."
            )
        if len(chants) != options["expected_total"]:
            raise CommandError(
                f"Refusing to run: {len(chants)} chants, but --expected-total is "
                f"{options['expected_total']}. Run --dry-run again to check."
            )

        before = self.target.chant_set.count()
        with transaction.atomic(), reversion.create_revision():
            reversion.set_comment(
                f"merge_worcester_f160 {step} into source {self.target.id} (#1952)"
            )
            self._move(chants)
            for chant, note in notes:
                chant.indexing_notes = "\n".join(
                    filter(None, [(chant.indexing_notes or "").rstrip(), note])
                )
                chant.save(update_fields=["indexing_notes"])
        after = self.target.chant_set.count()
        self.stdout.write(
            self.style.SUCCESS(f"Done. Source {self.target.id}: {before} → {after}")
        )

    def _source(self, source_id: int) -> Source:
        try:
            return Source.objects.get(id=source_id)
        except Source.DoesNotExist as error:
            raise CommandError(f"Source {source_id} not found.") from error

    # -------------------- plans --------------------

    def _plan_facsimile(self, facsimile: Source) -> tuple[list[Chant], list[str]]:
        """
        The facsimile chants, each given the folio and page it will have in
        the new source (unsaved). A chant with no Addendum takes the folio
        the other chants on its page share.
        """
        chants = list(facsimile.chant_set.order_by("folio", "c_sequence", "id"))
        folios_by_page: dict[Optional[str], set[str]] = defaultdict(set)
        for chant in chants:
            if (chant.addendum or "").strip():
                folios_by_page[chant.folio].add(chant.addendum.strip())

        problems = []
        for chant in chants:
            page = chant.folio
            folio = (chant.addendum or "").strip()
            if not folio:
                page_folios = folios_by_page[page]
                if len(page_folios) != 1:
                    problems.append(
                        f"Chant {chant.id} (p. {page}, seq {chant.c_sequence}) has no "
                        f"Addendum, and its page doesn't name one folio: "
                        f"{sorted(page_folios) or 'none'}"
                    )
                    continue
                folio = next(iter(page_folios))
                self.stdout.write(
                    f"Chant {chant.id} (p. {page}, seq {chant.c_sequence}) has no "
                    f"Addendum; using its page's folio {folio}"
                )
            chant.content_structure = page
            chant.folio = folio
            chant.addendum = None
        return chants, problems

    def _plan_hymnal(
        self, hymnal: Source, *, with_page: bool
    ) -> tuple[list[Chant], list[tuple[Chant, str]]]:
        """
        The hymnal chants with (or without) a facsimile page, each given the
        page it will have in the new source (unsaved). With a page, a chant
        whose twin is already in the new source isn't moved; the twin gets
        an indexing note when the hymnal's incipit says something else.
        """
        hymnal_chants = []
        for chant in hymnal.chant_set.order_by("folio", "c_sequence", "id"):
            page = hymnal_page(chant.addendum)
            if (page is not None) == with_page:
                hymnal_chants.append((chant, page))
        if not with_page:
            return [chant for chant, _ in hymnal_chants], []

        # Twins are paired one to one: same page first, then a page either side
        unpaired: dict[tuple, list[Chant]] = defaultdict(list)
        for chant in self.target.chant_set.order_by("folio", "c_sequence", "id"):
            unpaired[(chant.folio, chant.cantus_id)].append(chant)
        twin_of: dict[int, Chant] = {}
        for close_enough in (lambda a, b: a == b, next_to):
            for chant, page in hymnal_chants:
                if chant.id in twin_of:
                    continue
                if close_enough is next_to and not chant.cantus_id:
                    continue
                candidates = unpaired[(chant.folio, chant.cantus_id)]
                twin = next(
                    (c for c in candidates if close_enough(c.content_structure, page)),
                    None,
                )
                if twin is None:
                    continue
                candidates.remove(twin)
                twin_of[chant.id] = twin
                if close_enough is next_to:
                    self.stdout.write(
                        f"Chant {chant.id} (f. {chant.folio}, p. {page}) is taken as "
                        f"the twin of chant {twin.id} (p. {twin.content_structure})"
                    )

        chants, notes = [], []
        for chant, page in hymnal_chants:
            twin = twin_of.get(chant.id)
            if twin is None:
                chant.content_structure = page
                chant.addendum = None
                chants.append(chant)
                continue
            incipit = (chant.incipit or "").strip()
            note = HYMNAL_NOTE.format(incipit=incipit)
            if (
                incipit
                and not same_incipit(chant.incipit, twin.incipit)
                and note not in (twin.indexing_notes or "")
            ):
                notes.append((twin, note))
        self.stdout.write(
            f"{len(twin_of)} hymnal chants stay where they are: their twin is "
            f"already in source {self.target.id}."
        )
        return chants, notes

    def _take_clashes(self, chants: list[Chant]) -> list[str]:
        """
        Take out of ``chants`` every chant whose folio and sequence would
        hold more than one chant in the new source, whether the other is
        arriving too or is already there, and describe each.
        """
        existing: dict[Slot, list[int]] = defaultdict(list)
        for chant_id, folio, c_sequence in self.target.chant_set.values_list(
            "id", "folio", "c_sequence"
        ):
            existing[(folio, c_sequence)].append(chant_id)
        incoming: dict[Slot, list[Chant]] = defaultdict(list)
        for chant in chants:
            incoming[(chant.folio, chant.c_sequence)].append(chant)

        clashes = []
        for (folio, c_sequence), arriving in sorted(
            incoming.items(), key=lambda item: str(item[0])
        ):
            there = existing.get((folio, c_sequence), [])
            if not there and len(arriving) == 1:
                continue
            for chant in arriving:
                others = there + [c.id for c in arriving if c is not chant]
                clashes.append(
                    f"Chant {chant.id} ({chant.incipit}) can't go to folio {folio} "
                    f"seq {c_sequence}: chant {', '.join(map(str, others))} "
                    + ("is already there" if there else "is going there too")
                )
                chants.remove(chant)
        return clashes

    # -------------------- writes --------------------

    def _move(self, chants: list[Chant]) -> None:
        """Move each planned chant into the new source."""
        sources_left = {chant.source for chant in chants}
        for chant in chants:
            chant.source = self.target
            chant.save()
        # Saving a chant recounts only the source it's in now
        for source in sources_left:
            update_source_chant_count(SimpleNamespace(source=source))
            update_source_melody_count(SimpleNamespace(source=source))
