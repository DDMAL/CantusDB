import csv
import io
import shutil
import tempfile
import zipfile
from datetime import date
from typing import List, Dict, Any
from unittest.mock import patch, DEFAULT

from django.conf import settings
from django.core import mail
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.db.models import QuerySet
from django.urls import reverse
from reversion.models import Version  # type: ignore[import-untyped]

from main_app.tasks import (
    save_browse_chants_formset,
    check_cantus_ids_not_in_ci,
    check_duplicate_folio_sequence,
    check_cantus_ids_genre_mismatch,
    check_position_service_mismatch,
    check_blank_cantus_id,
    check_blank_mode,
    check_blank_invitatory_differentia,
    run_data_checks,
    _format_check_csv,
    CHECK_LABELS,
)
from main_app.tests.make_fakes import (
    make_fake_source,
    make_fake_chant,
    make_fake_institution,
    make_fake_service,
    make_fake_genre,
    make_fake_user,
    make_groups,
)
from main_app.models import (
    Chant,
    DataCheckConfig,
    DataCheckReport,
    Genre,
    Sequence,
    Source,
)
from main_app.forms import BrowseChantsBulkEditFormset
from main_app.storage import private_media_storage


class SaveBrowseChantsFormsetTest(TestCase):
    source: Source
    chants: List[Chant]
    initial_form_data: Dict[str, Any]
    chant_ids: List[int]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.source = make_fake_source()
        cls.chants = [
            make_fake_chant(source=cls.source),
            make_fake_chant(source=cls.source),
        ]
        queryset = Chant.objects.filter(source=cls.source)
        formset = BrowseChantsBulkEditFormset(
            queryset=queryset,
        )
        cls.chant_ids = list(queryset.values_list("id", flat=True))
        # Collect the initial formset data
        management_form_data = {
            f"chant_set-{key}": str(value)
            for key, value in formset.management_form.initial.items()
        }
        chant_1_form_data = {
            f"chant_set-0-{key}": value
            for key, value in formset.forms[0].initial.items()
        }
        chant_2_form_data = {
            f"chant_set-1-{key}": value
            for key, value in formset.forms[1].initial.items()
        }
        complete_form_data = management_form_data.copy()
        complete_form_data.update(chant_1_form_data)
        complete_form_data.update(chant_2_form_data)
        cls.initial_form_data = complete_form_data

    def test_valid_formset(self) -> None:
        good_form_data = self.initial_form_data.copy()
        # Choose 0 as our new mode since we know our fake
        # chant won't have been created with that mode.
        good_form_data["chant_set-0-mode"] = "0"
        res: Dict[str, Any] = save_browse_chants_formset.apply(
            args=(good_form_data, self.chant_ids)
        ).get()
        chant = self.chants[0]
        chant.refresh_from_db()
        self.assertEqual(chant.mode, "0")
        self.assertEqual(res["error_count"], 0)

    def browser_form_data(self) -> Dict[str, str]:
        """The initial data as a browser submits it: every value as text, and
        line breaks as CRLF."""
        return {
            key: "" if value is None else str(value).replace("\n", "\r\n")
            for key, value in self.initial_form_data.items()
        }

    def test_bulk_edit_credits_the_editor_with_the_changed_rows_only(self) -> None:
        # #2297: the chant's "last modified by" kept the previous editor
        editor = make_fake_user()
        previous_editor = make_fake_user()
        changed, untouched = self.chants
        Chant.objects.filter(pk=untouched.pk).update(
            last_updated_by=previous_editor,
            manuscript_full_text_std_spelling="Alleluia\nAmen",
        )
        untouched.refresh_from_db()
        data = self.browser_form_data()
        data["chant_set-1-manuscript_full_text_std_spelling"] = "Alleluia\r\nAmen"
        data["chant_set-0-mode"] = "1" if changed.mode == "0" else "0"

        res = save_browse_chants_formset.apply(
            args=(data, self.chant_ids), kwargs={"user_id": editor.id}
        ).get()

        self.assertEqual(res["error_count"], 0)
        changed.refresh_from_db()
        self.assertEqual(changed.mode, data["chant_set-0-mode"])
        self.assertEqual(changed.last_updated_by, editor)
        # Its feast, service, genre and CRLF text came back unchanged, so
        # the row isn't saved or credited to the editor.
        date_updated = untouched.date_updated
        untouched.refresh_from_db()
        self.assertEqual(untouched.last_updated_by, previous_editor)
        self.assertEqual(untouched.date_updated, date_updated)

        versions = Version.objects.get_for_object(changed)
        self.assertEqual(versions.count(), 1)
        self.assertEqual(versions[0].revision.user, editor)
        self.assertEqual(versions[0].revision.comment, "Bulk edit")
        self.assertFalse(Version.objects.get_for_object(untouched).exists())

    def test_bulk_edit_without_a_user_leaves_the_last_editor(self) -> None:
        previous_editor = make_fake_user()
        chant = self.chants[0]
        Chant.objects.filter(pk=chant.pk).update(last_updated_by=previous_editor)
        data = self.browser_form_data()
        data["chant_set-0-mode"] = "1" if chant.mode == "0" else "0"
        save_browse_chants_formset.apply(args=(data, self.chant_ids)).get()
        chant.refresh_from_db()
        self.assertEqual(chant.mode, data["chant_set-0-mode"])
        self.assertEqual(chant.last_updated_by, previous_editor)

    def test_queued_edit_refused_once_source_is_locked(self) -> None:
        # The view authorises a bulk edit when it is queued, but the source
        # can be submitted for proofreading before the task runs; applying the
        # stale edit then would overwrite the proofreader's corrections.
        indexer = make_fake_user()
        Source.objects.filter(pk=self.source.pk).update(
            source_status=Source.PROOFREAD_PENDING_STATUS
        )
        chant = self.chants[0]
        original_mode = chant.mode
        data = self.initial_form_data.copy()
        data["chant_set-0-mode"] = "0"
        res = save_browse_chants_formset.apply(
            args=(data, self.chant_ids),
            kwargs={"source_id": self.source.pk, "user_id": indexer.pk},
        ).get()
        self.assertEqual(res["error_count"], 1)
        self.assertEqual(len(res["non_form_errors"]), 1)
        chant.refresh_from_db()
        self.assertEqual(chant.mode, original_mode)

    def test_queued_edit_by_editor_applies_to_locked_source(self) -> None:
        # Editors are the ones proofreading, so the lock doesn't stop them.
        editor = make_fake_user(groups=[(make_groups()["editor"], None)])
        Source.objects.filter(pk=self.source.pk).update(
            source_status=Source.PROOFREAD_PENDING_STATUS
        )
        data = self.initial_form_data.copy()
        data["chant_set-0-mode"] = "0"
        res = save_browse_chants_formset.apply(
            args=(data, self.chant_ids),
            kwargs={"source_id": self.source.pk, "user_id": editor.pk},
        ).get()
        self.assertEqual(res["error_count"], 0)
        chant = self.chants[0]
        chant.refresh_from_db()
        self.assertEqual(chant.mode, "0")

    def test_invalid_formset(self) -> None:
        with self.subTest("Incomplete formset data"):
            bad_form_data = self.initial_form_data.copy()
            # Remove the form data for one of the chants.
            # The number of chants will then be out of sync with
            # the number of forms noted in the management form.
            for key in self.initial_form_data.keys():
                if key.startswith("chant_set-1"):
                    bad_form_data.pop(key)
            chant = self.chants[0]
            chant.refresh_from_db()
            original_mode = chant.mode
            # Use a mode value distinct from the chant's current mode so we can
            # verify the invalid submission did not update the record.
            new_mode = "1" if original_mode != "1" else "2"
            bad_form_data["chant_set-0-mode"] = new_mode
            res = save_browse_chants_formset.apply(
                args=(bad_form_data, self.chant_ids)
            ).get()
            self.assertGreater(res["error_count"], 0)
            chant.refresh_from_db()
            self.assertEqual(chant.mode, original_mode)
        with self.subTest("Bad formset data: empty field"):
            bad_form_data = self.initial_form_data.copy()
            # Empty folio field should not be allowed
            bad_form_data["chant_set-0-folio"] = ""
            res = save_browse_chants_formset.apply(
                args=(bad_form_data, self.chant_ids)
            ).get()
            self.assertGreater(res["error_count"], 0)
            chant = self.chants[0]
            chant.refresh_from_db()
            self.assertNotEqual(chant.folio, "")

    def test_nonstandard_text_saves_with_warnings_for_each_row(self) -> None:
        data = self.initial_form_data.copy()
        texts = ["Gloria ! Deo [", "Kyrie\r\neleison"]
        for index, text in enumerate(texts):
            data[f"chant_set-{index}-manuscript_full_text_std_spelling"] = text
        result = save_browse_chants_formset.apply(args=(data, self.chant_ids)).get()

        self.assertEqual(result["error_count"], 0)
        self.assertEqual(result["form_errors"], [])
        self.assertEqual(result["non_form_errors"], [])
        for index, text in enumerate(texts):
            chant = Chant.objects.get(pk=data[f"chant_set-{index}-id"])
            self.assertEqual(chant.manuscript_full_text_std_spelling, text)
        warnings = result["text_warnings"]
        self.assertEqual(
            [(warning["form_num"], warning["kind"]) for warning in warnings],
            [(0, "invalid_characters"), (0, "structural"), (1, "invalid_characters")],
        )
        self.assertTrue(
            all(w["field"] == "manuscript_full_text_std_spelling" for w in warnings)
        )
        self.assertIn("<mark>!</mark>", warnings[0]["marked_html"])
        self.assertEqual(warnings[2]["message"].count("line break"), 1)
        self.assertEqual(warnings[2]["marked_html"].count("&#9166;"), 1)

    def test_standard_spelling_brackets_warn_but_save(self) -> None:
        data = self.initial_form_data.copy()
        texts = ("Plena {sum}.", "Plena [sum].")
        for index, text in enumerate(texts):
            data[f"chant_set-{index}-manuscript_full_text_std_spelling"] = text
        result = save_browse_chants_formset.apply(args=(data, self.chant_ids)).get()

        self.assertEqual(result["error_count"], 0)
        for index, text in enumerate(texts):
            chant = Chant.objects.get(pk=data[f"chant_set-{index}-id"])
            self.assertEqual(chant.manuscript_full_text_std_spelling, text)
        warnings = result["text_warnings"]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["form_num"], 0)
        self.assertEqual(warnings[0]["kind"], "invalid_characters")
        self.assertEqual(
            warnings[0]["marked_html"], "Plena <mark>{</mark>sum<mark>}</mark>."
        )

    def test_valid_text_and_incipit_asterisk_save_without_warnings(self) -> None:
        data = self.initial_form_data.copy()
        for index, text in enumerate(["Gloria in excelsis deo", "Kyrie eleison*"]):
            data[f"chant_set-{index}-manuscript_full_text_std_spelling"] = text
        result = save_browse_chants_formset.apply(args=(data, self.chant_ids)).get()

        self.assertEqual(result["error_count"], 0)
        self.assertEqual(result["text_warnings"], [])
        for index in range(2):
            chant = Chant.objects.get(pk=data[f"chant_set-{index}-id"])
            self.assertEqual(
                chant.manuscript_full_text_std_spelling,
                data[f"chant_set-{index}-manuscript_full_text_std_spelling"],
            )

    def test_invalid_formset_does_not_report_saved_text_warnings(self) -> None:
        data = self.initial_form_data.copy()
        data["chant_set-0-manuscript_full_text_std_spelling"] = "Gloria ! Deo"
        data["chant_set-1-folio"] = ""
        before = list(
            Chant.objects.filter(id__in=self.chant_ids)
            .order_by("id")
            .values_list("manuscript_full_text_std_spelling", flat=True)
        )
        result = save_browse_chants_formset.apply(args=(data, self.chant_ids)).get()

        self.assertGreater(result["error_count"], 0)
        self.assertEqual(result["text_warnings"], [])
        self.assertEqual(
            list(
                Chant.objects.filter(id__in=self.chant_ids)
                .order_by("id")
                .values_list("manuscript_full_text_std_spelling", flat=True)
            ),
            before,
        )

    def test_warning_escapes_chant_markup(self) -> None:
        data = self.initial_form_data.copy()
        data["chant_set-0-manuscript_full_text_std_spelling"] = (
            "<script>alert(1)</script>"
        )
        result = save_browse_chants_formset.apply(args=(data, self.chant_ids)).get()

        self.assertEqual(result["error_count"], 0)
        warnings = [w for w in result["text_warnings"] if w["form_num"] == 0]
        self.assertTrue(warnings)
        for warning in warnings:
            self.assertNotIn("<script>", warning["marked_html"])
            self.assertIn("&lt;", warning["marked_html"])


