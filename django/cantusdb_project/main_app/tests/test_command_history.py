"""Management commands that change data record it in the edit history (#1659)."""

import io
import os
import tempfile
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from reversion.models import Version  # type: ignore[import-untyped]

from main_app.models import Chant, Segment
from main_app.tests.make_fakes import (
    make_fake_chant,
    make_fake_institution,
    make_fake_source,
)

User = get_user_model()


def comments(obj) -> list[str]:
    return [v.revision.comment for v in Version.objects.get_for_object(obj)]


class ImportChantsFromCsvHistoryTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create(id=1, email="admin@example.com")
        self.source = make_fake_source()
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", delete=False, encoding="utf-8"
        ) as f:
            f.write(
                "source_id,folio,sequence,incipit\n"
                f"{self.source.id},001r,1,Kyrie\n"
                f"{self.source.id},001r,2,Gloria\n"
            )
            self.path = f.name
        self.addCleanup(os.remove, self.path)

    def run_import(self, **kwargs):
        call_command(
            "import_chants_from_csv", self.path, stdout=io.StringIO(), **kwargs
        )

    def test_each_imported_chant_gets_its_own_first_revision(self):
        self.run_import()
        chants = Chant.objects.filter(source=self.source)
        self.assertEqual(chants.count(), 2)
        name = os.path.basename(self.path)
        for chant in chants:
            versions = Version.objects.get_for_object(chant)
            self.assertEqual(versions.count(), 1)
            self.assertEqual(
                versions[0].revision.comment,
                f"import_chants_from_csv: imported from {name} (issue #1659)",
            )
            self.assertEqual(versions[0].revision.user, self.admin)
        # each chant's save re-saves the source; that isn't recorded each time
        self.assertFalse(Version.objects.get_for_object(self.source).exists())

    def test_the_first_revision_has_what_saving_filled_in(self):
        # Saving a chant fills volpiano_notes straight in the database
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(
                "source_id,folio,sequence,incipit,volpiano\n"
                f"{self.source.id},001r,1,Kyrie,1---g---h---3\n"
            )
        self.run_import()
        chant = Chant.objects.get(source=self.source)
        self.assertTrue(chant.volpiano_notes)
        recorded = Version.objects.get_for_object(chant)[0].field_dict
        self.assertEqual(recorded["volpiano_notes"], chant.volpiano_notes)

    def test_dry_run_records_nothing(self):
        self.run_import(dry_run=True)
        self.assertFalse(Version.objects.exists())


class CantusUltimusCommandsHistoryTest(TestCase):
    def test_add_cantus_ultimus_links(self):
        chant = make_fake_chant()
        call_command("add_cantus_ultimus_links", chant.source.id, stdout=io.StringIO())
        comment = "add_cantus_ultimus_links (issue #1659)"
        self.assertEqual(comments(chant), [comment])
        # one entry for the source's own link, none for each chant's re-save
        self.assertEqual(comments(chant.source), [comment])

    def test_populate_exists_on_cantus_ultimus_field(self):
        source = make_fake_source()
        with patch(
            "main_app.management.commands.populate_exists_on_cantus_ultimus_field"
            ".requests.get"
        ) as get:
            get.return_value.status_code = 200
            call_command(
                "populate_exists_on_cantus_ultimus_field",
                source.id,
                stdout=io.StringIO(),
            )
        self.assertEqual(
            comments(source),
            ["populate_exists_on_cantus_ultimus_field (issue #1659)"],
        )


class PopulateExistsOnCantusUltimusFailureTest(TestCase):
    def test_an_unreachable_cantus_ultimus_is_reported_not_a_crash(self):
        import requests

        source = make_fake_source()
        out = io.StringIO()
        with patch(
            "main_app.management.commands.populate_exists_on_cantus_ultimus_field"
            ".requests.get",
            side_effect=requests.ConnectionError("down"),
        ):
            call_command(
                "populate_exists_on_cantus_ultimus_field", source.id, stdout=out
            )
        self.assertIn("down", out.getvalue())
        self.assertFalse(Version.objects.get_for_object(source).exists())


class PopulateCanadianChantDbHistoryTest(TestCase):
    def test_the_segment_change_is_in_the_history(self):
        ccdb = Segment.objects.get_or_create(
            id=settings.CCDB_SEGMENT_ID,
            defaults={"name": "Canadian Chant Database"},
        )[0]
        source = make_fake_source(
            holding_institution=make_fake_institution(country="Canada")
        )
        call_command("populate_canadian_chant_db", stdout=io.StringIO())
        versions = Version.objects.get_for_object(source)
        self.assertEqual(
            [v.revision.comment for v in versions],
            ["populate_canadian_chant_db (issue #1659)"],
        )
        self.assertIn(ccdb.id, versions[0].field_dict["segment_m2m"])

    def test_a_rerun_changes_nothing_and_keeps_the_date(self):
        ccdb = Segment.objects.get_or_create(
            id=settings.CCDB_SEGMENT_ID,
            defaults={"name": "Canadian Chant Database"},
        )[0]
        source = make_fake_source(
            holding_institution=make_fake_institution(country="Canada")
        )
        source.refresh_from_db()
        date_updated = source.date_updated
        call_command("populate_canadian_chant_db", stdout=io.StringIO())
        call_command("populate_canadian_chant_db", stdout=io.StringIO())
        source.refresh_from_db()
        self.assertEqual(source.date_updated, date_updated)
        self.assertIn(ccdb, source.segment_m2m.all())
        self.assertEqual(Version.objects.get_for_object(source).count(), 1)
