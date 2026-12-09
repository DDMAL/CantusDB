"""Merge the two Worcester F. 160 inventories into one source (issue #1952).

The facsimile inventory (123646) numbers chants by facsimile page and keeps
the manuscript folio in "Addendum". The hymnal inventory (123647) numbers
them by folio and keeps the page in "Addendum" as "P: 200". Anna's plan of
24 July 2026 merges both into source 1000555 in three steps, each one run
of this command:

- ``copy-facsimile``: copy every facsimile chant into the new source. The
  page moves to "content structure", the folio from "Addendum" into
  "folio". Who created and last edited each chant, and when, are kept.
- ``move-hymnal-pages`` (after Anna has corrected the copies): move the
  hymnal chants that have a facsimile page into the new source, the page
  going to "content structure". A chant whose twin is already there (same
  folio, page and Cantus ID) stays where it is.
- ``move-hymnal-rest`` (after Anna has proofread those): move the hymnal
  chants with no facsimile page (the hymnary and additamenta).

Every step previews with ``--dry-run``. A real run needs ``--expected-total``
to equal the dry run's count, and refuses to put two chants on the same
folio and sequence.
"""

import argparse
import re
from collections import defaultdict
from types import SimpleNamespace
from typing import Optional

import reversion  # type: ignore[import-untyped]
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from reversion.models import Revision  # type: ignore[import-untyped]

from main_app.models import Chant, Source
from main_app.signals import update_source_chant_count, update_source_melody_count

FACSIMILE_SOURCE_ID = 123646
HYMNAL_SOURCE_ID = 123647
TARGET_SOURCE_ID = 1000555

STEPS = ("copy-facsimile", "move-hymnal-pages", "move-hymnal-rest")
# The hymnal inventory's Addendum holds the facsimile page as "P: 200"
HYMNAL_PAGE_RE = re.compile(r"^P:\s*(\S+)$")

Slot = tuple[Optional[str], Optional[int]]


def hymnal_page(addendum: Optional[str]) -> Optional[str]:
    """The facsimile page in a hymnal chant's Addendum, or None."""
    match = HYMNAL_PAGE_RE.match((addendum or "").strip())
    return match.group(1) if match else None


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

        if step == "copy-facsimile":
            chants, problems = self._plan_copy(self._source(options["facsimile"]))
        else:
            chants, problems = self._plan_move(
                self._source(options["hymnal"]),
                with_page=step == "move-hymnal-pages",
            )
        problems += self._slot_clashes(chants)
        # Saved with the step's changes, so it marks a step that finished
        comment = f"merge_worcester_f160 {step} into source {self.target.id} (#1952)"
        if (
            step == "copy-facsimile"
            and Revision.objects.filter(comment=comment).exists()
        ):
            problems.append(
                f"The facsimile has already been copied into source {self.target.id}."
            )

        self.stdout.write(f"\n{step}: {len(chants)} chants")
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
            reversion.set_comment(comment)
            if step == "copy-facsimile":
                self._copy(chants)
            else:
                self._move(chants)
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

    def _plan_copy(self, facsimile: Source) -> tuple[list[Chant], list[str]]:
        """
        The facsimile chants, each given the folio and page it will have in
        the new source (unsaved). A chant with no Addendum takes the folio
        the other chants on its page share.
        """
        chants = list(
            facsimile.chant_set.order_by("folio", "c_sequence", "id").prefetch_related(
                "proofread_by"
            )
        )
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

    def _plan_move(
        self, hymnal: Source, *, with_page: bool
    ) -> tuple[list[Chant], list[str]]:
        """
        The hymnal chants with (or without) a facsimile page, each given the
        page it will have in the new source (unsaved). With a page, a chant
        whose twin is already in the new source isn't moved.
        """
        twins = set(
            self.target.chant_set.values_list("folio", "content_structure", "cantus_id")
        )
        chants, skipped = [], []
        for chant in hymnal.chant_set.order_by("folio", "c_sequence", "id"):
            page = hymnal_page(chant.addendum)
            if (page is not None) != with_page:
                continue
            if page is not None:
                if (chant.folio, page, chant.cantus_id) in twins:
                    skipped.append(chant)
                    continue
                chant.content_structure = page
                chant.addendum = None
            chants.append(chant)
        if with_page:
            self.stdout.write(
                f"{len(skipped)} hymnal chants stay where they are: their twin "
                f"(same folio, page and Cantus ID) is already in source {self.target.id}."
            )
        return chants, []

    def _slot_clashes(self, chants: list[Chant]) -> list[str]:
        """
        A problem for every folio and sequence that would hold two chants in
        the new source, whether both are new or one is already there.
        """
        existing: dict[Slot, list[int]] = defaultdict(list)
        for chant_id, folio, c_sequence in self.target.chant_set.values_list(
            "id", "folio", "c_sequence"
        ):
            existing[(folio, c_sequence)].append(chant_id)
        incoming: dict[Slot, list[int]] = defaultdict(list)
        for chant in chants:
            incoming[(chant.folio, chant.c_sequence)].append(chant.id)

        problems = []
        for folio, c_sequence in sorted(incoming, key=str):
            there = existing.get((folio, c_sequence), [])
            new = incoming[(folio, c_sequence)]
            if there or len(new) > 1:
                problems.append(
                    f"Folio {folio} seq {c_sequence} would hold more than one chant: "
                    + (f"already there {there}, " if there else "")
                    + f"arriving {new}"
                )
        return problems

    # -------------------- writes --------------------

    def _copy(self, chants: list[Chant]) -> None:
        """
        Save a copy of each planned facsimile chant in the new source, keeping
        who created and last edited it and when, its proofreaders, and the
        links between consecutive chants.
        """
        copies: dict[int, Chant] = {}
        original_next: dict[int, Optional[int]] = {}
        for chant in chants:
            original_id = chant.id
            original_next[original_id] = chant.next_chant_id
            proofreaders = list(chant.proofread_by.all())
            dates = {
                "date_created": chant.date_created,
                "date_updated": chant.date_updated,
            }
            chant.pk = chant.id = None
            chant.source = self.target
            chant.next_chant = None
            # Forget the original's prefetched proofreaders, which the copy's
            # related manager would otherwise read as already added
            chant._prefetched_objects_cache = {}
            chant.save()
            chant.proofread_by.add(*proofreaders)
            # Saving stamps today's dates; put the original ones back.
            Chant.objects.filter(pk=chant.pk).update(**dates)
            copies[original_id] = chant

        # Link each copy to the copy of the chant its original was linked to
        for original_id, copy in copies.items():
            successor = copies.get(original_next[original_id])  # type: ignore[arg-type]
            if successor is not None:
                copy.next_chant = successor
                copy.save(update_fields=["next_chant"])

    def _move(self, chants: list[Chant]) -> None:
        """Move each planned hymnal chant into the new source, as it is."""
        sources_left = {chant.source for chant in chants}
        for chant in chants:
            chant.source = self.target
            chant.save()
        # Saving a chant recounts only the source it's in now
        for source in sources_left:
            update_source_chant_count(SimpleNamespace(source=source))
            update_source_melody_count(SimpleNamespace(source=source))
