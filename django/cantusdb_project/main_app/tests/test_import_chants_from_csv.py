import csv as csv_module
import io
import tempfile

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from main_app.management.commands.import_chants_from_csv import COLUMN_MAP
from main_app.models import Chant, Differentia
from main_app.tests.make_fakes import (
    make_fake_chant,
    make_fake_feast,
    make_fake_genre,
    make_fake_service,
    make_fake_source,
)

User = get_user_model()


def _write_csv(content: str) -> str:
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".csv", delete=False, encoding="utf-8"
    ) as f:
        f.write(content)
        return f.name


def _run(path: str, dry_run: bool = False) -> str:
    out = io.StringIO()
    call_command("import_chants_from_csv", path, dry_run=dry_run, stdout=out)
    return out.getvalue()


class TestAtomicity(TestCase):
    """All rows must succeed or the entire import is rolled back."""

    def setUp(self):
        self.source = make_fake_source()

    def test_nonexistent_source_id_rolls_back_all_chants(self):
        csv = (
            "source_id,folio,sequence,incipit\n"
            f"{self.source.id},001r,1,Kyrie\n"
            "9999999,001r,2,Gloria\n"
        )
        with self.assertRaises(CommandError):
            _run(_write_csv(csv))
        self.assertEqual(Chant.objects.filter(source=self.source).count(), 0)

    def test_row_longer_than_header_is_an_error(self):
        csv = f"source_id,folio,sequence\n{self.source.id},001r,1,stray\n"
        with self.assertRaisesMessage(CommandError, "Fix the errors"):
            _run(_write_csv(csv))

    def test_invalid_sequence_rolls_back_all_chants(self):
        csv = (
            "source_id,folio,sequence,incipit\n"
            f"{self.source.id},001r,1,Kyrie\n"
            f"{self.source.id},001r,not-a-number,Gloria\n"
        )
        with self.assertRaises(CommandError):
            _run(_write_csv(csv))
        self.assertEqual(Chant.objects.filter(source=self.source).count(), 0)


class TestFKEdgeCases(TestCase):
    """FK lookups: empty values, caching, and correct resolution."""

    def setUp(self):
        User.objects.create(id=1)
        self.source = make_fake_source()
        self.feast = make_fake_feast(name="Dom. 1 Adventus")

    def test_empty_feast_cell_saves_none(self):
        csv = f"source_id,folio,sequence,feast\n{self.source.id},001r,1,\n"
        _run(_write_csv(csv))
        chant = Chant.objects.get(source=self.source)
        self.assertIsNone(chant.feast)

    def test_repeated_feast_value_hits_db_only_once(self):
        # The cache should prevent redundant lookups, only one query to resolve the feast for all 10 rows
        rows = "\n".join(
            f"{self.source.id},{str(i).zfill(3)}r,1,Dom. 1 Adventus"
            for i in range(1, 11)
        )
        csv = f"source_id,folio,sequence,feast\n{rows}\n"
        with CaptureQueriesContext(connection) as ctx:
            _run(_write_csv(csv))
        # Exclude FK integrity checks (SELECT 1 AS "a" FROM ...) fired by Django on INSERT
        feast_lookups = [
            q
            for q in ctx.captured_queries
            if "main_app_feast" in q["sql"]
            and "SELECT" in q["sql"]
            and "1 AS" not in q["sql"]
        ]
        self.assertEqual(len(feast_lookups), 1)

    def test_source_id_resolves_to_correct_source(self):
        csv = f"source_id,folio,sequence\n{self.source.id},001r,1\n"
        _run(_write_csv(csv))
        chant = Chant.objects.get(source=self.source)
        self.assertEqual(chant.source, self.source)


class TestProofreadBooleans(TestCase):
    """Proofread columns: 1→True, 0→False, empty→None, other→error."""

    def setUp(self):
        User.objects.create(id=1)
        self.source = make_fake_source()

    def test_proofread_values_parsed_correctly(self):
        csv = (
            "source_id,folio,sequence,"
            "fulltext_standardized_proofread,fulltext_ms_proofread,volpiano_proofread\n"
            f"{self.source.id},001r,1,1,0,\n"
        )
        _run(_write_csv(csv))
        chant = Chant.objects.get(source=self.source)
        self.assertTrue(chant.manuscript_full_text_std_proofread)
        self.assertFalse(chant.manuscript_full_text_proofread)
        self.assertIsNone(chant.volpiano_proofread)

    def test_invalid_proofread_value_stores_null_with_warning(self):
        csv = (
            "source_id,folio,sequence,volpiano_proofread\n"
            f"{self.source.id},001r,1,yes\n"
        )
        output = _run(_write_csv(csv))
        chant = Chant.objects.get(source=self.source)
        self.assertIsNone(chant.volpiano_proofread)
        self.assertIn("storing NULL", output)


