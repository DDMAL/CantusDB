"""
Bulk edit must not leave two chants in a source with the same folio and
sequence (#2253). Only the end state counts, so swapping two chants'
numbers in one save is still allowed.
"""

import json
from typing import Any, Dict

from django import forms
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from main_app.forms import (
    DUPLICATE_PLACE_ERROR,
    BrowseChantsBulkEditForm,
    BrowseChantsBulkEditFormset,
    ChantEditForm,
)
from main_app.models import Chant
from main_app.tests.make_fakes import (
    make_fake_chant,
    make_fake_source,
    make_fake_user,
)


class BulkEditDuplicateSequenceTest(TestCase):
    def setUp(self) -> None:
        self.source = make_fake_source()
        self.first = make_fake_chant(
            source=self.source, folio="001r", c_sequence=1, position="A"
        )
        self.second = make_fake_chant(
            source=self.source, folio="001r", c_sequence=2, position="A"
        )
        # On the same folio but not on the page being edited (e.g. another
        # page of results or filtered out).
        self.unlisted = make_fake_chant(source=self.source, folio="001r", c_sequence=3)

    def form_data(self, chants: list) -> Dict[str, Any]:
        """The bulk edit form for `chants` as a browser submits it, unchanged."""
        queryset = Chant.objects.filter(pk__in=[chant.pk for chant in chants])
        formset = BrowseChantsBulkEditFormset(queryset=queryset)
        data = {
            f"chant_set-{key}": str(value)
            for key, value in formset.management_form.initial.items()
        }
        for index, form in enumerate(formset.forms):
            for key, value in form.initial.items():
                data[f"chant_set-{index}-{key}"] = "" if value is None else str(value)
        self.row = {form.instance.pk: index for index, form in enumerate(formset.forms)}
        return data

    def bound(self, chants: list, data: Dict[str, Any]):
        queryset = Chant.objects.filter(pk__in=[chant.pk for chant in chants])
        return BrowseChantsBulkEditFormset(data=data, queryset=queryset)

    def test_two_rows_given_the_same_number_are_refused(self) -> None:
        chants = [self.first, self.second]
        data = self.form_data(chants)
        data[f"chant_set-{self.row[self.second.pk]}-c_sequence"] = "1"
        formset = self.bound(chants, data)
        self.assertFalse(formset.is_valid())
        # On the row that was moved, in the add and edit pages' words.
        moved = formset.forms[self.row[self.second.pk]]
        self.assertEqual(moved.non_field_errors(), [DUPLICATE_PLACE_ERROR])
        self.assertFalse(formset.forms[self.row[self.first.pk]].errors)
        self.assertFalse(formset.non_form_errors())

    def test_two_moved_rows_on_the_same_number_both_get_the_error(self) -> None:
        chants = [self.first, self.second]
        data = self.form_data(chants)
        data[f"chant_set-{self.row[self.first.pk]}-c_sequence"] = "7"
        data[f"chant_set-{self.row[self.second.pk]}-c_sequence"] = "7"
        formset = self.bound(chants, data)
        self.assertFalse(formset.is_valid())
        for form in formset.forms:
            self.assertEqual(form.non_field_errors(), [DUPLICATE_PLACE_ERROR])

    def test_clash_with_a_chant_not_on_the_page_is_refused(self) -> None:
        chants = [self.first, self.second]
        data = self.form_data(chants)
        data[f"chant_set-{self.row[self.second.pk]}-c_sequence"] = "3"
        formset = self.bound(chants, data)
        self.assertFalse(formset.is_valid())
        self.assertEqual(
            formset.forms[self.row[self.second.pk]].non_field_errors(),
            [DUPLICATE_PLACE_ERROR],
        )

    def test_moving_to_another_folio_that_is_taken_is_refused(self) -> None:
        make_fake_chant(source=self.source, folio="002r", c_sequence=1)
        chants = [self.first, self.second]
        data = self.form_data(chants)
        data[f"chant_set-{self.row[self.second.pk]}-folio"] = "002r"
        data[f"chant_set-{self.row[self.second.pk]}-c_sequence"] = "1"
        self.assertFalse(self.bound(chants, data).is_valid())

    def test_swapping_two_numbers_is_allowed(self) -> None:
        chants = [self.first, self.second]
        data = self.form_data(chants)
        data[f"chant_set-{self.row[self.first.pk]}-c_sequence"] = "2"
        data[f"chant_set-{self.row[self.second.pk]}-c_sequence"] = "1"
        formset = self.bound(chants, data)
        self.assertTrue(formset.is_valid(), formset.non_form_errors())
        formset.save()
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertEqual((self.first.c_sequence, self.second.c_sequence), (2, 1))

    def test_renumbering_to_a_free_number_is_allowed(self) -> None:
        chants = [self.first, self.second]
        data = self.form_data(chants)
        data[f"chant_set-{self.row[self.second.pk]}-c_sequence"] = "4"
        self.assertTrue(self.bound(chants, data).is_valid())

    def test_a_leading_zero_is_not_a_move(self) -> None:
        # "01" for a chant at 1 doesn't move it, even where 1 is already
        # shared by an older duplicate.
        Chant.objects.filter(pk=self.unlisted.pk).update(c_sequence=1)
        chants = [self.first, self.second]
        data = self.form_data(chants)
        data[f"chant_set-{self.row[self.first.pk]}-c_sequence"] = "01"
        formset = self.bound(chants, data)
        self.assertTrue(formset.is_valid(), [f.errors for f in formset.forms])

    def test_an_existing_duplicate_does_not_block_unrelated_edits(self) -> None:
        # Duplicates already in the data (228 groups on production) must not
        # stop someone from saving other changes on the page.
        Chant.objects.filter(pk=self.unlisted.pk).update(c_sequence=2)
        chants = [self.first, self.second]
        data = self.form_data(chants)
        data[f"chant_set-{self.row[self.first.pk]}-position"] = "B"
        self.assertTrue(self.bound(chants, data).is_valid())