class CheckCantusIdsNotInCiTest(TestCase):
    @patch("main_app.tasks.get_json_from_ci_api")
    def test_invalid_id_split_by_published(self, mock_get_json) -> None:
        mock_get_json.return_value = [{"cid": "001234"}]

        pub_source = make_fake_source(published=True)
        unpub_source = make_fake_source(published=False)
        pub_chant = make_fake_chant(source=pub_source, cantus_id="BADID")
        unpub_chant = make_fake_chant(source=unpub_source, cantus_id="BADID")
        valid_chant = make_fake_chant(source=pub_source, cantus_id="001234")

        result = check_cantus_ids_not_in_ci()
        self.assertIn(pub_chant, result["published"])
        self.assertIn(unpub_chant, result["unpublished"])
        self.assertNotIn(valid_chant, result["published"])

    @patch("main_app.tasks.get_json_from_ci_api")
    def test_reserved_cantus_ids_are_not_reported(self, mock_get_json) -> None:
        # 909999 uncertain, 900000 illegible, 000000 no text or music survives
        mock_get_json.return_value = [{"cid": "001234"}]
        source = make_fake_source(published=True)
        reserved = [
            make_fake_chant(source=source, cantus_id=cid)
            for cid in ("909999", "900000", "000000")
        ]
        unknown = make_fake_chant(source=source, cantus_id="909998")

        result = check_cantus_ids_not_in_ci()
        for chant in reserved:
            self.assertNotIn(chant, result["published"])
        self.assertIn(unknown, result["published"])

    @patch("main_app.tasks.get_json_from_ci_api")
    def test_reserved_cantus_ids_come_from_settings(self, mock_get_json) -> None:
        mock_get_json.return_value = [{"cid": "001234"}]
        source = make_fake_source(published=True)
        listed = make_fake_chant(source=source, cantus_id="909998")
        unlisted = make_fake_chant(source=source, cantus_id="909999")
        with override_settings(RESERVED_CANTUS_IDS={"909998"}):
            result = check_cantus_ids_not_in_ci()
        self.assertNotIn(listed, result["published"])
        self.assertIn(unlisted, result["published"])


