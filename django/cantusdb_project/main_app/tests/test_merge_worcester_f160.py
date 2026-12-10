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


class MoveFacsimileTest(MergeWorcesterTest):
    def test_moves_with_folio_and_page_swapped(self) -> None:
        editor, proofreader = make_fake_user(), make_fake_user()
        chant = self.facsimile_chant(
            "007", 1, "003v", cantus_id="001234", created_by=editor
        )
        chant.proofread_by.add(proofreader)
        Chant.objects.filter(pk=chant.pk).update(date_created=OLD)

        self.run_step("move-facsimile", expected_total=1)

        moved = self.target.chant_set.get()
        self.assertEqual(moved.pk, chant.pk)
        self.assertEqual(
            (moved.folio, moved.content_structure, moved.addendum, moved.c_sequence),
            ("003v", "007", None, 1),
        )
        self.assertEqual(moved.cantus_id, "001234")
        self.assertEqual(moved.created_by, editor)
        self.assertEqual(moved.date_created, OLD)
        self.assertEqual(list(moved.proofread_by.all()), [proofreader])
        self.facsimile.refresh_from_db()
        self.assertEqual(self.facsimile.number_of_chants, 0)

    def test_missing_addendum_takes_the_folio_of_its_page(self) -> None:
        self.facsimile_chant("082", 1, "041r")
        self.facsimile_chant("082", 8, None)

        out = self.run_step("move-facsimile", expected_total=2)

        self.assertIn("using its page's folio 041r", out)
        self.assertEqual(self.target.chant_set.get(c_sequence=8).folio, "041r")

    def test_refuses_a_missing_addendum_it_cannot_work_out(self) -> None:
        self.facsimile_chant("082", 1, "041r")
        self.facsimile_chant("082", 2, "041v")
        self.facsimile_chant("082", 3, None)

        with self.assertRaises(CommandError):
            self.run_step("move-facsimile", expected_total=3)
        self.assertFalse(self.target.chant_set.exists())

    def test_refuses_two_chants_in_one_place(self) -> None:
        # p. 109 says 054r, but p. 108 already fills 054r seq 1 (516609)
        self.facsimile_chant("108", 1, "054r")
        self.facsimile_chant("109", 1, "054r")

        out = self.run_step("move-facsimile", dry_run=True)
        self.assertIn("can't go to folio 054r seq 1", out)
        with self.assertRaises(CommandError):
            self.run_step("move-facsimile", expected_total=2)
        self.assertFalse(self.target.chant_set.exists())

    def test_dry_run_changes_nothing(self) -> None:
        self.facsimile_chant("007", 1, "003v")
        out = self.run_step("move-facsimile", dry_run=True)
        self.assertIn("move-facsimile: 1 chants to move", out)
        self.assertFalse(self.target.chant_set.exists())

    def test_real_run_needs_the_dry_run_count(self) -> None:
        self.facsimile_chant("007", 1, "003v")
        with self.assertRaises(CommandError):
            self.run_step("move-facsimile")
        with self.assertRaises(CommandError):
            self.run_step("move-facsimile", expected_total=5)
        self.assertFalse(self.target.chant_set.exists())

    def test_running_it_twice_moves_nothing_more(self) -> None:
        self.facsimile_chant("007", 1, "003v")
        self.run_step("move-facsimile", expected_total=1)
        out = self.run_step("move-facsimile", expected_total=0)
        self.assertIn("0 chants to move", out)
        moved = self.target.chant_set.get()
        self.assertEqual((moved.folio, moved.content_structure), ("003v", "007"))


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

    def test_a_chant_whose_place_is_taken_stays_in_the_hymnal(self) -> None:
        # Same folio and sequence as the facsimile chant, but a different chant
        clash = self.hymnal_chant("100r", 1, "P: 200", cantus_id="007698")
        new = self.hymnal_chant("100r", 2, "P: 200", cantus_id="005354")

        out = self.run_step("move-hymnal-pages", expected_total=1)

        self.assertIn(f"Chant {clash.id}", out)
        self.assertIn("can't go to folio 100r seq 1", out)
        clash.refresh_from_db()
        self.assertEqual(clash.source, self.hymnal)
        new.refresh_from_db()
        self.assertEqual(new.source, self.target)

    def test_a_twin_one_page_off_stays_in_the_hymnal(self) -> None:
        # 062r: the facsimile has the respond at the foot of p. 123, the
        # hymnal on p. 124
        respond = make_fake_chant(
            source=self.target,
            folio="062r",
            c_sequence=14,
            content_structure="123",
            cantus_id="007760",
        )
        twin = self.hymnal_chant("062r", 1, "P: 124", cantus_id="007760")

        out = self.run_step("move-hymnal-pages", expected_total=0)

        self.assertIn(f"taken as the twin of chant {respond.id}", out)
        twin.refresh_from_db()
        self.assertEqual(twin.source, self.hymnal)

    def test_a_twin_two_pages_off_is_not_a_twin(self) -> None:
        make_fake_chant(
            source=self.target,
            folio="062r",
            c_sequence=14,
            content_structure="122",
            cantus_id="007760",
        )
        far = self.hymnal_chant("062r", 1, "P: 124", cantus_id="007760")

        self.run_step("move-hymnal-pages", expected_total=1)

        far.refresh_from_db()
        self.assertEqual(far.source, self.target)

    def test_a_different_incipit_goes_into_the_twins_indexing_notes(self) -> None:
        alleluia = make_fake_chant(
            source=self.target,
            folio="218r",
            c_sequence=10,
            content_structure="304",
            cantus_id="001331",
            incipit="Alleluia*",
            indexing_notes="Checked.",
        )
        longer = make_fake_chant(
            source=self.target,
            folio="218r",
            c_sequence=11,
            content_structure="304",
            cantus_id="004587",
            incipit="Stabunt justi*",
            indexing_notes=None,
        )
        self.hymnal_chant(
            "218r",
            10,
            "P: 304",
            cantus_id="001331",
            incipit="Alleluia vi (Praecedam vos)*",
        )
        self.hymnal_chant(
            "218r", 11, "P: 304", cantus_id="004587", incipit="Stabunt justi in magna"
        )

        self.run_step("move-hymnal-pages", expected_total=0)
        # Running it again doesn't add the note twice
        self.run_step("move-hymnal-pages", expected_total=0)

        alleluia.refresh_from_db()
        self.assertEqual(
            alleluia.indexing_notes, "Checked.\nHymnal: Alleluia vi (Praecedam vos)*"
        )
        longer.refresh_from_db()
        self.assertIsNone(longer.indexing_notes)

    def test_a_twin_with_no_incipit_still_gets_the_hymnal_note(self) -> None:
        twin = make_fake_chant(
            source=self.target,
            folio="218r",
            c_sequence=10,
            content_structure="304",
            cantus_id="001331",
            incipit=None,
            indexing_notes=None,
        )
        self.hymnal_chant("218r", 10, "P: 304", cantus_id="001331", incipit="Alleluia*")
        self.run_step("move-hymnal-pages", expected_total=0)
        twin.refresh_from_db()
        self.assertEqual(twin.indexing_notes, "Hymnal: Alleluia*")

    def test_a_hymnal_chant_with_no_incipit_adds_no_note(self) -> None:
        twin = make_fake_chant(
            source=self.target,
            folio="218r",
            c_sequence=10,
            content_structure="304",
            cantus_id="001331",
            incipit="Alleluia*",
            indexing_notes=None,
        )
        blank = self.hymnal_chant("218r", 10, "P: 304", cantus_id="001331")
        # make_fake_chant fills in an empty incipit
        Chant.objects.filter(pk=blank.pk).update(incipit="")
        self.run_step("move-hymnal-pages", expected_total=0)
        twin.refresh_from_db()
        self.assertIsNone(twin.indexing_notes)
