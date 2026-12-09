"""Tests for the merge_worcester_f160 command (issue #1952)."""

import datetime
import io

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from main_app.models import Chant
from main_app.tests.make_fakes import make_fake_chant, make_fake_source, make_fake_user

OLD = timezone.make_aware(datetime.datetime(2015, 3, 1, 12, 0))


class MergeWorcesterTest(TestCase):
    def setUp(self) -> None:
        self.facsimile = make_fake_source()
        self.hymnal = make_fake_source()
        self.target = make_fake_source()

    def run_step(self, step: str, **options) -> str:
        out = io.StringIO()
        call_command(
            "merge_worcester_f160",
            step,
            facsimile=self.facsimile.id,
            hymnal=self.hymnal.id,
            target=self.target.id,
            stdout=out,
            **options,
        )
        return out.getvalue()

    def facsimile_chant(self, page: str, seq: int, folio, **fields) -> Chant:
        return make_fake_chant(
            source=self.facsimile, folio=page, c_sequence=seq, addendum=folio, **fields
        )

    def hymnal_chant(self, folio: str, seq: int, addendum, **fields) -> Chant:
        return make_fake_chant(
            source=self.hymnal, folio=folio, c_sequence=seq, addendum=addendum, **fields
        )


class CopyFacsimileTest(MergeWorcesterTest):
    def test_copies_with_folio_and_page_swapped(self) -> None:
        editor, proofreader = make_fake_user(), make_fake_user()
        original = self.facsimile_chant(
            "007", 1, "003v", cantus_id="001234", created_by=editor
        )
        original.proofread_by.add(proofreader)
        Chant.objects.filter(pk=original.pk).update(date_created=OLD, date_updated=OLD)

        self.run_step("copy-facsimile", expected_total=1)

        copy = self.target.chant_set.get()
        self.assertNotEqual(copy.pk, original.pk)
        self.assertEqual(
            (copy.folio, copy.content_structure, copy.addendum, copy.c_sequence),
            ("003v", "007", None, 1),
        )
        self.assertEqual(copy.cantus_id, "001234")
        self.assertEqual(copy.created_by, editor)
        self.assertEqual((copy.date_created, copy.date_updated), (OLD, OLD))
        self.assertEqual(list(copy.proofread_by.all()), [proofreader])
        # The facsimile itself is left as it was
        original.refresh_from_db()
        self.assertEqual((original.folio, original.addendum), ("007", "003v"))

    def test_links_between_chants_point_to_the_copies(self) -> None:
        first = self.facsimile_chant("007", 1, "003v")
        second = self.facsimile_chant("007", 2, "003v")
        Chant.objects.filter(pk=first.pk).update(next_chant=second)

        self.run_step("copy-facsimile", expected_total=2)

        first_copy = self.target.chant_set.get(c_sequence=1)
        second_copy = self.target.chant_set.get(c_sequence=2)
        self.assertEqual(first_copy.next_chant, second_copy)

    def test_missing_addendum_takes_the_folio_of_its_page(self) -> None:
        self.facsimile_chant("082", 1, "041r")
        self.facsimile_chant("082", 8, None)

        out = self.run_step("copy-facsimile", expected_total=2)

        self.assertIn("using its page's folio 041r", out)
        self.assertEqual(self.target.chant_set.get(c_sequence=8).folio, "041r")

    def test_refuses_a_missing_addendum_it_cannot_work_out(self) -> None:
        self.facsimile_chant("082", 1, "041r")
        self.facsimile_chant("082", 2, "041v")
        self.facsimile_chant("082", 3, None)

        with self.assertRaises(CommandError):
            self.run_step("copy-facsimile", expected_total=3)
        self.assertFalse(self.target.chant_set.exists())

    def test_dry_run_changes_nothing(self) -> None:
        self.facsimile_chant("007", 1, "003v")
        out = self.run_step("copy-facsimile", dry_run=True)
        self.assertIn("copy-facsimile: 1 chants", out)
        self.assertFalse(self.target.chant_set.exists())

    def test_real_run_needs_the_dry_run_count(self) -> None:
        self.facsimile_chant("007", 1, "003v")
        with self.assertRaises(CommandError):
            self.run_step("copy-facsimile")
        with self.assertRaises(CommandError):
            self.run_step("copy-facsimile", expected_total=5)
        self.assertFalse(self.target.chant_set.exists())

    def test_running_it_twice_is_refused(self) -> None:
        self.facsimile_chant("007", 1, "003v")
        self.run_step("copy-facsimile", expected_total=1)
        with self.assertRaises(CommandError):
            self.run_step("copy-facsimile", expected_total=1)
        self.assertEqual(self.target.chant_set.count(), 1)

    def test_copying_again_is_refused_even_after_the_copies_moved(self) -> None:
        self.facsimile_chant("007", 1, "003v")
        self.run_step("copy-facsimile", expected_total=1)
        # A correction moves the copy, freeing its original place
        self.target.chant_set.update(c_sequence=2)

        out = self.run_step("copy-facsimile", dry_run=True)
        self.assertIn("already been copied", out)
        with self.assertRaises(CommandError):
            self.run_step("copy-facsimile", expected_total=1)
        self.assertEqual(self.target.chant_set.count(), 1)