class CheckDuplicateFolioSequenceTest(TestCase):
    def test_duplicates_split_by_published(self) -> None:
        pub_source = make_fake_source(published=True)
        unpub_source = make_fake_source(published=False)

        for source in (pub_source, unpub_source):
            make_fake_chant(source=source, folio="001r", c_sequence=1)
            Chant.objects.create(
                source=source,
                folio="001r",
                c_sequence=1,
                manuscript_full_text_std_spelling="test",
            )

        result = check_duplicate_folio_sequence()
        self.assertIn(pub_source.id, [g["source_id"] for g in result["published"]])
        self.assertIn(unpub_source.id, [g["source_id"] for g in result["unpublished"]])


class CheckCantusIdsGenreMismatchTest(TestCase):
    @patch("main_app.tasks.get_json_from_ci_api")
    def test_genre_mismatch_split_by_published(self, mock_get_json) -> None:
        # CI returns H for all IDs bulk fetch, and HV for the per-ID genre fetch
        def side_effect(path, **kwargs):
            if "json-cids" in path:
                return [{"cid": "001234"}]
            return {"info": {"field_genre": "HV"}}

        mock_get_json.side_effect = side_effect

        pub_source = make_fake_source(published=True)
        unpub_source = make_fake_source(published=False)
        pub_chant = make_fake_chant(source=pub_source, cantus_id="001234")
        unpub_chant = make_fake_chant(source=unpub_source, cantus_id="001234")
        # Set genre to H (mismatch with CI's HV)
        h_genre = Genre.objects.get_or_create(
            name="H", defaults={"description": "Hymn"}
        )[0]
        pub_chant.genre = h_genre
        pub_chant.save()
        unpub_chant.genre = h_genre
        unpub_chant.save()

        result = check_cantus_ids_genre_mismatch([pub_chant.id, unpub_chant.id])
        self.assertIn(pub_chant, result["published"])
        self.assertIn(unpub_chant, result["unpublished"])

    @patch("main_app.tasks.get_json_from_ci_api")
    def test_genre_mismatch_with_multiple_local_genres_per_cantus_id(
        self, mock_get_json
    ) -> None:
        # Both chants share cantus_id "001234". CI reports its genre as "H".
        # One chant's local genre matches CI ("H"), the other doesn't ("R"),
        # so only the mismatching one should be flagged.
        def side_effect(path, **kwargs):
            if "json-cids" in path:
                return [{"cid": "001234"}]
            return {"info": {"field_genre": "H"}}

        mock_get_json.side_effect = side_effect

        source = make_fake_source(published=True)
        h_genre = Genre.objects.get_or_create(
            name="H", defaults={"description": "Hymn"}
        )[0]
        r_genre = Genre.objects.get_or_create(
            name="R", defaults={"description": "Responsory"}
        )[0]
        matching_chant = make_fake_chant(
            source=source, cantus_id="001234", genre=h_genre
        )
        mismatching_chant = make_fake_chant(
            source=source, cantus_id="001234", genre=r_genre
        )

        result = check_cantus_ids_genre_mismatch(
            [matching_chant.id, mismatching_chant.id]
        )
        self.assertIn(mismatching_chant, result["published"])
        self.assertNotIn(matching_chant, result["published"])