class TestExportColumns(TestCase):
    """The import takes the columns the CSV export writes (#2261)."""

    def setUp(self):
        User.objects.create(id=1)
        self.source = make_fake_source(published=True)
        self.target = make_fake_source()
        self.differentia = Differentia.objects.create(differentia_id="118a")

    def _export_with_source_id(self, source_id: int) -> str:
        response = self.client.get(reverse("csv-export", args=[self.source.id]))
        rows = list(
            csv_module.reader(response.content.decode("utf-8-sig").splitlines())
        )
        rows[0].append("source_id")
        for row in rows[1:]:
            row.append(str(source_id))
        out = io.StringIO()
        csv_module.writer(out).writerows(rows)
        return _write_csv(out.getvalue())

    def test_export_can_be_imported_into_another_source(self):
        original = make_fake_chant(
            source=self.source,
            feast=make_fake_feast(),
            service=make_fake_service(),
            genre=make_fake_genre(),
            content_structure="12",
            diff_db=self.differentia,
            manuscript_syllabized_full_text="Ky-ri-e",
            volpiano="1---f---g---h",
        )
        _run(self._export_with_source_id(self.target.id))
        copy = Chant.objects.get(source=self.target)
        for field in (
            "folio",
            "c_sequence",
            "incipit",
            "feast",
            "service",
            "genre",
            "content_structure",
            "diff_db",
            "manuscript_syllabized_full_text",
            "volpiano",
        ):
            with self.subTest(field=field):
                self.assertEqual(getattr(copy, field), getattr(original, field))

    def test_unknown_differentiae_database_id_is_an_error(self):
        csv = (
            "source_id,folio,sequence,differentiae_database\n"
            f"{self.target.id},001r,1,999z\n"
        )
        with self.assertRaises(CommandError):
            _run(_write_csv(csv))
        self.assertFalse(Chant.objects.filter(source=self.target).exists())

    def test_syllabized_text_without_volpiano_column_is_an_error(self):
        csv = (
            "source_id,folio,sequence,syllabized_full_text\n"
            f"{self.target.id},001r,1,Ky-ri-e\n"
        )
        with self.assertRaises(CommandError):
            _run(_write_csv(csv))

    def test_syllabized_text_without_volpiano_in_a_row_warns(self):
        csv = (
            "source_id,folio,sequence,syllabized_full_text,volpiano\n"
            f"{self.target.id},001r,1,Ky-ri-e,\n"
        )
        output = _run(_write_csv(csv))
        self.assertIn("no volpiano", output)


class TestColumnsStayInSync(TestCase):
    """Fails when a column is renamed on one side only (#2261)."""

    # Export columns the import deliberately ignores: the import takes the
    # source from `source_id`, not from the source's shelfmark or institution.
    EXPORT_ONLY_COLUMNS = {"shelfmark", "holding_institution"}

    def test_import_reads_every_export_column(self):
        source = make_fake_source(published=True)
        response = self.client.get(reverse("csv-export", args=[source.id]))
        header = next(
            csv_module.reader(response.content.decode("utf-8-sig").splitlines())
        )
        not_imported = [
            column
            for column in header
            if column not in COLUMN_MAP and column not in self.EXPORT_ONLY_COLUMNS
        ]
        self.assertEqual(
            not_imported,
            [],
            "The CSV export writes columns the import doesn't read. Add them to "
            "COLUMN_MAP in import_chants_from_csv.py, or to EXPORT_ONLY_COLUMNS "
            "here if the import should ignore them.",
        )

    def test_import_columns_map_to_chant_fields(self):
        # attname covers foreign key columns such as source_id
        chant_fields = {field.name for field in Chant._meta.get_fields()} | {
            field.attname for field in Chant._meta.concrete_fields
        }
        for column, target in COLUMN_MAP.items():
            if target is None:
                continue  # recognised but skipped
            field = target.removeprefix("_bool:")
            if field.startswith("_"):
                continue  # resolved to a foreign key in the command
            with self.subTest(column=column):
                self.assertIn(field, chant_fields)