class BulkEditTaskDuplicateTest(TestCase):
    """Through the background save the page uses: refused, nothing written."""

    setUp = BulkEditDuplicateSequenceTest.setUp
    form_data = BulkEditDuplicateSequenceTest.form_data

    def test_task_reports_the_clash_and_saves_nothing(self) -> None:
        from main_app.tasks import save_browse_chants_formset

        chants = [self.first, self.second]
        data = self.form_data(chants)
        data[f"chant_set-{self.row[self.second.pk]}-c_sequence"] = "1"
        data[f"chant_set-{self.row[self.first.pk]}-position"] = "B"
        result = save_browse_chants_formset.apply(
            args=(data, [c.pk for c in chants])
        ).get()
        self.assertGreater(result["error_count"], 0)
        # Shown by the page as "Error on chant 2: A chant with this folio
        # and sequence already exists."
        self.assertEqual(
            result["form_errors"],
            [(self.row[self.second.pk], "__all__", DUPLICATE_PLACE_ERROR)],
        )
        self.assertEqual(result["non_form_errors"], [])
        self.second.refresh_from_db()
        self.first.refresh_from_db()
        self.assertEqual(self.second.c_sequence, 2)
        self.assertEqual(self.first.position, "A")


class SavesTakeTurnsTest(TestCase):
    """Add, edit and bulk edit lock the source while checking and saving."""

    def setUp(self) -> None:
        self.source = make_fake_source()
        self.user = make_fake_user(is_superuser=True)
        self.client.force_login(self.user)
        self.chant = make_fake_chant(source=self.source, folio="001r", c_sequence=1)

    def locks_source(self, do) -> bool:
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as ctx:
            do()
        return any(
            "FOR UPDATE" in q["sql"] and "main_app_source" in q["sql"]
            for q in ctx.captured_queries
        )

    def test_add_chant(self) -> None:
        self.assertTrue(
            self.locks_source(
                lambda: self.client.post(
                    reverse("chant-create", args=[self.source.id]),
                    {
                        "manuscript_full_text_std_spelling": "Amen",
                        "folio": "001r",
                        "c_sequence": "2",
                    },
                )
            )
        )

    def test_edit_chant(self) -> None:
        self.assertTrue(
            self.locks_source(
                lambda: self.client.post(
                    reverse("source-edit-chants", args=[self.source.id])
                    + f"?pk={self.chant.pk}",
                    {"folio": "001r", "c_sequence": "1", "pk": self.chant.pk},
                )
            )
        )

    def test_bulk_edit(self) -> None:
        from main_app.tasks import save_browse_chants_formset

        test = BulkEditDuplicateSequenceTest()
        data = test.form_data([self.chant])
        self.assertTrue(
            self.locks_source(
                lambda: save_browse_chants_formset.apply(
                    args=(data, [self.chant.pk])
                ).get()
            )
        )


