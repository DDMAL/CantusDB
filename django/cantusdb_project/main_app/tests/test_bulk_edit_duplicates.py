"""
Bulk edit must not leave two chants in a source with the same folio and
sequence (#2253). Only the end state counts, so swapping two chants'
numbers in one save is still allowed.
"""

from typing import Any, Dict

from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from main_app.forms import BrowseChantsBulkEditFormset
from main_app.models import Chant
from main_app.tests.make_fakes import (
    make_fake_chant,
    make_fake_source,
    make_fake_user,
)


class BulkEditDuplicateSequenceTest(TestCase):
    def setUp(self) -> None:
        self.source = make_fake_source()
        self.first = make_fake_chant(source=self.source, folio="001r", c_sequence=1)
        self.second = make_fake_chant(source=self.source, folio="001r", c_sequence=2)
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
        self.assertIn("001r", " ".join(formset.non_form_errors()))

    def test_clash_with_a_chant_not_on_the_page_is_refused(self) -> None:
        chants = [self.first, self.second]
        data = self.form_data(chants)
        data[f"chant_set-{self.row[self.second.pk]}-c_sequence"] = "3"
        formset = self.bound(chants, data)
        self.assertFalse(formset.is_valid())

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
        message = result["non_form_errors"][0]["message"]
        self.assertIn("Folio 001r, sequence 1", message)
        self.second.refresh_from_db()
        self.first.refresh_from_db()
        self.assertEqual(self.second.c_sequence, 2)
        self.assertNotEqual(self.first.position, "B")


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
    def test_admin_refuses_a_taken_place(self) -> None:
        from main_app.forms import AdminChantForm

        source = make_fake_source()
        make_fake_chant(source=source, folio="001r", c_sequence=1)
        other = make_fake_chant(source=source, folio="001r", c_sequence=2)
        form = AdminChantForm(instance=other)
        data = {**form.initial, "c_sequence": 1, "source": source.pk}
        data = {
            k: v for k, v in data.items() if v is not None and not isinstance(v, list)
        }
        bound = AdminChantForm(data=data, instance=other)
        bound.is_valid()
        self.assertIn("c_sequence", bound.errors)