class CheckPositionServiceMismatchTest(TestCase):
    def test_position_service_mismatch_split_by_published(self) -> None:
        wrong_service = make_fake_service(
            name="M"
        )  # Matins — not valid for B or M position
        pub_source = make_fake_source(published=True)
        unpub_source = make_fake_source(published=False)

        pub_chant = make_fake_chant(
            source=pub_source, position="B", service=wrong_service
        )
        unpub_chant = make_fake_chant(
            source=unpub_source, position="M", service=wrong_service
        )

        valid_service = make_fake_service(name="L")
        valid_chant = make_fake_chant(
            source=pub_source, position="B", service=valid_service
        )

        result = check_position_service_mismatch(
            [pub_chant.id, unpub_chant.id, valid_chant.id]
        )
        self.assertIn(pub_chant, result["published"])
        self.assertIn(unpub_chant, result["unpublished"])
        self.assertNotIn(valid_chant, result["published"])

    def test_position_service_mismatch_flags_null_service(self) -> None:
        pub_source = make_fake_source(published=True)
        no_service_chant = make_fake_chant(
            source=pub_source, position="M", service=None
        )

        result = check_position_service_mismatch([no_service_chant.id])
        self.assertIn(no_service_chant, result["published"])


class CheckBlankCantusIdTest(TestCase):
    def test_blank_cantus_id_split_by_published(self) -> None:
        pub_source = make_fake_source(published=True)
        unpub_source = make_fake_source(published=False)
        pub_chant = make_fake_chant(source=pub_source, cantus_id="")
        unpub_chant = make_fake_chant(source=unpub_source, cantus_id="")
        valid_chant = make_fake_chant(source=pub_source, cantus_id="001234")

        result = check_blank_cantus_id([pub_chant.id, unpub_chant.id, valid_chant.id])
        self.assertIn(pub_chant, result["published"])
        self.assertIn(unpub_chant, result["unpublished"])
        self.assertNotIn(valid_chant, result["published"])


class CheckBlankModeTest(TestCase):
    def test_blank_mode_split_by_published(self) -> None:
        pub_source = make_fake_source(published=True)
        unpub_source = make_fake_source(published=False)
        pub_chant = make_fake_chant(source=pub_source, mode="")
        unpub_chant = make_fake_chant(source=unpub_source, mode="")
        valid_chant = make_fake_chant(source=pub_source, mode="1")

        result = check_blank_mode([pub_chant.id, unpub_chant.id, valid_chant.id])
        self.assertIn(pub_chant, result["published"])
        self.assertIn(unpub_chant, result["unpublished"])
        self.assertNotIn(valid_chant, result["published"])