class TestEarlierFormatsStillWork(TestCase):
    """CSVs made for the import before #2261 still import the same way."""

    # Header of the blank template on the wiki page "Importing Chants from a CSV"
    WIKI_TEMPLATE_HEADER = (
        "source_id,marginalia,folio,content structure,sequence,incipit,feast,"
        "office,genre,position,cantus_id,mode,finalis,differentia,"
        "fulltext_standardized,fulltext_ms,fulltext_standardized_proofread,"
        "fulltext_ms_proofread,volpiano,volpiano_proofread,image_link,melody_id,"
        "cao_concordances,addendum,extra,indexing_notes,node_id"
    )

    def setUp(self):
        User.objects.create(id=1)
        self.source = make_fake_source()
        self.feast = make_fake_feast(name="Dom. 4 Adventus")
        self.service = make_fake_service(name="M")
        self.genre = make_fake_genre(name="R")

    def test_wiki_template_columns_are_all_mapped(self):
        csv = f"{self.WIKI_TEMPLATE_HEADER}\n{self.source.id}" + "," * 26 + "\n"
        csv = csv.replace(f"{self.source.id},,,", f"{self.source.id},,001r,", 1)
        output = _run(_write_csv(csv), dry_run=True)
        self.assertNotIn("Unknown", output)

    def test_wiki_example_row_imports_as_before(self):
        # The filled-in example on the wiki page, plus the legacy columns
        csv = (
            "source_id,folio,content structure,sequence,incipit,feast,office,genre,"
            "position,cantus_id,mode,differentia,fulltext_standardized,fulltext_ms,"
            "image_link,cao_concordances,addendum,node_id,"
            "fulltext_ms_proofread,volpiano,volpiano_proofread,indexing_notes,"
            "siglum,frag_id\n"
            f"{self.source.id},001r,011r,1,Canite tuba in Sion vocate,"
            "Dom. 4 Adventus,M,R,1.1,006265,1,a,"
            "Canite tuba in Sion vocate gentes,CANITE TUBA IN SYON VOCATE gentes,"
            "https://fragmentarium.ms/view/page/F-hbco/845/12671,CGBEMVHRDFSL,B1r,"
            "241800,1,1---f---g,0,checked twice,F-Pn 1234,F-hbco\n"
        )
        output = _run(_write_csv(csv))
        self.assertIn("Skipped : frag_id", output)
        self.assertNotIn("Unknown", output)
        chant = Chant.objects.get(source=self.source)
        expected = {
            "folio": "001r",
            "content_structure": "011r",
            "c_sequence": 1,
            "incipit": "Canite tuba in Sion vocate",
            "feast": self.feast,
            "service": self.service,
            "genre": self.genre,
            "position": "1.1",
            "cantus_id": "006265",
            "mode": "1",
            "differentia": "a",
            "manuscript_full_text_std_spelling": "Canite tuba in Sion vocate gentes",
            "manuscript_full_text": "CANITE TUBA IN SYON VOCATE gentes",
            "image_link": "https://fragmentarium.ms/view/page/F-hbco/845/12671",
            "cao_concordances": "CGBEMVHRDFSL",
            "addendum": "B1r",
            "json_info": {"nid": "241800"},
            "manuscript_full_text_proofread": True,
            "volpiano": "1---f---g",
            "volpiano_proofread": False,
            "indexing_notes": "checked twice",
            "siglum": "F-Pn 1234",
            "diff_db": None,
            "manuscript_syllabized_full_text": None,
        }
        for field, value in expected.items():
            with self.subTest(field=field):
                self.assertEqual(getattr(chant, field), value)

    def test_old_and_new_column_names_import_the_same(self):
        old = (
            "source_id,folio,sequence,office,content structure\n"
            f"{self.source.id},001r,1,M,011r\n"
        )
        new = (
            "source_id,folio,sequence,service,content_structure\n"
            f"{self.source.id},001r,2,M,011r\n"
        )
        _run(_write_csv(old))
        _run(_write_csv(new))
        first, second = Chant.objects.filter(source=self.source).order_by("c_sequence")
        self.assertEqual(first.service, second.service)
        self.assertEqual(first.content_structure, second.content_structure)


class TestExportKeepsEarlierColumns(TestCase):
    """The export still writes every column it wrote before #2261, in order."""

    COLUMNS_BEFORE_2261 = [
        "shelfmark",
        "holding_institution",
        "marginalia",
        "folio",
        "sequence",
        "incipit",
        "feast",
        "service",
        "genre",
        "position",
        "cantus_id",
        "mode",
        "finalis",
        "differentia",
        "differentiae_database",
        "fulltext_standardized",
        "fulltext_ms",
        "syllabized_full_text",
        "volpiano",
        "image_link",
        "melody_id",
        "addendum",
        "extra",
        "node_id",
    ]

    def test_earlier_columns_present_in_the_same_order(self):
        source = make_fake_source(published=True)
        make_fake_chant(source=source)
        response = self.client.get(reverse("csv-export", args=[source.id]))
        header = next(
            csv_module.reader(response.content.decode("utf-8-sig").splitlines())
        )
        self.assertEqual(
            [column for column in header if column in self.COLUMNS_BEFORE_2261],
            self.COLUMNS_BEFORE_2261,
        )