class DoubleSubmitTest(TransactionTestCase):
    """
    Two add-chant requests for the same folio and sequence at the same moment
    (a Save clicked twice): only one chant is created. A pause inside the
    form check makes the two requests overlap every time.
    """

    def test_only_one_chant_is_created(self) -> None:
        import threading
        import time
        from unittest import mock

        from django.db import connection

        from main_app.forms import ChantCreateForm

        source = make_fake_source()
        user = make_fake_user(is_superuser=True)
        original_clean = ChantCreateForm.clean

        def slow_clean(form):
            result = original_clean(form)
            time.sleep(0.5)
            return result

        statuses = []

        def submit() -> None:
            from django.test import Client

            client = Client()
            client.force_login(user)
            response = client.post(
                reverse("chant-create", args=[source.id]),
                {
                    "manuscript_full_text_std_spelling": "Alleluia",
                    "folio": "009r",
                    "c_sequence": "1",
                },
            )
            statuses.append(response.status_code)
            connection.close()

        with mock.patch.object(ChantCreateForm, "clean", slow_clean):
            threads = [threading.Thread(target=submit) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        self.assertEqual(
            Chant.objects.filter(source=source, folio="009r", c_sequence=1).count(), 1
        )
        # One redirect (saved), one page shown again with the error.
        self.assertEqual(sorted(statuses), [200, 302])


class AdminChantFormTest(TestCase):
    def setUp(self) -> None:
        self.source = make_fake_source()
        make_fake_chant(source=self.source, folio="001r", c_sequence=1)
        self.other = make_fake_chant(source=self.source, folio="001r", c_sequence=2)

    def bound(self, sequence: Any):
        from main_app.forms import AdminChantForm

        form = AdminChantForm(instance=self.other)
        data = {**form.initial, "c_sequence": sequence, "source": self.source.pk}
        data = {
            k: v for k, v in data.items() if v is not None and not isinstance(v, list)
        }
        return AdminChantForm(data=data, instance=self.other)

    def test_admin_refuses_a_taken_place(self) -> None:
        bound = self.bound(1)
        bound.is_valid()
        self.assertEqual(bound.errors["c_sequence"], [DUPLICATE_PLACE_ERROR])

    def test_a_sequence_that_is_not_a_number_is_a_field_error(self) -> None:
        bound = self.bound("one")
        self.assertFalse(bound.is_valid())
        self.assertIn("c_sequence", bound.errors)
        self.assertNotIn(DUPLICATE_PLACE_ERROR, bound.errors["c_sequence"])

    def test_admin_takes_turns_with_the_other_saves(self) -> None:
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as ctx:
            self.bound(3).is_valid()
        self.assertTrue(
            any(
                "FOR UPDATE" in q["sql"] and "main_app_source" in q["sql"]
                for q in ctx.captured_queries
            )
        )


class StaleBulkEditPageTest(TestCase):
    """
    A bulk-edit page opened before someone else changed a chant must not put
    the old values back when saved (#2253: "numbers I'd fixed showing up
    again").
    """

    def setUp(self) -> None:
        self.source = make_fake_source()
        self.first = make_fake_chant(
            source=self.source, folio="001r", c_sequence=1, position="A"
        )
        self.second = make_fake_chant(
            source=self.source, folio="001r", c_sequence=2, position="A"
        )

    def open_page(self):
        test = BulkEditDuplicateSequenceTest()
        data = test.form_data([self.first, self.second])
        return data, test.row

    def save(self, data):
        from main_app.tasks import save_browse_chants_formset

        return save_browse_chants_formset.apply(
            args=(data, [self.first.pk, self.second.pk])
        ).get()

    def test_old_page_does_not_undo_someone_elses_fix(self) -> None:
        data, row = self.open_page()
        # Someone else, in another tab, renumbers the second chant.
        self.second.c_sequence = 5
        self.second.save()
        # The old page is saved with a change to the second chant's text;
        # its sequence field still shows 2.
        data[f"chant_set-{row[self.second.pk]}-manuscript_full_text_std_spelling"] = (
            "Changed on the old page"
        )
        result = self.save(data)
        self.second.refresh_from_db()
        self.assertEqual(self.second.c_sequence, 5)
        self.assertGreater(result["error_count"], 0)

    def test_untouched_rows_on_an_old_page_are_fine(self) -> None:
        data, row = self.open_page()
        self.second.c_sequence = 5
        self.second.save()
        # Only the first chant is changed on the old page.
        data[f"chant_set-{row[self.first.pk]}-position"] = "B"
        result = self.save(data)
        self.assertEqual(result["error_count"], 0)
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertEqual((self.first.position, self.second.c_sequence), ("B", 5))

    def test_the_stale_row_is_named_in_the_error(self) -> None:
        data, row = self.open_page()
        self.second.c_sequence = 5
        self.second.save()
        data[f"chant_set-{row[self.second.pk]}-position"] = "B"
        result = self.save(data)
        self.assertEqual(
            result["form_errors"],
            [
                (
                    row[self.second.pk],
                    "__all__",
                    BrowseChantsBulkEditForm.STALE_ROW_ERROR,
                )
            ],
        )
        # Nothing on the page is saved.
        self.assertNotEqual(Chant.objects.get(pk=self.second.pk).position, "B")

    def test_the_same_page_can_save_again_after_its_own_save(self) -> None:
        # The page stays open after a save with text warnings, and the user
        # may save again from it.
        data, row = self.open_page()
        data[f"chant_set-{row[self.first.pk]}-c_sequence"] = "7"
        first_result = self.save(data)
        self.assertEqual(first_result["error_count"], 0)
        # Without the values the save sent back, the page's own save would
        # look like someone else's change.
        stale = dict(data)
        stale[f"chant_set-{row[self.first.pk]}-position"] = "B"
        self.assertGreater(self.save(stale)["error_count"], 0)
        # The page updates its rows with them, as chant_list.js does.
        for number, loaded in enumerate(first_result["loaded"]):
            data[f"chant_set-{number}-loaded"] = loaded
        data[f"chant_set-{row[self.first.pk]}-position"] = "B"
        second_result = self.save(data)
        self.assertEqual(second_result["error_count"], 0)
        self.first.refresh_from_db()
        self.assertEqual((self.first.c_sequence, self.first.position), (7, "B"))

    def test_a_leading_zero_row_is_not_counted_as_changed(self) -> None:
        # The page can show "001" for a chant saved as 1. That row isn't
        # edited, so a change made to it elsewhere doesn't block the save.
        data, row = self.open_page()
        data[f"chant_set-{row[self.first.pk]}-c_sequence"] = "001"
        self.first.position = "Z"
        self.first.save()
        data[f"chant_set-{row[self.second.pk]}-position"] = "B"
        result = self.save(data)
        self.assertEqual(result["error_count"], 0)
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertEqual((self.first.position, self.second.position), ("Z", "B"))

    def test_a_page_opened_before_this_change_still_saves(self) -> None:
        # A page loaded before the deploy has no `loaded` values; it saves as
        # it did before.
        data, row = self.open_page()
        data = {k: v for k, v in data.items() if not k.endswith("-loaded")}
        data[f"chant_set-{row[self.first.pk]}-position"] = "B"
        self.assertEqual(self.save(data)["error_count"], 0)
        self.first.refresh_from_db()
        self.assertEqual(self.first.position, "B")

    def test_values_are_compared_as_the_browser_sends_them(self) -> None:
        # A browser sends text box line breaks as CRLF and may add spaces;
        # an unchanged row must not count as changed (or as stale).
        self.second.manuscript_full_text_std_spelling = "Alleluia\nAmen"
        self.second.save()
        data, row = self.open_page()
        data[f"chant_set-{row[self.second.pk]}-manuscript_full_text_std_spelling"] = (
            "Alleluia\r\nAmen "
        )
        data[f"chant_set-{row[self.first.pk]}-position"] = "B"
        result = self.save(data)
        self.assertEqual(result["error_count"], 0)


class StaleChantEditPageTest(TestCase):
    """
    A chant edit page left open must not put back values someone changed in
    the meantime, e.g. sequence numbers renumbered in bulk edit (#2253).
    """

    def setUp(self) -> None:
        self.source = make_fake_source()
        self.proofreader = make_fake_user(is_superuser=True)
        self.chant = make_fake_chant(
            source=self.source, folio="001r", c_sequence=1, indexing_notes="old"
        )
        self.other = make_fake_chant(source=self.source, folio="001r", c_sequence=2)

    def url(self) -> str:
        return (
            reverse("source-edit-chants", args=[self.source.id])
            + f"?pk={self.chant.pk}"
        )

    def open_page(self, user=None) -> Dict[str, Any]:
        """Load the edit page and return what the browser would post, unchanged."""
        self.client.force_login(user or self.proofreader)
        form = self.client.get(self.url()).context["form"]
        data: Dict[str, Any] = {"pk": self.chant.pk}
        for field in form:
            value = field.value()
            if isinstance(field.field, forms.BooleanField):
                if value:
                    data[field.name] = "on"
            elif isinstance(value, (list, tuple)):
                data[field.name] = [str(item) for item in value]
            else:
                data[field.name] = "" if value is None else str(value)
        return data

    def change(self, chant: Chant, **values: Any) -> None:
        """Someone else saves the chant (e.g. in bulk edit or another tab)."""
        Chant.objects.filter(pk=chant.pk).update(**values)

    def test_old_page_keeps_a_renumbering_it_did_not_touch(self) -> None:
        data = self.open_page()
        self.change(self.chant, c_sequence=5)
        data["indexing_notes"] = "new"
        response = self.client.post(self.url(), data)
        self.assertEqual(response.status_code, 302)
        self.chant.refresh_from_db()
        self.assertEqual((self.chant.c_sequence, self.chant.indexing_notes), (5, "new"))

    def test_folio_sequence_check_sees_the_current_numbers(self) -> None:
        # The two chants were swapped after the page was opened; the page's
        # old number (1) now belongs to the other chant.
        data = self.open_page()
        self.change(self.chant, c_sequence=99)
        self.change(self.other, c_sequence=1)
        self.change(self.chant, c_sequence=2)
        data["indexing_notes"] = "new"
        response = self.client.post(self.url(), data)
        self.assertEqual(response.status_code, 302)
        self.chant.refresh_from_db()
        self.assertEqual((self.chant.c_sequence, self.chant.indexing_notes), (2, "new"))

    def test_changing_a_field_someone_else_changed_is_refused(self) -> None:
        data = self.open_page()
        self.change(self.chant, c_sequence=5)
        data["c_sequence"] = "3"
        data["indexing_notes"] = "new"
        response = self.client.post(self.url(), data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["form"].non_field_errors()),
            [ChantEditForm.STALE_ERROR, ChantEditForm.RELOAD_ERROR],
        )
        self.assertContains(
            response,
            "This chant was changed after you opened this page. "
            "Reload the page and make your change again.",
        )
        self.chant.refresh_from_db()
        self.assertEqual((self.chant.c_sequence, self.chant.indexing_notes), (5, "old"))

    def test_other_errors_come_between_the_two_sentences(self) -> None:
        data = self.open_page()
        self.change(self.chant, c_sequence=5)
        # 2 belongs to the other chant.
        data["c_sequence"] = "2"
        response = self.client.post(self.url(), data)
        self.assertEqual(
            list(response.context["form"].non_field_errors()),
            [
                ChantEditForm.STALE_ERROR,
                "A chant with this folio and sequence already exists.",
                ChantEditForm.RELOAD_ERROR,
            ],
        )

    def test_making_the_same_change_is_fine(self) -> None:
        data = self.open_page()
        self.change(self.chant, c_sequence=5)
        data["c_sequence"] = "5"
        response = self.client.post(self.url(), data)
        self.assertEqual(response.status_code, 302)

    def test_proofreading_set_meanwhile_is_kept_for_a_non_proofreader(self) -> None:
        indexer = make_fake_user()
        self.source.current_editors.add(indexer)
        data = self.open_page(indexer)
        self.assertNotIn("volpiano_proofread", data)
        # A proofreader corrects the melody and marks it proofread.
        self.change(self.chant, volpiano="1---g---h", volpiano_proofread=True)
        self.chant.proofread_by.add(self.proofreader)
        data["indexing_notes"] = "new"
        response = self.client.post(self.url(), data)
        self.assertEqual(response.status_code, 302)
        self.chant.refresh_from_db()
        self.assertEqual(self.chant.volpiano, "1---g---h")
        self.assertTrue(self.chant.volpiano_proofread)
        self.assertEqual(list(self.chant.proofread_by.all()), [self.proofreader])
        self.assertEqual(self.chant.indexing_notes, "new")

    def test_a_non_proofreaders_change_clears_other_fields_proofread(self) -> None:
        # Start at "A" so that setting "Z" below is always a change.
        self.change(self.chant, position="A", other_fields_proofread=True)
        indexer = make_fake_user()
        self.source.current_editors.add(indexer)
        data = self.open_page(indexer)
        data["position"] = "Z"
        self.assertEqual(self.client.post(self.url(), data).status_code, 302)
        self.chant.refresh_from_db()
        self.assertEqual(self.chant.position, "Z")
        self.assertFalse(self.chant.other_fields_proofread)

    def test_only_fields_reported_as_changed_are_written(self) -> None:
        # A field left out of the snapshot can't be saved without counting
        # as a change (which is what clears proofreading approval).
        self.change(self.chant, other_fields_proofread=True)
        indexer = make_fake_user()
        self.source.current_editors.add(indexer)
        data = self.open_page(indexer)
        loaded = json.loads(data["loaded"])
        del loaded["position"]
        data["loaded"] = json.dumps(loaded)
        data["position"] = "Z"
        self.assertEqual(self.client.post(self.url(), data).status_code, 302)
        self.chant.refresh_from_db()
        self.assertEqual(self.chant.position, "Z")
        self.assertFalse(self.chant.other_fields_proofread)

    def test_an_edited_snapshot_value_does_not_save_a_change(self) -> None:
        self.change(self.chant, other_fields_proofread=True)
        old_position = Chant.objects.get(pk=self.chant.pk).position
        indexer = make_fake_user()
        self.source.current_editors.add(indexer)
        data = self.open_page(indexer)
        loaded = json.loads(data["loaded"])
        loaded["position"] = "Z"
        data["loaded"] = json.dumps(loaded)
        data["position"] = "Z"
        self.assertEqual(self.client.post(self.url(), data).status_code, 302)
        self.chant.refresh_from_db()
        self.assertEqual(self.chant.position, old_position)
        self.assertTrue(self.chant.other_fields_proofread)

    def test_an_empty_proofread_flag_counts_as_unticked(self) -> None:
        # Most chants have these flags empty (NULL), shown as unticked.
        self.change(self.chant, volpiano_proofread=None)
        data = self.open_page()
        self.assertNotIn("volpiano_proofread", data)
        # Another proofreader ticks it; this page only changes the notes.
        self.change(self.chant, volpiano_proofread=True)
        data["indexing_notes"] = "new"
        response = self.client.post(self.url(), data)
        self.assertEqual(response.status_code, 302)
        self.chant.refresh_from_db()
        self.assertTrue(self.chant.volpiano_proofread)
        self.assertEqual(self.chant.indexing_notes, "new")

    def test_a_page_opened_before_this_change_still_saves(self) -> None:
        data = self.open_page()
        del data["loaded"]
        data["indexing_notes"] = "new"
        response = self.client.post(self.url(), data)
        self.assertEqual(response.status_code, 302)
        self.chant.refresh_from_db()
        self.assertEqual(self.chant.indexing_notes, "new")

    def test_an_unchanged_page_counts_no_changes(self) -> None:
        # Line breaks come back as CRLF from a browser; that isn't a change.
        self.change(self.chant, indexing_notes="line one\nline two")
        data = self.open_page()
        data["indexing_notes"] = "line one\r\nline two"
        form = ChantEditForm(
            data={**data, "source": self.source.id},
            instance=Chant.objects.get(pk=self.chant.pk),
            source=self.source,
        )
        self.assertEqual(form.changed_data, [])