class CheckBlankInvitatoryDifferentiaTest(TestCase):
    def test_blank_differentia_on_invitatory_genres(self) -> None:
        pub_source = make_fake_source(published=True)
        unpub_source = make_fake_source(published=False)
        genre_I = make_fake_genre(name="I")
        genre_IP = make_fake_genre(name="IP")
        other_genre = make_fake_genre(name="A")

        pub_chant = make_fake_chant(source=pub_source, genre=genre_I, differentia="")
        unpub_chant = make_fake_chant(
            source=unpub_source, genre=genre_IP, differentia=""
        )
        # invitatory with a differentia — should not appear
        valid_invitatory = make_fake_chant(
            source=pub_source, genre=genre_I, differentia="A"
        )
        # non-invitatory with blank differentia — should not appear
        non_invitatory = make_fake_chant(
            source=pub_source, genre=other_genre, differentia=""
        )

        result = check_blank_invitatory_differentia(
            [pub_chant.id, unpub_chant.id, valid_invitatory.id, non_invitatory.id]
        )
        self.assertIn(pub_chant, result["published"])
        self.assertIn(unpub_chant, result["unpublished"])
        self.assertNotIn(valid_invitatory, result["published"])
        self.assertNotIn(non_invitatory, result["published"])


@override_settings(CANTUSDB_HOST="cantusdatabase.org")
class FormatCheckCsvTest(TestCase):
    EXPECTED_BASE_URL = "https://cantusdatabase.org"

    def test_chant_row_links_to_chant_detail_and_flags_published(self) -> None:
        pub_source = make_fake_source(published=True)
        unpub_source = make_fake_source(published=False)
        pub_chant = make_fake_chant(source=pub_source, cantus_id="BADID")
        unpub_chant = make_fake_chant(source=unpub_source, cantus_id="BADID")

        content = _format_check_csv(
            {"published": [pub_chant], "unpublished": [unpub_chant]}
        )
        rows = list(csv.DictReader(io.StringIO(content)))

        pub_row = next(r for r in rows if r["chant_id"] == str(pub_chant.id))
        unpub_row = next(r for r in rows if r["chant_id"] == str(unpub_chant.id))

        expected_link = f'=HYPERLINK("{self.EXPECTED_BASE_URL}/chant/{pub_chant.id}/","{pub_chant.id}")'
        self.assertEqual(pub_row["link"], expected_link)
        self.assertEqual(pub_row["published"], "1")
        self.assertEqual(unpub_row["published"], "0")

    def test_formula_injection_trigger_chars_are_neutralized(self) -> None:
        # The `source` column is now the composed short_heading (institution
        # siglum + shelfmark, #2025), so a trigger char leading the institution
        # siglum must still be neutralized. `cantus_id` is plain free text.
        institution = make_fake_institution(siglum="=cmd|'/c calc'!A1")
        source = make_fake_source(
            published=True, holding_institution=institution, shelfmark="MS 1"
        )
        chant = make_fake_chant(source=source, genre=None, cantus_id="=2+2")

        content = _format_check_csv({"published": [chant], "unpublished": []})
        rows = list(csv.DictReader(io.StringIO(content)))
        row = rows[0]

        self.assertEqual(row["source"], "'=cmd|'/c calc'!A1 MS 1")
        self.assertEqual(row["cantus_id"], "'=2+2")

    def test_duplicate_check_uses_group_header_even_with_no_rows(self) -> None:
        content = _format_check_csv(
            {"published": [], "unpublished": []},
            check_key="duplicate_folio_sequence",
        )
        header = content.splitlines()[0]
        self.assertEqual(header, "link,source_id,folio,sequence,count,ids,published")

    def test_position_service_mismatch_shows_position_and_service_not_mode(
        self,
    ) -> None:
        source = make_fake_source(published=True)
        vespers = make_fake_service(name="V")
        chant = make_fake_chant(source=source, position="M", service=vespers, mode="3")

        content = _format_check_csv(
            {"published": [chant], "unpublished": []},
            check_key="position_service_mismatch",
        )
        rows = list(csv.DictReader(io.StringIO(content)))
        row = rows[0]

        self.assertNotIn("mode", row)
        self.assertEqual(row["position"], "M")
        self.assertEqual(row["service"], "V")

    def test_duplicate_group_row_links_to_source_folio(self) -> None:
        source = make_fake_source(published=True)
        make_fake_chant(source=source, folio="001r", c_sequence=1)
        Chant.objects.create(
            source=source,
            folio="001r",
            c_sequence=1,
            manuscript_full_text_std_spelling="test",
        )

        result = check_duplicate_folio_sequence()
        content = _format_check_csv(result)
        rows = list(csv.DictReader(io.StringIO(content)))

        row = next(r for r in rows if r["source_id"] == str(source.id))
        expected_link = f'=HYPERLINK("{self.EXPECTED_BASE_URL}/source/{source.id}/chants/?folio=001r","{source.id}")'
        self.assertEqual(row["link"], expected_link)
        self.assertEqual(row["published"], "1")

    def test_sequence_duplicate_group_row_links_to_source_not_chants(self) -> None:
        # Bower-segment sources hold only Sequences, so SourceBrowseChantsView
        # (the /chants/ page) 404s for them; the row must link to the source
        # detail page instead.
        source = make_fake_source(
            published=True, segment_name="Bower Sequence Database"
        )
        Sequence.objects.create(source=source, folio="001r", s_sequence="1")
        Sequence.objects.create(source=source, folio="001r", s_sequence="1")

        result = check_duplicate_folio_sequence()
        content = _format_check_csv(result, check_key="duplicate_folio_sequence")
        rows = list(csv.DictReader(io.StringIO(content)))

        row = next(r for r in rows if r["source_id"] == str(source.id))
        expected_link = (
            f'=HYPERLINK("{self.EXPECTED_BASE_URL}/source/{source.id}/","{source.id}")'
        )
        self.assertEqual(row["link"], expected_link)
        self.assertEqual(row["published"], "1")

    def test_source_column_uses_composed_heading_not_legacy_siglum(self) -> None:
        """The `source` column shows `Source.short_heading` (institution siglum
        + shelfmark), not the frozen `Source.siglum` column. See #2025.
        """
        institution = make_fake_institution(siglum="V-CVbav")
        source = make_fake_source(
            published=True,
            shelfmark="San Pietro B.79",
            holding_institution=institution,
        )
        # The stale value the report used to print.
        Source.objects.filter(id=source.id).update(siglum="V-CVbav B.79")
        chant = make_fake_chant(source=source)

        content = _format_check_csv({"published": [chant], "unpublished": []})
        rows = list(csv.DictReader(io.StringIO(content)))

        self.assertEqual(rows[0]["source"], "V-CVbav San Pietro B.79")
        self.assertNotIn("V-CVbav B.79", content)

    def test_source_column_falls_back_to_cantus_without_usable_siglum(self) -> None:
        institution = make_fake_institution(is_private_collector=True)
        source = make_fake_source(
            published=True, shelfmark="MS 123", holding_institution=institution
        )
        chant = make_fake_chant(source=source)

        content = _format_check_csv({"published": [chant], "unpublished": []})
        rows = list(csv.DictReader(io.StringIO(content)))

        self.assertEqual(rows[0]["source"], "Cantus MS 123")


