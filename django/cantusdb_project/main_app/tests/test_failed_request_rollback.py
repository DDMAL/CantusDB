"""A request that fails with a server error saves nothing (#2020)."""

from unittest.mock import patch

from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse

from main_app.tests.make_fakes import make_fake_chant, make_fake_source, make_fake_user


class FailedRequestRollbackTest(TestCase):
    def setUp(self) -> None:
        # Return the 500 page a user would see instead of raising in the test
        self.client.raise_request_exception = False
        self.client.force_login(make_fake_user(is_superuser=True))
        self.source = make_fake_source()
        self.chant = make_fake_chant(
            source=self.source,
            folio="001r",
            manuscript_full_text_std_spelling="before",
        )

    def edit_chant(self):
        return self.client.post(
            reverse("source-edit-chants", args=[self.source.pk]),
            {
                "pk": self.chant.pk,
                "folio": "001r",
                "c_sequence": self.chant.c_sequence,
                "manuscript_full_text_std_spelling": "after",
            },
        )

    def test_error_after_saving_undoes_the_save(self) -> None:
        # The chant is saved, then something later in the same request fails
        with patch(
            "main_app.views.chant.add_unconfirmed_text_warnings",
            side_effect=RuntimeError("failure after the save"),
        ):
            response = self.edit_chant()
        self.assertEqual(response.status_code, 500)
        self.chant.refresh_from_db()
        self.assertEqual(self.chant.manuscript_full_text_std_spelling, "before")

    def test_no_success_message_for_an_edit_that_was_undone(self) -> None:
        # The view says "Chant updated successfully!" before failing
        with patch(
            "main_app.views.chant.add_unconfirmed_text_warnings",
            side_effect=RuntimeError("failure after the save"),
        ):
            self.edit_chant()
        response = self.client.get(reverse("chant-detail", args=[self.chant.pk]))
        shown = [str(message) for message in get_messages(response.wsgi_request)]
        self.assertNotIn("Chant updated successfully!", shown)

    def test_messages_from_a_successful_request_are_kept(self) -> None:
        response = self.edit_chant()
        shown = [str(message) for message in get_messages(response.wsgi_request)]
        self.assertIn("Chant updated successfully!", shown)

    def test_failed_page_view_leaves_the_surrounding_transaction_alone(self) -> None:
        # Viewing a page saves nothing, so its error must not roll back a
        # transaction it doesn't own (here, the test's own)
        with patch(
            "main_app.views.chant.ChantDetailView.get_context_data",
            side_effect=RuntimeError("failure while viewing"),
        ):
            response = self.client.get(reverse("chant-detail", args=[self.chant.pk]))
        self.assertEqual(response.status_code, 500)
        self.chant.refresh_from_db()

    def test_successful_request_still_saves(self) -> None:
        response = self.edit_chant()
        self.assertEqual(response.status_code, 302)
        self.chant.refresh_from_db()
        self.assertEqual(self.chant.manuscript_full_text_std_spelling, "after")

    def test_editors_added_to_a_source_are_not_kept_after_an_error(self) -> None:
        # The case reported in #2020: users added to a source, then a 500
        new_editor = make_fake_user()
        with patch(
            "main_app.views.source.SourceEditView.get_success_url",
            side_effect=RuntimeError("failure after the save"),
        ):
            response = self.client.post(
                reverse("source-edit", args=[self.source.pk]),
                {
                    "shelfmark": "changed",
                    "source_completeness": "1",
                    "production_method": "1",
                    "current_editors": [new_editor.pk],
                },
            )
        self.assertEqual(response.status_code, 500)
        self.source.refresh_from_db()
        self.assertNotEqual(self.source.shelfmark, "changed")
        self.assertFalse(self.source.current_editors.filter(pk=new_editor.pk).exists())
