from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from reversion.models import Version  # type: ignore[import-untyped]

from main_app.models import Chant, Differentia, Sequence
from main_app.tests.make_fakes import make_fake_chant, make_fake_sequence


class TrimOnSaveTest(TestCase):
    """Saving a chant or sequence trims its Cantus ID (#2391)."""

    def test_chant_and_sequence(self):
        for make in (make_fake_chant, make_fake_sequence):
            with self.subTest(model=make.__name__):
                record = make(cantus_id=" 001234\t")
                record.refresh_from_db()
                self.assertEqual(record.cantus_id, "001234")

    def test_a_number_from_a_script_is_saved_as_text(self):
        chant = make_fake_chant()
        chant.cantus_id = 123456
        chant.save()
        chant.refresh_from_db()
        self.assertEqual(chant.cantus_id, "123456")

    def test_blank_cantus_id_is_left_alone(self):
        chant = make_fake_chant(cantus_id=None)
        chant.refresh_from_db()
        self.assertIsNone(chant.cantus_id)


class TrimCantusIdsCommandTest(TestCase):
    def setUp(self):
        self.chant = make_fake_chant(cantus_id="001234")
        self.sequence = make_fake_sequence(cantus_id="ah50268")
        self.clean = make_fake_chant(cantus_id="005678")
        # set the spaces directly: saving would trim them
        Chant.objects.filter(pk=self.chant.pk).update(cantus_id=" 001234 ")
        Sequence.objects.filter(pk=self.sequence.pk).update(cantus_id="ah50268 ")
        self.chant.refresh_from_db()
        self.date_updated = self.chant.date_updated

    def run_command(self, *args):
        out = StringIO()
        call_command("trim_cantus_ids", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_lists_the_changes_and_writes_nothing(self):
        output = self.run_command("--dry-run")
        self.assertIn(f"chant {self.chant.id} ", output)
        self.assertIn("' 001234 ' -> '001234'", output)
        self.assertIn(f"sequence {self.sequence.id} ", output)
        self.assertNotIn(f"chant {self.clean.id} ", output)
        self.assertIn("2 Cantus ID(s) would be trimmed", output)
        self.chant.refresh_from_db()
        self.assertEqual(self.chant.cantus_id, " 001234 ")

    def test_trims_chants_and_sequences(self):
        self.run_command()
        self.chant.refresh_from_db()
        self.sequence.refresh_from_db()
        self.assertEqual(self.chant.cantus_id, "001234")
        self.assertEqual(self.sequence.cantus_id, "ah50268")
        self.assertEqual(self.chant.date_updated, self.date_updated)

    def test_each_record_gets_a_before_and_after_revision(self):
        self.run_command()
        versions = Version.objects.get_for_object(self.chant)
        self.assertEqual(
            [v.revision.comment for v in versions],
            [
                "trim_cantus_ids: spaces removed from the Cantus ID (issue #2391)",
                "trim_cantus_ids: before (issue #2391)",
            ],
        )
        self.assertEqual(versions[1].field_dict["cantus_id"], " 001234 ")

    def test_running_again_changes_nothing(self):
        self.run_command()
        self.assertIn("Trimmed 0 Cantus ID(s)", self.run_command())


class DifferentiaTrimOnSaveTest(TestCase):
    def test_saving_trims_the_id(self):
        # "118a " and "118a" would be listed as two differentiae (#1776)
        differentia = Differentia.objects.create(differentia_id=" 142a ")
        differentia.refresh_from_db()
        self.assertEqual(differentia.differentia_id, "142a")

    def test_saving_some_fields_writes_the_trimmed_id_too(self):
        # bulk_create skips save(), so the spaced id reaches the database
        (spaced,) = Differentia.objects.bulk_create(
            [Differentia(differentia_id=" 118a ")]
        )
        spaced.melodic_transcription = "1---g---h"
        spaced.save(update_fields=["melodic_transcription"])
        spaced.refresh_from_db()
        self.assertEqual(
            (spaced.differentia_id, spaced.melodic_transcription), ("118a", "1---g---h")
        )

    def test_populate_command_reuses_the_trimmed_differentia(self):
        chants = [make_fake_chant(differentiae_database=" 118a") for _ in range(2)]
        chants.append(make_fake_chant(differentiae_database="118a"))
        Chant.objects.filter(pk__in=[c.pk for c in chants]).update(diff_db=None)

        call_command("populate_diff_id_fields", stdout=StringIO())

        differentia = Differentia.objects.get(differentia_id="118a")
        self.assertEqual(
            set(
                Chant.objects.filter(pk__in=[c.pk for c in chants]).values_list(
                    "diff_db", flat=True
                )
            ),
            {differentia.pk},
        )