class PrivateMediaStorageTest(SimpleTestCase):
    """Unit tests for the storage mechanics, independent of the model using it."""

    def test_location_resolves_from_private_media_root_setting(self) -> None:
        with override_settings(PRIVATE_MEDIA_ROOT="/tmp/one"):
            self.assertEqual(private_media_storage().location, "/tmp/one")

    def test_location_tracks_setting_changes(self) -> None:
        # base_location/location must be recomputed on override_settings,
        # not resolved once at __init__ time, or tests using TempMediaRootMixin
        # would silently write into the real private media volume.
        storage = private_media_storage()
        with override_settings(PRIVATE_MEDIA_ROOT="/tmp/one"):
            self.assertEqual(storage.location, "/tmp/one")
        with override_settings(PRIVATE_MEDIA_ROOT="/tmp/two"):
            self.assertEqual(storage.location, "/tmp/two")

    def test_location_is_independent_of_media_root(self) -> None:
        with override_settings(
            MEDIA_ROOT="/tmp/media", PRIVATE_MEDIA_ROOT="/tmp/private"
        ):
            self.assertEqual(private_media_storage().location, "/tmp/private")


class TempMediaRootMixin:
    """Sandboxes FileField writes to temp dirs instead of the real media volumes."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls._media_root = tempfile.mkdtemp()
        cls._private_media_root = tempfile.mkdtemp()
        cls._media_root_override = override_settings(
            MEDIA_ROOT=cls._media_root,
            PRIVATE_MEDIA_ROOT=cls._private_media_root,
        )
        cls._media_root_override.enable()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._media_root_override.disable()
        shutil.rmtree(cls._media_root, ignore_errors=True)
        shutil.rmtree(cls._private_media_root, ignore_errors=True)
        super().tearDownClass()


# Data checks are gated off outside production; the dev/test stack runs with
# PROJECT_ENVIRONMENT=DEVELOPMENT, so pin the flag on rather than letting the
# ambient environment decide whether these tests exercise anything.
@override_settings(DATA_CHECKS_ENABLED=True)
class RunDataChecksTest(TempMediaRootMixin, TestCase):

    def _patch_checks(self):
        empty_result = {"published": [], "unpublished": []}
        patcher = patch.multiple(
            "main_app.tasks",
            check_cantus_ids_not_in_ci=DEFAULT,
            check_duplicate_folio_sequence=DEFAULT,
            check_cantus_ids_genre_mismatch=DEFAULT,
            check_position_service_mismatch=DEFAULT,
            check_blank_cantus_id=DEFAULT,
            check_blank_mode=DEFAULT,
            check_blank_invitatory_differentia=DEFAULT,
            replace_merged_cantus_ids=DEFAULT,
        )
        mocks = patcher.start()
        self.addCleanup(patcher.stop)
        for mock in mocks.values():
            mock.return_value = empty_result
        mocks["replace_merged_cantus_ids"].return_value = {
            "replaced": [],
            "needs_decision": [],
            "error": None,
        }
        return mocks

    def test_skips_everything_when_no_recipients(self) -> None:
        """When no recipients are configured, the check window is not
        consumed: no checks run and `last_run` is left untouched, so the
        full check runs once recipients are eventually added."""
        config = DataCheckConfig.objects.create(
            frequency=DataCheckConfig.Frequency.DAILY
        )

        mocks = self._patch_checks()
        run_data_checks.apply().get()

        mocks["check_blank_mode"].assert_not_called()
        self.assertEqual(len(mail.outbox), 0)
        config.refresh_from_db()
        self.assertIsNone(config.last_run)

    @override_settings(DATA_CHECKS_ENABLED=False)
    def test_skips_everything_when_disabled(self) -> None:
        """Outside production the task is a no-op: no checks run, no mail is
        sent, no report is stored, and `last_run` is left untouched."""
        config = DataCheckConfig.objects.create(
            frequency=DataCheckConfig.Frequency.DAILY
        )
        config.recipients.add(make_fake_user(is_superuser=True))

        mocks = self._patch_checks()
        run_data_checks.apply().get()

        mocks["check_blank_mode"].assert_not_called()
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(DataCheckReport.objects.count(), 0)
        config.refresh_from_db()
        self.assertIsNone(config.last_run)

    def test_sends_email_to_recipients_with_attachments(self) -> None:
        config = DataCheckConfig.objects.create(
            frequency=DataCheckConfig.Frequency.DAILY
        )
        recipient = make_fake_user(is_superuser=True)
        config.recipients.add(recipient)

        self._patch_checks()
        run_data_checks.apply().get()

        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        self.assertEqual(sent.to, [recipient.email])
        self.assertEqual(len(sent.attachments), 1)
        filename, content, mimetype = sent.attachments[0]
        self.assertTrue(filename.endswith(".zip"))
        self.assertEqual(mimetype, "application/zip")
        with zipfile.ZipFile(io.BytesIO(content)) as zip_file:
            self.assertEqual(
                set(zip_file.namelist()),
                {f"{key}.csv" for key in CHECK_LABELS}
                | {"merged_cantus_ids_replaced.csv"},
            )
        config.refresh_from_db()
        self.assertIsNotNone(config.last_run)

        self.assertEqual(DataCheckReport.objects.count(), 1)
        report = DataCheckReport.objects.first()
        self.assertTrue(report.file.name)
        self.assertFalse(report.completed)

    def test_report_lists_replaced_merged_cantus_ids(self) -> None:
        config = DataCheckConfig.objects.create(
            frequency=DataCheckConfig.Frequency.DAILY
        )
        config.recipients.add(make_fake_user(is_superuser=True))
        mocks = self._patch_checks()
        row = {
            "kind": "chant",
            "id": 123,
            "source": "A-Wn 1799",
            "published": True,
            "folio": "012r",
            "incipit": "Ave",
            "cantus_id": "003465",
            "new_cantus_id": "003466",
            "chain": "003465 → 003466",
            "merged": "2026-12-01",
            "note": "",
        }
        decision = {**row, "id": 124, "new_cantus_id": "", "note": "two IDs"}
        mocks["replace_merged_cantus_ids"].return_value = {
            "replaced": [row],
            "needs_decision": [decision],
            "error": None,
        }

        run_data_checks.apply().get()

        sent = mail.outbox[0]
        self.assertIn("Merged Cantus IDs: replaced in 1 record(s)", sent.body)
        self.assertIn("1 record(s) use an ID merged into more than one ID", sent.body)
        with zipfile.ZipFile(io.BytesIO(sent.attachments[0][1])) as zip_file:
            replaced = list(
                csv.DictReader(
                    io.StringIO(
                        zip_file.read("merged_cantus_ids_replaced.csv").decode()
                    )
                )
            )
            self.assertIn("merged_cantus_ids_need_a_decision.csv", zip_file.namelist())
        self.assertEqual(replaced[0]["cantus_id"], "003465")
        self.assertEqual(replaced[0]["new_cantus_id"], "003466")
        self.assertTrue(replaced[0]["link"].endswith("/chant/123"))

    def test_report_says_when_cantus_index_could_not_be_reached(self) -> None:
        config = DataCheckConfig.objects.create(
            frequency=DataCheckConfig.Frequency.DAILY
        )
        config.recipients.add(make_fake_user(is_superuser=True))
        mocks = self._patch_checks()
        mocks["replace_merged_cantus_ids"].return_value = {
            "replaced": [],
            "needs_decision": [],
            "error": "Couldn't get the list of merged Cantus IDs from Cantus Index.",
        }
        run_data_checks.apply().get()
        self.assertIn("None were replaced this time.", mail.outbox[0].body)


@override_settings(
    DATA_CHECKS_ENABLED=True,
    CANTUS_ID_MERGES_SINCE=date(2026, 11, 25),
    CANTUS_ID_MERGES_INCLUDE_SEQUENCES=False,
)
class DataChecksMergedIdsAfterAFailedRunTest(TempMediaRootMixin, TestCase):
    """#2382 review: a run that failed after replacing IDs lost them from the
    report, and the retry's list was empty."""

    MERGES = [{"old": "000300", "new": "000400", "date": "2026-11-25"}]

    def setUp(self) -> None:
        config = DataCheckConfig.objects.create(
            frequency=DataCheckConfig.Frequency.DAILY
        )
        config.recipients.add(make_fake_user(is_superuser=True))
        self.chant = make_fake_chant(cantus_id="000300")

    def run_checks(self, **check_patch: Any) -> None:
        check = check_patch or {"return_value": {"published": [], "unpublished": []}}
        with patch(
            "main_app.cantus_id_merges.get_merged_cantus_ids",
            return_value=self.MERGES,
        ), patch("main_app.tasks.check_cantus_ids_not_in_ci", **check), patch(
            # run again without waiting a day
            "main_app.tasks.FREQUENCY_DELTAS",
            {},
        ):
            run_data_checks.apply(throw=True).get()

    def replaced_in_last_report(self) -> list[tuple[str, str, str]]:
        report = DataCheckReport.objects.order_by("-created_at").first()
        with zipfile.ZipFile(io.BytesIO(report.file.read())) as zip_file:
            text = zip_file.read("merged_cantus_ids_replaced.csv").decode()
        return [
            (row["id"], row["cantus_id"], row["new_cantus_id"])
            for row in csv.DictReader(io.StringIO(text))
        ]

    def test_the_retry_lists_what_the_failed_run_replaced(self) -> None:
        with self.assertRaises(RuntimeError):
            self.run_checks(side_effect=RuntimeError("check failed"))
        self.chant.refresh_from_db()
        self.assertEqual(self.chant.cantus_id, "000400")
        self.assertFalse(DataCheckReport.objects.exists())
        self.assertIsNone(DataCheckConfig.objects.get().last_run)

        self.run_checks()
        self.assertEqual(
            self.replaced_in_last_report(), [(str(self.chant.id), "000300", "000400")]
        )

    def test_a_replacement_is_reported_once(self) -> None:
        self.run_checks()
        self.assertEqual(
            self.replaced_in_last_report(), [(str(self.chant.id), "000300", "000400")]
        )
        # reports are deleted once dealt with; that doesn't bring it back
        DataCheckReport.objects.all().delete()
        self.run_checks()
        self.assertEqual(self.replaced_in_last_report(), [])