class MoveHymnalTest(MergeWorcesterTest):
    def setUp(self) -> None:
        super().setUp()
        # Already copied from the facsimile: f. 100r = p. 200, seq 1
        make_fake_chant(
            source=self.target,
            folio="100r",
            c_sequence=1,
            content_structure="200",
            cantus_id="003792",
        )

    def test_moves_chants_with_a_page_and_keeps_twins_back(self) -> None:
        twin = self.hymnal_chant("100r", 1, "P: 200", cantus_id="003792")
        new = self.hymnal_chant("100r", 2, "P: 200", cantus_id="005354")
        no_page = self.hymnal_chant("300r", 1, None)

        out = self.run_step("move-hymnal-pages", expected_total=1)

        self.assertIn("1 hymnal chants stay where they are", out)
        new.refresh_from_db()
        self.assertEqual(new.source, self.target)
        self.assertEqual(
            (new.folio, new.content_structure, new.addendum), ("100r", "200", None)
        )
        for chant in (twin, no_page):
            chant.refresh_from_db()
            self.assertEqual(chant.source, self.hymnal)

    def test_the_hymnal_source_is_recounted(self) -> None:
        self.hymnal_chant("300r", 1, None, volpiano="1---c---d")
        self.hymnal_chant("300r", 2, None, volpiano="1---c---d")
        self.hymnal_chant("100r", 2, "P: 200", volpiano="1---c---d")

        self.run_step("move-hymnal-rest", expected_total=2)

        self.hymnal.refresh_from_db()
        self.assertEqual(
            (self.hymnal.number_of_chants, self.hymnal.number_of_melodies), (1, 1)
        )

    def test_moves_the_rest_without_a_page(self) -> None:
        with_page = self.hymnal_chant("100r", 2, "P: 200")
        no_page = self.hymnal_chant("300r", 1, None)

        self.run_step("move-hymnal-rest", expected_total=1)

        no_page.refresh_from_db()
        self.assertEqual(no_page.source, self.target)
        self.assertIsNone(no_page.content_structure)
        with_page.refresh_from_db()
        self.assertEqual(with_page.source, self.hymnal)

    def test_refuses_to_put_two_chants_in_one_place(self) -> None:
        # Same folio and sequence as the copied chant, but a different chant
        clash = self.hymnal_chant("100r", 1, "P: 200", cantus_id="007698")

        out = self.run_step("move-hymnal-pages", dry_run=True)
        self.assertIn("Folio 100r seq 1 would hold more than one chant", out)
        with self.assertRaises(CommandError):
            self.run_step("move-hymnal-pages", expected_total=1)
        clash.refresh_from_db()
        self.assertEqual(clash.source, self.hymnal)