class TestExportOrderAndEncoding(TestCase):
    def test_rows_are_in_manuscript_order(self):
        source = make_fake_source(published=True)
        # entered out of order: a later folio first, then sequence 2 before 1
        for folio, seq in [("002r", 1), ("001r", 2), ("001r", 1)]:
            make_fake_chant(source=source, folio=folio, c_sequence=seq)
        response = self.client.get(reverse("csv-export", args=[source.id]))
        rows = list(
            csv_module.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
        )
        self.assertEqual(
            [(row["folio"], row["sequence"]) for row in rows],
            [("001r", "1"), ("001r", "2"), ("002r", "1")],
        )

    def test_starts_with_a_byte_order_mark_for_excel(self):
        source = make_fake_source(published=True)
        response = self.client.get(reverse("csv-export", args=[source.id]))
        self.assertTrue(response.content.startswith(b"\xef\xbb\xbf"))


class TestImportRowHandling(TestCase):
    def setUp(self):
        User.objects.create(id=1)
        self.source = make_fake_source()

    def test_rows_of_only_commas_are_skipped(self):
        csv = (
            "source_id,folio,sequence\n"
            f"{self.source.id},001r,1\n"
            ",,\n"
            " , ,\n"
            f"{self.source.id},001r,2\n"
        )
        _run(_write_csv(csv))
        self.assertEqual(Chant.objects.filter(source=self.source).count(), 2)

    def test_row_numbers_count_skipped_blank_rows(self):
        csv = (
            "source_id,folio,sequence\n" ",,\n" f"{self.source.id},001r,not-a-number\n"
        )
        out = io.StringIO()
        with self.assertRaises(CommandError):
            call_command("import_chants_from_csv", _write_csv(csv), stdout=out)
        self.assertIn("Row 3: sequence", out.getvalue())

    def test_office_and_service_columns_together_is_an_error(self):
        csv = (
            "source_id,folio,sequence,office,service\n" f"{self.source.id},001r,1,V,C\n"
        )
        with self.assertRaisesMessage(CommandError, "office and service"):
            _run(_write_csv(csv))

    def test_both_content_structure_spellings_is_an_error(self):
        csv = (
            "source_id,folio,sequence,content structure,content_structure\n"
            f"{self.source.id},001r,1,011r,\n"
        )
        with self.assertRaisesMessage(
            CommandError, "content structure and content_structure"
        ):
            _run(_write_csv(csv))
        self.assertFalse(Chant.objects.filter(source=self.source).exists())

    def test_same_column_in_two_cases_is_an_error(self):
        csv = f"source_id,folio,Folio,sequence\n{self.source.id},001r,002r,1\n"
        with self.assertRaisesMessage(CommandError, "folio and Folio"):
            _run(_write_csv(csv))

    def test_invalid_field_on_real_run_names_the_row(self):
        csv = (
            "source_id,folio,sequence,image_link\n"
            f"{self.source.id},001r,1,https://example.com/a\n"
            f"{self.source.id},001r,2,not a url\n"
        )
        with self.assertRaisesMessage(CommandError, "Row 3:"):
            _run(_write_csv(csv))
        self.assertFalse(Chant.objects.filter(source=self.source).exists())


class TestDifferentiaeDatabaseLookup(TestCase):
    def setUp(self):
        User.objects.create(id=1)
        self.source = make_fake_source()

    def _import(self, diff_id: str) -> Chant:
        csv = (
            "source_id,folio,sequence,differentiae_database\n"
            f"{self.source.id},001r,1,{diff_id}\n"
        )
        _run(_write_csv(csv))
        return Chant.objects.get(source=self.source)

    def _stored(self, differentia_id: str) -> Differentia:
        # bulk_create skips Differentia.save(), which would trim the ID
        return Differentia.objects.bulk_create(
            [Differentia(differentia_id=differentia_id)]
        )[0]

    def test_stored_id_with_trailing_space_matches(self):
        spaced = self._stored("118a ")
        # the export writes the stored ID, space included; the import strips it
        self.assertEqual(self._import('"118a "').diff_db, spaced)

    def test_exact_match_is_preferred(self):
        self._stored("118a ")
        clean = self._stored("118a")
        self.assertEqual(self._import("118a").diff_db, clean)