class DataCheckReportAdminTest(TempMediaRootMixin, TestCase):

    def setUp(self) -> None:
        self.superuser = make_fake_user(is_superuser=True)
        self.client.force_login(self.superuser)

    def _make_report(self) -> DataCheckReport:
        return DataCheckReport.objects.create(
            file=ContentFile(b"fake zip contents", name="report.zip")
        )

    def test_add_view_is_disabled(self) -> None:
        url = reverse("admin:main_app_datacheckreport_add")
        response = self.client.get(url)
        # has_add_permission=False -> 403.
        self.assertEqual(response.status_code, 403)

    def test_changelist_shows_download_link(self) -> None:
        report = self._make_report()
        url = reverse("admin:main_app_datacheckreport_changelist")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        download_url = reverse(
            "admin:main_app_datacheckreport_download", args=[report.pk]
        )
        self.assertContains(response, download_url)
        self.assertContains(response, "Download")

    def test_download_view_streams_file_contents(self) -> None:
        report = self._make_report()
        url = reverse("admin:main_app_datacheckreport_download", args=[report.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"fake zip contents")

    def test_download_view_requires_staff(self) -> None:
        self.client.logout()
        report = self._make_report()
        url = reverse("admin:main_app_datacheckreport_download", args=[report.pk])
        response = self.client.get(url)
        self.assertNotEqual(response.status_code, 200)

    def test_download_view_returns_404_for_unknown_pk(self) -> None:
        url = reverse("admin:main_app_datacheckreport_download", args=[999999])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

    def test_download_view_sets_attachment_filename(self) -> None:
        report = self._make_report()
        stored_filename = report.file.name.rsplit("/", 1)[-1]
        url = reverse("admin:main_app_datacheckreport_download", args=[report.pk])
        response = self.client.get(url)
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertIn(stored_filename, response.headers["Content-Disposition"])

    def test_file_is_not_stored_under_public_media_root(self) -> None:
        """Reports must live outside MEDIA_ROOT, which nginx serves publicly."""
        report = self._make_report()
        absolute_path = report.file.path
        self.assertFalse(absolute_path.startswith(str(settings.MEDIA_ROOT)))
        self.assertTrue(absolute_path.startswith(str(settings.PRIVATE_MEDIA_ROOT)))

    def test_changelist_allows_marking_completed_via_list_editable(self) -> None:
        report = self._make_report()
        url = reverse("admin:main_app_datacheckreport_changelist")
        response = self.client.post(
            url,
            {
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(report.id),
                "form-0-completed": "on",
                "_save": "Save",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        report.refresh_from_db()
        self.assertTrue(report.completed)

    def test_change_view_allows_editing_notes(self) -> None:
        report = self._make_report()
        url = reverse("admin:main_app_datacheckreport_change", args=[report.id])
        response = self.client.post(
            url,
            {"completed": "on", "notes": "reviewed, looks fine"},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        report.refresh_from_db()
        self.assertTrue(report.completed)
        self.assertEqual(report.notes, "reviewed, looks fine")

    def test_delete_view_removes_file_from_storage(self) -> None:
        report = self._make_report()
        file_name = report.file.name
        storage = report.file.storage
        self.assertTrue(storage.exists(file_name))

        url = reverse("admin:main_app_datacheckreport_delete", args=[report.id])
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, {"post": "yes"}, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(DataCheckReport.objects.count(), 0)
        self.assertFalse(storage.exists(file_name))
