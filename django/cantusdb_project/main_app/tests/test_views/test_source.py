"""
Test views in views/source.py
"""

import json
import random
import re
from unittest import mock
from unittest.mock import patch
from urllib.parse import urlencode

from faker import Faker
import reversion  # type: ignore[import-untyped]
from reversion.models import Version  # type: ignore[import-untyped]
from typing import Dict, Optional

from django.conf import settings
from django.contrib.messages import get_messages
from django.db import connection
from django.db.models import QuerySet
from django.forms.models import model_to_dict
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.core.exceptions import ObjectDoesNotExist
from django.contrib.auth import get_user_model

from main_app.forms import MAX_IMAGE_LINK_ROWS, SourceEditForm
from main_app.models import (
    Chant,
    Differentia,
    Segment,
    Sequence,
    Source,
    SourceIdentifier,
    SourceURL,
)
from main_app.tests.make_fakes import (
    make_fake_source,
    make_fake_segment,
    make_fake_feast,
    make_fake_chant,
    make_fake_service,
    make_random_string,
    make_fake_sequence,
    make_fake_genre,
    get_random_search_term,
    make_fake_institution,
    make_fake_provenance,
    make_fake_century,
    add_accents_to_string,
    make_fake_user,
)
from main_app.tests.mixins import HTMLContentsTestMixin, CustomAccessTestMixin
from main_app.views.source import SourceBrowseChantsView, SourceListView
from users.models import User as UserAnnotation

# Create a Faker instance with locale set to Latin
faker = Faker("la")


class CsvExportLinkTestMixin:
    """
    A mixin for pages that link to a source's CSV export.
    """

    def assertCsvExportLinkHasNoDownloadAttribute(
        self, html: str, source_id: int
    ) -> None:
        """
        Assert the page's CSV export link carries no ``download`` attribute.

        ``csv_export`` names the downloaded file via ``Content-Disposition``; a
        client-side ``download`` attribute on the link would override it.

        :param html: The rendered HTML of the page containing the link.
        :param source_id: The ID of the source the export link points to.
        """
        # Scope the assertion to the export anchor rather than the whole page.
        csv_url = reverse("csv-export", args=[source_id])
        match = re.search(rf'<a\b[^>]*href="{re.escape(csv_url)}"[^>]*>', html)
        anchor_tag = match.group(0) if match else ""
        self.assertTrue(anchor_tag, "CSV export link not found in the response")
        # `\sdownload\b` matches the attribute with or without a value, but not
        # attribute names that merely contain the word, e.g. `data-download-name`.
        self.assertNotRegex(anchor_tag, r"\sdownload\b")


class SourcePermissionsTestCase(CustomAccessTestMixin, TestCase):
    sources: Dict[str, Source]
    view_name: str

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.sources = {
            "published_source": make_fake_source(),
            "unassigned_source": make_fake_source(published=False),
            "user_assigned_source": make_fake_source(
                current_editors=[cls.users["user"]],
                published=False,
            ),
            "editor_assigned_source": make_fake_source(
                current_editors=[cls.users["editor"]], published=False
            ),
        }

    def _run_get_permissions_test(self) -> None:
        self.run_request_permissions_test(
            url=reverse(self.view_name, args=[self.sources["published_source"].id]),
            get_allowed_users=[
                "anonymous user",
                "user",
                "editor",
                "superuser",
                "global viewer",
            ],
            post_allowed_users=[],
            test_name="Published source",
        )
        self.run_request_permissions_test(
            url=reverse(self.view_name, args=[self.sources["unassigned_source"].id]),
            get_allowed_users=["superuser", "global viewer"],
            post_allowed_users=[],
            test_name="Unassigned source",
        )
        self.run_request_permissions_test(
            url=reverse(self.view_name, args=[self.sources["user_assigned_source"].id]),
            get_allowed_users=["user", "superuser", "global viewer"],
            post_allowed_users=[],
            test_name="User assigned source",
        )
        self.run_request_permissions_test(
            url=reverse(
                self.view_name, args=[self.sources["editor_assigned_source"].id]
            ),
            get_allowed_users=["editor", "superuser", "global viewer"],
            post_allowed_users=[],
            test_name="Editor assigned source",
        )


def identifier_formset_data(
    rows: list[dict[str, str]], initial: int = 0
) -> dict[str, str]:
    """POST data for the identifiers formset on source create and edit."""
    data = {
        "identifiers-TOTAL_FORMS": str(len(rows)),
        "identifiers-INITIAL_FORMS": str(initial),
        "identifiers-MIN_NUM_FORMS": "0",
        "identifiers-MAX_NUM_FORMS": "1000",
    }
    for index, row in enumerate(rows):
        for field, value in row.items():
            data[f"identifiers-{index}-{field}"] = value
    return data


REQUIRED_SOURCE_FIELDS = {
    "shelfmark": "test-shelfmark",
    "source_completeness": "1",
    "production_method": "1",
}


class SourceCreateViewTest(TestCase):
    user: UserAnnotation

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = make_fake_user()
        # A source created will automatically be assigned
        # to the CANTUS Database segment. We need to
        # ensure that such a segment exists.
        make_fake_segment(name="CANTUS Database")

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def test_permissions(self) -> None:
        with self.subTest("Anonymous user"):
            self.client.logout()
            response = self.client.get(reverse("source-create"))
            self.assertEqual(response.status_code, 302)
            self.assertRedirects(
                response,
                f"{reverse('login')}?next={reverse('source-create')}",
            )
        with self.subTest("Authenticated user"):
            self.client.force_login(self.user)
            response = self.client.get(reverse("source-create"))
            self.assertEqual(response.status_code, 200)

    def test_url_and_templates(self) -> None:
        response = self.client.get(reverse("source-create"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "source_create.html")

    def test_create_source(self) -> None:
        response = self.client.post(
            reverse("source-create"),
            {
                "shelfmark": "test-shelfmark",  # shelfmark is a required field
                "source_completeness": "1",  # required field
                "production_method": "1",  # required field
            },
        )
        self.assertEqual(response.status_code, 302)
        created_source = Source.objects.get(shelfmark="test-shelfmark")
        self.assertRedirects(
            response,
            reverse("source-detail", args=[created_source.id]),
        )

        source = Source.objects.first()
        self.assertEqual(source.shelfmark, "test-shelfmark")

    def test_create_source_with_identifiers(self) -> None:
        # #2015: former shelfmarks can be added on the create page
        data = REQUIRED_SOURCE_FIELDS | identifier_formset_data(
            [
                {"type": str(SourceIdentifier.OLIM), "identifier": "Fulda A.C.3"},
                {"type": "", "identifier": "", "note": ""},  # blank row
            ]
        )
        response = self.client.post(reverse("source-create"), data)
        self.assertEqual(response.status_code, 302)
        source = Source.objects.get(shelfmark="test-shelfmark")
        self.assertEqual(
            list(source.identifiers.values_list("type", "identifier")),
            [(SourceIdentifier.OLIM, "Fulda A.C.3")],
        )

    def test_segment_m2m_excludes_benedicamus_domino(self) -> None:
        # "Benedicamus Domino" is a chant-level project designation, not a
        # source segment, so it should not be offered here (see #2131).
        make_fake_segment(
            name="Benedicamus Domino", id=settings.BENEDICAMUS_DOMINO_SEGMENT_ID
        )
        response = self.client.get(reverse("source-create"))
        segment_ids = (
            response.context["form"]
            .fields["segment_m2m"]
            .queryset.values_list("id", flat=True)
        )
        self.assertNotIn(settings.BENEDICAMUS_DOMINO_SEGMENT_ID, segment_ids)


class SourceEditViewTest(CsvExportLinkTestMixin, CustomAccessTestMixin, TestCase):
    default_user = "editor"
    sources: Dict[str, Source]

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.sources = {
            "unassigned_source": make_fake_source(),
            "user_assigned_source": make_fake_source(
                current_editors=[cls.users["user"]]
            ),
            "editor_assigned_source": make_fake_source(
                current_editors=[cls.users["editor"]]
            ),
            "user_created_source": make_fake_source(
                current_editors=[cls.users["user"]]
            ),
        }
        cls.sources["user_created_source"].created_by = cls.users["user"]
        cls.sources["user_created_source"].save()

    def test_permissions(self) -> None:
        self.run_request_permissions_test(
            url=reverse("source-edit", args=[self.sources["unassigned_source"].id]),
            get_allowed_users=["superuser"],
            post_allowed_users=["superuser"],
            test_name="Unassigned source",
        )
        self.run_request_permissions_test(
            url=reverse("source-edit", args=[self.sources["user_assigned_source"].id]),
            get_allowed_users=["superuser"],
            post_allowed_users=["superuser"],
            test_name="User assigned source",
        )
        self.run_request_permissions_test(
            url=reverse(
                "source-edit", args=[self.sources["editor_assigned_source"].id]
            ),
            get_allowed_users=["editor", "superuser"],
            post_allowed_users=["editor", "superuser"],
            test_name="Editor assigned source",
        )
        self.run_request_permissions_test(
            url=reverse("source-edit", args=[self.sources["user_created_source"].id]),
            get_allowed_users=["user", "superuser"],
            post_allowed_users=["user", "superuser"],
            test_name="User created source",
        )

    def test_context(self) -> None:
        source = self.sources["editor_assigned_source"]
        response = self.client.get(reverse("source-edit", args=[source.id]))
        self.assertEqual(source, response.context["object"])

    def test_url_and_templates(self) -> None:
        source = self.sources["editor_assigned_source"]
        response = self.client.get(reverse("source-edit", args=[source.id]))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "source_edit.html")

        response = self.client.get(reverse("source-edit", args=[source.id + 100]))
        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, "404.html")

    def test_csv_export_link_uses_response_filename(self) -> None:
        source = self.sources["editor_assigned_source"]
        response = self.client.get(reverse("source-edit", args=[source.id]))

        self.assertCsvExportLinkHasNoDownloadAttribute(
            response.content.decode("utf-8"), source.id
        )

    def test_markdown_widget_uses_server_preview(self) -> None:
        source = self.sources["editor_assigned_source"]
        html = self.client.get(
            reverse("source-edit", args=[source.id])
        ).content.decode()
        self.assertIn(f'data-preview-url="{reverse("markdown-preview")}"', html)
        self.assertIn("js/markdown_widget.js?v=server-preview-1", html)
        self.assertIn("css/markdown_widget.css?v=server-preview-1", html)
        self.assertNotIn("npm/marked", html)

    def test_edit_source(self) -> None:
        source = self.sources["editor_assigned_source"]
        response = self.client.post(
            reverse("source-edit", args=[source.id]),
            {
                "shelfmark": "test-shelfmark",  # shelfmark is a required field,
                "source_completeness": "1",  # required field
                "production_method": "1",  # required field
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, reverse("source-detail", args=[source.id]))
        source.refresh_from_db()
        self.assertEqual(source.shelfmark, "test-shelfmark")

    def test_edit_identifiers(self) -> None:
        # #2015: identifiers can be added, changed and removed on the edit page
        source = self.sources["editor_assigned_source"]
        olim = SourceIdentifier.objects.create(
            source=source, type=SourceIdentifier.OLIM, identifier="Old 1"
        )
        other = SourceIdentifier.objects.create(
            source=source, type=SourceIdentifier.OTHER, identifier="Cat 7"
        )
        rows = [
            {
                "id": str(olim.pk),
                "type": str(SourceIdentifier.OLIM),
                "identifier": "Old 2",
                "note": "corrected",
            },
            {
                "id": str(other.pk),
                "type": str(SourceIdentifier.OTHER),
                "identifier": "Cat 7",
                "DELETE": "on",
            },
            {"type": str(SourceIdentifier.ALTN), "identifier": "The Big Book"},
        ]
        response = self.client.post(
            reverse("source-edit", args=[source.id]),
            REQUIRED_SOURCE_FIELDS | identifier_formset_data(rows, initial=2),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            list(
                source.identifiers.order_by("type").values_list(
                    "type", "identifier", "note"
                )
            ),
            [
                (SourceIdentifier.OLIM, "Old 2", "corrected"),
                (SourceIdentifier.ALTN, "The Big Book", ""),
            ],
        )

    def stale_edit(self, rows, olim) -> HttpResponse:
        """Save the edit page as a form opened while `olim` read "Old 1"."""
        data = REQUIRED_SOURCE_FIELDS | identifier_formset_data(rows, initial=1)
        # the hidden copies of what the form showed, as Django names them
        data |= {
            "initial-identifiers-0-type": str(SourceIdentifier.OLIM),
            "initial-identifiers-0-identifier": "Old 1",
            "initial-identifiers-0-note": "",
        }
        return self.client.post(reverse("source-edit", args=[olim.source.id]), data)

    def test_untouched_identifier_keeps_another_editors_change(self) -> None:
        # #2375 review: a second, older copy of the form saved after another
        # editor changed "Old 1" to "Old 2" must not put "Old 1" back
        source = self.sources["editor_assigned_source"]
        olim = SourceIdentifier.objects.create(
            source=source, type=SourceIdentifier.OLIM, identifier="Old 2"
        )
        rows = [
            {
                "id": str(olim.pk),
                "type": str(SourceIdentifier.OLIM),
                "identifier": "Old 1",
            }
        ]
        response = self.stale_edit(rows, olim)
        self.assertEqual(response.status_code, 302)
        olim.refresh_from_db()
        self.assertEqual(olim.identifier, "Old 2")
        source.refresh_from_db()
        self.assertEqual(
            source.shelfmark, "test-shelfmark", "the other edits are saved"
        )

    def test_conflicting_identifier_edit_is_flagged(self) -> None:
        source = self.sources["editor_assigned_source"]
        olim = SourceIdentifier.objects.create(
            source=source, type=SourceIdentifier.OLIM, identifier="Old 2"
        )
        rows = [
            {
                "id": str(olim.pk),
                "type": str(SourceIdentifier.OLIM),
                "identifier": "Old 3",
            }
        ]
        response = self.stale_edit(rows, olim)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Someone else changed this identifier")
        olim.refresh_from_db()
        self.assertEqual(olim.identifier, "Old 2")

    def test_identifier_removed_by_someone_else_is_explained(self) -> None:
        source = self.sources["editor_assigned_source"]
        olim = SourceIdentifier.objects.create(
            source=source, type=SourceIdentifier.OLIM, identifier="Old 1"
        )
        rows = [
            {
                "id": str(olim.pk),
                "type": str(SourceIdentifier.OLIM),
                "identifier": "Old 1",
            }
        ]
        olim.delete()
        data = REQUIRED_SOURCE_FIELDS | identifier_formset_data(rows, initial=1)
        response = self.client.post(reverse("source-edit", args=[source.id]), data)
        self.assertContains(response, "Someone else removed this identifier")
        # removing the row lets the other edits through
        data["identifiers-0-DELETE"] = "on"
        response = self.client.post(reverse("source-edit", args=[source.id]), data)
        self.assertEqual(response.status_code, 302)
        source.refresh_from_db()
        self.assertEqual(source.shelfmark, "test-shelfmark")

    def test_identifier_fields_have_accessible_names(self) -> None:
        # the table headings aren't labels, so each control carries its own name
        source = self.sources["editor_assigned_source"]
        SourceIdentifier.objects.create(
            source=source, type=SourceIdentifier.OLIM, identifier="Old 1"
        )
        html = self.client.get(
            reverse("source-edit", args=[source.id])
        ).content.decode()
        for index in ("0", "1", "__prefix__"):  # saved, blank and template rows
            for field, name in (
                ("type", "Kind"),
                ("identifier", "Identifier"),
                ("note", "Note"),
            ):
                with self.subTest(row=index, field=field):
                    self.assertRegex(
                        html,
                        rf'<(select|input|textarea)[^>]*name="identifiers-{index}-{field}"'
                        rf'[^>]*aria-label="{name}"'
                        rf'|<(select|input|textarea)[^>]*aria-label="{name}"'
                        rf'[^>]*name="identifiers-{index}-{field}"',
                    )

    def test_multiline_note_survives_a_save(self) -> None:
        # a text input would lose the line break and join the two lines
        source = self.sources["editor_assigned_source"]
        identifier = SourceIdentifier.objects.create(
            source=source,
            type=SourceIdentifier.OLIM,
            identifier="Old 1",
            note="Reference A\nReference B",
        )
        response = self.client.get(reverse("source-edit", args=[source.id]))
        self.assertContains(response, "Reference A\nReference B</textarea>")

        # the browser sends the note back as shown, with the line break
        rows = [
            {
                "id": str(identifier.pk),
                "type": str(SourceIdentifier.OLIM),
                "identifier": "Old 1",
                "note": "Reference A\r\nReference B",
            }
        ]
        self.client.post(
            reverse("source-edit", args=[source.id]),
            REQUIRED_SOURCE_FIELDS | identifier_formset_data(rows, initial=1),
        )
        identifier.refresh_from_db()
        self.assertEqual(identifier.note.splitlines(), ["Reference A", "Reference B"])

    def test_removed_new_row_is_not_checked(self) -> None:
        # a half-filled new row marked with the × is dropped, not refused
        source = self.sources["editor_assigned_source"]
        response = self.client.post(
            reverse("source-edit", args=[source.id]),
            REQUIRED_SOURCE_FIELDS
            | identifier_formset_data(
                [{"type": str(SourceIdentifier.OLIM), "identifier": "", "DELETE": "on"}]
            ),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(source.identifiers.count(), 0)

    def test_identifiers_are_left_alone_when_not_posted(self) -> None:
        source = self.sources["editor_assigned_source"]
        SourceIdentifier.objects.create(
            source=source, type=SourceIdentifier.OLIM, identifier="Old 1"
        )
        response = self.client.post(
            reverse("source-edit", args=[source.id]), REQUIRED_SOURCE_FIELDS
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(source.identifiers.count(), 1)

    def test_identifier_without_text_is_refused(self) -> None:
        source = self.sources["editor_assigned_source"]
        old_shelfmark = source.shelfmark
        response = self.client.post(
            reverse("source-edit", args=[source.id]),
            REQUIRED_SOURCE_FIELDS
            | identifier_formset_data(
                [{"type": str(SourceIdentifier.OLIM), "identifier": ""}]
            ),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This field is required.")
        source.refresh_from_db()
        self.assertEqual(source.shelfmark, old_shelfmark)
        self.assertEqual(source.identifiers.count(), 0)

    def test_edit_page_shows_existing_identifiers(self) -> None:
        source = self.sources["editor_assigned_source"]
        SourceIdentifier.objects.create(
            source=source, type=SourceIdentifier.OLIM, identifier="Old 1"
        )
        response = self.client.get(reverse("source-edit", args=[source.id]))
        self.assertContains(response, 'value="Old 1"')
        self.assertContains(response, "Add another identifier")

    def test_segment_m2m_excludes_benedicamus_domino(self) -> None:
        # "Benedicamus Domino" is a chant-level project designation, not a
        # source segment, so it should not be offered here (see #2131).
        make_fake_segment(
            name="Benedicamus Domino", id=settings.BENEDICAMUS_DOMINO_SEGMENT_ID
        )
        source = self.sources["editor_assigned_source"]
        response = self.client.get(reverse("source-edit", args=[source.id]))
        segment_ids = (
            response.context["form"]
            .fields["segment_m2m"]
            .queryset.values_list("id", flat=True)
        )
        self.assertNotIn(settings.BENEDICAMUS_DOMINO_SEGMENT_ID, segment_ids)


class SourceSubmitForProofreadingViewTest(CustomAccessTestMixin, TestCase):
    default_user = "editor"
    sources: Dict[str, Source]

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        # Only unpublished sources can be submitted, so pin `published`
        # rather than leaving it to make_fake_source's random choice.
        cls.sources = {
            "unassigned_source": make_fake_source(published=False),
            "user_assigned_source": make_fake_source(
                current_editors=[cls.users["user"]], published=False
            ),
            "editor_assigned_source": make_fake_source(
                current_editors=[cls.users["editor"]], published=False
            ),
            "user_created_source": make_fake_source(
                current_editors=[cls.users["user"], cls.users["editor"]],
                published=False,
            ),
        }
        cls.sources["user_created_source"].created_by = cls.users["user"]
        cls.sources["user_created_source"].save()

    def test_permissions(self) -> None:
        self.run_request_permissions_test(
            url=reverse(
                "source-submit-for-proofreading",
                args=[self.sources["unassigned_source"].id],
            ),
            get_allowed_users=["superuser"],
            post_allowed_users=["superuser"],
            test_name="Unassigned source",
        )
        self.run_request_permissions_test(
            url=reverse(
                "source-submit-for-proofreading",
                args=[self.sources["user_assigned_source"].id],
            ),
            get_allowed_users=["user", "superuser"],
            post_allowed_users=["user", "superuser"],
            test_name="User assigned source",
        )
        self.run_request_permissions_test(
            url=reverse(
                "source-submit-for-proofreading",
                args=[self.sources["editor_assigned_source"].id],
            ),
            get_allowed_users=["editor", "superuser"],
            post_allowed_users=["editor", "superuser"],
            test_name="Editor assigned source",
        )
        self.run_request_permissions_test(
            url=reverse(
                "source-submit-for-proofreading",
                args=[self.sources["user_created_source"].id],
            ),
            get_allowed_users=["user", "editor", "superuser"],
            post_allowed_users=["user", "editor", "superuser"],
            test_name="User created source",
        )

    def test_submit_locks_editing_for_creator(self) -> None:
        source = self.sources["user_created_source"]
        self.client.force_login(user=self.users["user"])
        response = self.client.post(
            reverse("source-submit-for-proofreading", args=[source.id])
        )
        self.assertRedirects(response, reverse("source-detail", args=[source.id]))
        source.refresh_from_db()
        self.assertEqual(source.source_status, Source.PROOFREAD_PENDING_STATUS)

        # the creator can no longer edit the source, but can still view it
        edit_response = self.client.get(reverse("source-edit", args=[source.id]))
        self.assertEqual(edit_response.status_code, 403)
        detail_response = self.client.get(reverse("source-detail", args=[source.id]))
        self.assertEqual(detail_response.status_code, 200)

        # an editor assigned to the source can still edit it to proofread
        self.client.force_login(user=self.users["editor"])
        editor_edit_response = self.client.get(reverse("source-edit", args=[source.id]))
        self.assertEqual(editor_edit_response.status_code, 200)

    def test_submit_records_submitting_user(self) -> None:
        source = self.sources["user_created_source"]
        self.client.force_login(user=self.users["user"])
        self.client.post(reverse("source-submit-for-proofreading", args=[source.id]))
        source.refresh_from_db()
        self.assertEqual(source.last_updated_by, self.users["user"])

    def test_submit_bumps_date_updated(self) -> None:
        # "My sources" orders by `-date_updated`, so a submitted source has to
        # float to the top of the queue it is meant to create.
        source = self.sources["user_created_source"]
        before = source.date_updated
        self.client.force_login(user=self.users["user"])
        self.client.post(reverse("source-submit-for-proofreading", args=[source.id]))
        source.refresh_from_db()
        self.assertGreater(source.date_updated, before)

    def test_editor_can_submit(self) -> None:
        source = self.sources["editor_assigned_source"]
        self.client.force_login(user=self.users["editor"])
        response = self.client.post(
            reverse("source-submit-for-proofreading", args=[source.id])
        )
        self.assertRedirects(response, reverse("source-detail", args=[source.id]))
        source.refresh_from_db()
        self.assertEqual(source.source_status, Source.PROOFREAD_PENDING_STATUS)

    def test_assigned_non_creator_can_submit(self) -> None:
        # An indexer is routinely assigned to a source someone else created;
        # #1962 asks for whoever is working on it to be able to hand it over.
        source = self.sources["user_assigned_source"]
        self.assertNotEqual(source.created_by, self.users["user"])
        self.client.force_login(user=self.users["user"])
        response = self.client.post(
            reverse("source-submit-for-proofreading", args=[source.id])
        )
        self.assertRedirects(response, reverse("source-detail", args=[source.id]))
        source.refresh_from_db()
        self.assertEqual(source.source_status, Source.PROOFREAD_PENDING_STATUS)

    def test_submitter_keeps_view_access_to_unpublished_source(self) -> None:
        source = self.sources["user_created_source"]
        self.assertFalse(source.published)
        self.client.force_login(user=self.users["user"])
        self.client.post(reverse("source-submit-for-proofreading", args=[source.id]))
        self.assertEqual(
            self.client.get(reverse("source-detail", args=[source.id])).status_code, 200
        )
        # ...and the source really is hidden from everyone else.
        self.client.logout()
        self.assertNotEqual(
            self.client.get(reverse("source-detail", args=[source.id])).status_code, 200
        )

    def test_detail_page_hides_edit_link_once_locked(self) -> None:
        source = self.sources["user_created_source"]
        self.client.force_login(user=self.users["user"])
        detail_url = reverse("source-detail", args=[source.id])
        self.assertTrue(self.client.get(detail_url).context["user_can_edit_source"])
        self.client.post(reverse("source-submit-for-proofreading", args=[source.id]))
        self.assertFalse(self.client.get(detail_url).context["user_can_edit_source"])

    def test_locked_source_cannot_be_resubmitted_by_non_editor(self) -> None:
        # The submitter loses edit access on submit, so they must not be able
        # to keep reposting and rewriting the source's audit fields.
        source = self.sources["user_created_source"]
        self.client.force_login(user=self.users["user"])
        url = reverse("source-submit-for-proofreading", args=[source.id])
        self.client.post(url)
        source.refresh_from_db()
        submitted_by, submitted_at = source.last_updated_by, source.date_updated

        response = self.client.post(url)
        self.assertEqual(response.status_code, 403)
        source.refresh_from_db()
        self.assertEqual(source.last_updated_by, submitted_by)
        self.assertEqual(source.date_updated, submitted_at)

    def test_editor_cannot_resubmit_locked_source(self) -> None:
        # Resubmitting would only rewrite the audit fields, so it is refused
        # for editors too, and neither page offers the button.
        source = self.sources["user_created_source"]
        self.client.force_login(user=self.users["user"])
        url = reverse("source-submit-for-proofreading", args=[source.id])
        self.client.post(url)
        source.refresh_from_db()
        submitted_by, submitted_at = source.last_updated_by, source.date_updated

        self.client.force_login(user=self.users["editor"])
        self.assertEqual(self.client.post(url).status_code, 403)
        source.refresh_from_db()
        self.assertEqual(source.last_updated_by, submitted_by)
        self.assertEqual(source.date_updated, submitted_at)
        for page in ("source-detail", "source-edit"):
            response = self.client.get(reverse(page, args=[source.id]))
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.context["user_can_submit_for_proofreading"])
            self.assertNotContains(response, "btn-submit-for-proofreading")

    def test_published_source_cannot_be_submitted(self) -> None:
        # Submitting would overwrite a status such as "Published / Complete"
        # on a source that stays published.
        source = make_fake_source(
            published=True,
            current_editors=[self.users["user"], self.users["editor"]],
        )
        source.created_by = self.users["user"]
        source.source_status = "Published / Complete"
        source.save()
        url = reverse("source-submit-for-proofreading", args=[source.id])
        for user in ("user", "editor", "superuser"):
            with self.subTest(user=user):
                self.client.force_login(user=self.users[user])
                self.assertEqual(self.client.post(url).status_code, 403)
                for page in ("source-detail", "source-edit"):
                    response = self.client.get(reverse(page, args=[source.id]))
                    self.assertNotContains(response, "btn-submit-for-proofreading")
        source.refresh_from_db()
        self.assertEqual(source.source_status, "Published / Complete")

    def test_edit_form_does_not_submit_a_published_source(self) -> None:
        # A forged or stale edit-form submission still saves the edits but
        # leaves a published source's status alone.
        source = make_fake_source(published=True, current_editors=[self.users["user"]])
        source.created_by = self.users["user"]
        source.source_status = "Published / Complete"
        source.save()
        self.client.force_login(user=self.users["user"])
        response = self.client.post(
            reverse("source-edit", args=[source.id]),
            {
                "shelfmark": "edited-not-submitted",
                "source_completeness": "1",
                "production_method": "1",
                "submit_for_proofreading": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        source.refresh_from_db()
        self.assertEqual(source.shelfmark, "edited-not-submitted")
        self.assertEqual(source.source_status, "Published / Complete")

    def test_submit_locks_chant_editing(self) -> None:
        # #1962 asks for the submitter's edit access to be removed. Chant
        # entry is the bulk of what an indexer does, so a lock that covered
        # only the source record would leave them able to add, retext and
        # delete every chant after being told editing was locked.
        source = self.sources["user_created_source"]
        chant = make_fake_chant(source=source)
        self.client.force_login(user=self.users["user"])
        self.client.post(reverse("source-submit-for-proofreading", args=[source.id]))

        locked_urls = {
            "chant-create": reverse("chant-create", args=[source.id]),
            "source-edit-chants": reverse("source-edit-chants", args=[source.pk]),
            "chant-delete": reverse("chant-delete", args=[chant.id]),
            "source-edit-syllabification": reverse(
                "source-edit-syllabification", args=[chant.id]
            ),
        }
        for name, url in locked_urls.items():
            with self.subTest(f"creator locked out of {name}"):
                self.assertEqual(self.client.get(url).status_code, 403)
        with self.subTest("creator locked out of the bulk chant edit"):
            # A GET here is the readable Browse Chants page; only the POST
            # that saves the bulk-edit formset is an edit.
            self.assertEqual(
                self.client.post(
                    reverse("browse-chants", args=[source.id])
                ).status_code,
                403,
            )

        # an editor picking the source up for proofreading keeps chant access
        self.client.force_login(user=self.users["editor"])
        for name, url in locked_urls.items():
            with self.subTest(f"editor still reaches {name}"):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_submit_hides_chant_edit_links_on_detail_page(self) -> None:
        source = self.sources["user_created_source"]
        make_fake_chant(source=source)
        self.client.force_login(user=self.users["user"])
        detail_url = reverse("source-detail", args=[source.id])
        self.assertTrue(self.client.get(detail_url).context["user_can_edit_chants"])
        self.client.post(reverse("source-submit-for-proofreading", args=[source.id]))
        response = self.client.get(detail_url)
        self.assertFalse(response.context["user_can_edit_chants"])
        self.assertNotContains(response, reverse("chant-create", args=[source.id]))

    def test_submit_locks_sequence_editing(self) -> None:
        # Bower-segment sources hold sequences rather than chants, and the
        # same lock has to reach them.
        sequence = make_fake_sequence()
        source = sequence.source
        source.current_editors.set([self.users["user"], self.users["editor"]])
        source.created_by = self.users["user"]
        source.published = False
        source.save()
        edit_url = reverse("sequence-edit", args=[sequence.id])

        self.client.force_login(user=self.users["user"])
        self.assertEqual(self.client.get(edit_url).status_code, 200)
        self.client.post(reverse("source-submit-for-proofreading", args=[source.id]))
        self.assertEqual(self.client.get(edit_url).status_code, 403)

        self.client.force_login(user=self.users["editor"])
        self.assertEqual(self.client.get(edit_url).status_code, 200)

    def test_assigned_non_creator_can_reach_the_submit_button(self) -> None:
        # The edit page's button is behind assigned-and-(editor-or-creator),
        # so an assigned indexer who did not create the source cannot open the
        # page holding it. The rule is "any assigned user may submit", so the
        # button has to live somewhere they can actually get to.
        source = self.sources["user_assigned_source"]
        self.assertNotEqual(source.created_by, self.users["user"])
        self.client.force_login(user=self.users["user"])

        self.assertEqual(
            self.client.get(reverse("source-edit", args=[source.id])).status_code, 403
        )
        detail = self.client.get(reverse("source-detail", args=[source.id]))
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.context["user_can_submit_for_proofreading"])
        self.assertContains(
            detail, reverse("source-submit-for-proofreading", args=[source.id])
        )
        # `{# #}` only comments out a single line; a multi-line one renders as
        # page text, which this template has leaked before (see #2238).
        self.assertNotContains(detail, "{#")

    def test_detail_page_hides_submit_button_once_locked(self) -> None:
        source = self.sources["user_created_source"]
        self.client.force_login(user=self.users["user"])
        detail_url = reverse("source-detail", args=[source.id])
        submit_url = reverse("source-submit-for-proofreading", args=[source.id])
        self.assertTrue(
            self.client.get(detail_url).context["user_can_submit_for_proofreading"]
        )
        self.client.post(submit_url)
        response = self.client.get(detail_url)
        self.assertFalse(response.context["user_can_submit_for_proofreading"])
        self.assertNotContains(response, submit_url)

    def test_detail_page_hides_submit_button_from_unassigned_user(self) -> None:
        # A global viewer can open an unpublished source without being
        # assigned to it, but must not be offered the submit button.
        source = self.sources["unassigned_source"]
        self.client.force_login(user=self.users["global viewer"])
        detail = self.client.get(reverse("source-detail", args=[source.id]))
        self.assertEqual(detail.status_code, 200)
        self.assertFalse(detail.context["user_can_submit_for_proofreading"])

    def test_edit_form_cannot_revert_a_lock_set_while_it_was_open(self) -> None:
        """
        `source_status` is not on the edit form, but ModelForm.save() writes
        every field, so an edit posted from a form that opened before the
        source was submitted would otherwise revert the lock.

        The lock has to land between the view's authorization check and the
        save to reproduce this, so the form's own `is_valid()` stands in for
        the concurrent request — by the time it runs, `test_func` has already
        passed.
        """
        source = self.sources["user_created_source"]
        editor = self.users["editor"]
        real_is_valid = SourceEditForm.is_valid

        def submit_then_validate(form):
            Source.objects.get(pk=form.instance.pk).submit_for_proofreading(editor)
            return real_is_valid(form)

        self.client.force_login(user=self.users["user"])
        with mock.patch.object(SourceEditForm, "is_valid", submit_then_validate):
            response = self.client.post(
                reverse("source-edit", args=[source.id]),
                {
                    "shelfmark": "edited-from-a-stale-form",
                    "source_completeness": "1",
                    "production_method": "1",
                },
            )

        self.assertEqual(response.status_code, 403)
        source.refresh_from_db()
        self.assertEqual(source.source_status, Source.PROOFREAD_PENDING_STATUS)
        self.assertNotEqual(source.shelfmark, "edited-from-a-stale-form")
        self.assertEqual(source.last_updated_by, editor)

    def test_editor_edit_survives_a_lock_set_while_the_form_was_open(self) -> None:
        # An editor is the one who proofreads a submitted source, so their edit
        # goes through — but it must not carry the pre-lock status back in.
        source = self.sources["user_created_source"]
        real_is_valid = SourceEditForm.is_valid

        def submit_then_validate(form):
            Source.objects.get(pk=form.instance.pk).submit_for_proofreading(
                self.users["user"]
            )
            return real_is_valid(form)

        self.client.force_login(user=self.users["editor"])
        with mock.patch.object(SourceEditForm, "is_valid", submit_then_validate):
            response = self.client.post(
                reverse("source-edit", args=[source.id]),
                {
                    "shelfmark": "proofreader-correction",
                    "source_completeness": "1",
                    "production_method": "1",
                },
            )

        self.assertEqual(response.status_code, 302)
        source.refresh_from_db()
        self.assertEqual(source.shelfmark, "proofreader-correction")
        self.assertEqual(source.source_status, Source.PROOFREAD_PENDING_STATUS)

    def test_editor_edit_records_the_lock_in_history(self) -> None:
        # django-reversion snapshots the whole in-memory instance, so a form
        # that opened before the lock must not record the pre-lock status:
        # restoring that version would unlock the source.
        source = self.sources["user_created_source"]
        real_is_valid = SourceEditForm.is_valid

        def submit_then_validate(form):
            Source.objects.get(pk=form.instance.pk).submit_for_proofreading(
                self.users["user"]
            )
            return real_is_valid(form)

        self.client.force_login(user=self.users["editor"])
        with mock.patch.object(SourceEditForm, "is_valid", submit_then_validate):
            self.client.post(
                reverse("source-edit", args=[source.id]),
                {
                    "shelfmark": "proofreader-correction",
                    "source_completeness": "1",
                    "production_method": "1",
                },
            )

        latest = Version.objects.get_for_object(source).first()
        self.assertEqual(latest.field_dict["shelfmark"], "proofreader-correction")
        self.assertEqual(
            latest.field_dict["source_status"], Source.PROOFREAD_PENDING_STATUS
        )

    def test_chant_save_records_the_lock_in_source_history(self) -> None:
        # Saving a chant re-saves its cached source to update the chant
        # count, and django-reversion snapshots that copy too.
        source = self.sources["user_created_source"]
        chant = make_fake_chant(source=source)
        chant = Chant.objects.select_related("source").get(pk=chant.pk)
        Source.objects.get(pk=source.pk).submit_for_proofreading(self.users["user"])

        with reversion.create_revision():
            chant.save()

        latest = Version.objects.get_for_object(source).first()
        self.assertEqual(
            latest.field_dict["source_status"], Source.PROOFREAD_PENDING_STATUS
        )

    def test_sequence_save_records_the_lock_in_source_history(self) -> None:
        # Saving a sequence re-saves its cached source too, and only the
        # chant-count update runs on that path.
        sequence = make_fake_sequence()
        sequence = Sequence.objects.select_related("source").get(pk=sequence.pk)
        Source.objects.get(pk=sequence.source.pk).submit_for_proofreading(
            self.users["user"]
        )

        with reversion.create_revision():
            sequence.save()

        latest = Version.objects.get_for_object(sequence.source).first()
        self.assertEqual(
            latest.field_dict["source_status"], Source.PROOFREAD_PENDING_STATUS
        )

    def test_bulk_edit_passes_source_and_user_to_the_task(self) -> None:
        # The task re-checks the lock when it runs, which it can only do if
        # the view tells it whose edit it is and on which source.
        source = self.sources["user_created_source"]
        make_fake_chant(source=source)
        self.client.force_login(user=self.users["user"])
        with mock.patch(
            "main_app.views.source.save_browse_chants_formset.delay"
        ) as delay:
            delay.return_value.id = "task-id"
            self.client.post(reverse("browse-chants", args=[source.id]), {})
        delay.assert_called_once()
        self.assertEqual(delay.call_args.kwargs["source_id"], source.id)
        self.assertEqual(delay.call_args.kwargs["user_id"], self.users["user"].id)

    def test_sequence_cannot_be_moved_into_a_locked_source(self) -> None:
        # The edit view checks the sequence's current source; the form can
        # also move it into another one, which must respect the lock too.
        sequence = make_fake_sequence()
        unlocked = sequence.source
        unlocked.current_editors.set([self.users["user"]])
        locked = self.sources["user_created_source"]
        locked.submit_for_proofreading(self.users["user"])
        data = {
            key: value
            for key, value in model_to_dict(sequence).items()
            if value is not None
        }
        data["source"] = locked.id

        self.client.force_login(user=self.users["user"])
        response = self.client.post(reverse("sequence-edit", args=[sequence.id]), data)

        self.assertEqual(response.status_code, 200)
        self.assertFormError(
            response.context["form"],
            "source",
            "You do not have permission to add sequences to this source.",
        )
        sequence.refresh_from_db()
        self.assertEqual(sequence.source, unlocked)

    def test_sequence_can_still_be_moved_between_unlocked_sources(self) -> None:
        sequence = make_fake_sequence()
        sequence.source.current_editors.set([self.users["user"]])
        target = make_fake_source(current_editors=[self.users["user"]])
        data = {
            key: value
            for key, value in model_to_dict(sequence).items()
            if value is not None
        }
        data["source"] = target.id

        self.client.force_login(user=self.users["user"])
        response = self.client.post(reverse("sequence-edit", args=[sequence.id]), data)

        self.assertEqual(response.status_code, 302)
        sequence.refresh_from_db()
        self.assertEqual(sequence.source, target)

    def test_edit_save_cannot_revert_a_lock_set_after_the_status_re_read(self) -> None:
        """
        Re-reading `source_status` closes the window before the read, but a
        submission can still commit between the read and the write. The write
        must not carry the pre-lock status back into the row.

        Reproducing the real interleaving needs a second connection, so the
        form's own `save()` stands in for the concurrent request: by the time
        it runs, `test_func` and the re-read have both gone by.
        """
        source = self.sources["user_created_source"]
        editor = self.users["editor"]
        real_save = SourceEditForm.save

        def submit_then_save(form, *args, **kwargs):
            Source.objects.get(pk=form.instance.pk).submit_for_proofreading(editor)
            return real_save(form, *args, **kwargs)

        self.client.force_login(user=self.users["user"])
        with mock.patch.object(SourceEditForm, "save", submit_then_save):
            response = self.client.post(
                reverse("source-edit", args=[source.id]),
                {
                    "shelfmark": "edited-alongside-a-submission",
                    "source_completeness": "1",
                    "production_method": "1",
                },
            )

        self.assertEqual(response.status_code, 302)
        source.refresh_from_db()
        # Serialized for real, the edit would commit first and the submission
        # land on top of it, which is the state asserted here: the edit keeps
        # its shelfmark and the lock stands.
        self.assertEqual(source.source_status, Source.PROOFREAD_PENDING_STATUS)
        self.assertEqual(source.shelfmark, "edited-alongside-a-submission")

    def test_edit_save_leaves_columns_the_form_does_not_edit_alone(self) -> None:
        # The edit form shows none of a source's status or count columns, so
        # its save must not write them (issue #1962).
        source = self.sources["user_created_source"]
        Source.objects.filter(pk=source.pk).update(number_of_chants=7)
        self.client.force_login(user=self.users["editor"])
        with CaptureQueriesContext(connection) as queries:
            self.client.post(
                reverse("source-edit", args=[source.id]),
                {
                    "shelfmark": "narrow-update",
                    "source_completeness": "1",
                    "production_method": "1",
                },
            )
        source_updates = [
            query["sql"]
            for query in queries.captured_queries
            if query["sql"].startswith('UPDATE "main_app_source"')
        ]
        self.assertTrue(source_updates, "no UPDATE on the source was issued")
        for sql in source_updates:
            self.assertNotIn("source_status", sql)
            self.assertNotIn("number_of_chants", sql)

    def test_submitting_through_edit_form_saves_pending_edits(self) -> None:
        # The button lives inside the edit form; submitting also locks the
        # source, so corrections dropped here could never be redone.
        source = self.sources["user_created_source"]
        self.client.force_login(user=self.users["user"])
        response = self.client.post(
            reverse("source-edit", args=[source.id]),
            {
                "shelfmark": "edited-then-submitted",
                "source_completeness": "1",
                "production_method": "1",
                "submit_for_proofreading": "1",
            },
        )
        self.assertRedirects(response, reverse("source-detail", args=[source.id]))
        source.refresh_from_db()
        self.assertEqual(source.shelfmark, "edited-then-submitted")
        self.assertEqual(source.source_status, Source.PROOFREAD_PENDING_STATUS)
        # The form save and the submission both snapshot the source in the
        # same revision; the version kept must record the lock.
        latest = Version.objects.get_for_object(source).first()
        self.assertEqual(latest.field_dict["shelfmark"], "edited-then-submitted")
        self.assertEqual(
            latest.field_dict["source_status"], Source.PROOFREAD_PENDING_STATUS
        )


class SourceDetailViewTest(CsvExportLinkTestMixin, SourcePermissionsTestCase):
    view_name = "source-detail"

    def test_permissions(self) -> None:
        self._run_get_permissions_test()

    def test_url_and_templates(self) -> None:
        source = make_fake_source()
        response = self.client.get(reverse("source-detail", args=[source.id]))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "base.html")
        self.assertTemplateUsed(response, "source_detail.html")

    def test_identifier_note_keeps_its_line_breaks(self) -> None:
        source = make_fake_source(published=True)
        SourceIdentifier.objects.create(
            source=source,
            type=SourceIdentifier.OTHER,
            identifier="Cat 7",
            note="Reference A\nReference B",
        )
        response = self.client.get(reverse("source-detail", args=[source.id]))
        self.assertContains(response, "Reference A<br>Reference B")

    def test_identifiers_are_shown(self) -> None:
        # #2015: former shelfmarks were only visible in the admin
        source = make_fake_source(published=True)
        SourceIdentifier.objects.create(
            source=source,
            type=SourceIdentifier.OLIM,
            identifier="Fulda A.C.3",
            note="See https://example.org/catalogue",
        )
        response = self.client.get(reverse("source-detail", args=[source.id]))
        self.assertContains(response, "<dt>olim (Former shelfmark)</dt>", html=True)
        self.assertContains(response, "Fulda A.C.3")
        self.assertContains(
            response,
            '<a href="https://example.org/catalogue" rel="nofollow">https://example.org/catalogue</a>',
            html=True,
        )

    def test_contributor_is_shown_only_on_unpublished_sources(self) -> None:
        # #1687: useful to see who is working on a source until it's published
        creator = make_fake_user()
        self.client.force_login(self.users["superuser"])
        for published, shown in ((True, False), (False, True)):
            with self.subTest(published=published):
                source = make_fake_source(published=published)
                Source.objects.filter(pk=source.pk).update(created_by=creator)
                response = self.client.get(reverse("source-detail", args=[source.id]))
                if shown:
                    self.assertContains(response, f"Contributor: <a")
                    self.assertContains(response, creator.full_name)
                else:
                    self.assertNotContains(response, "Contributor:")

    def test_sequence_database_source_with_only_chants_is_a_chant_source(self) -> None:
        # #2252: a chant source also put in the Sequence Database segment kept
        # its chants but lost every link and page that shows them.
        segments = [
            Segment.objects.get_or_create(id=segment_id, defaults={"name": name})[0]
            for segment_id, name in (
                (settings.CANTUS_SEGMENT_ID, "CANTUS Database"),
                (settings.BOWER_SEGMENT_ID, "Bower Sequence Database"),
            )
        ]
        source = make_fake_source(published=True, segment=segments)
        chant = make_fake_chant(source=source)

        response = self.client.get(reverse("source-detail", args=[source.id]))
        self.assertFalse(response.context["bower_segment"])
        self.assertTrue(response.context["has_chants"])
        self.assertContains(response, reverse("browse-chants", args=[source.id]))

        response = self.client.get(reverse("source-inventory", args=[source.id]))
        self.assertEqual(response.status_code, 200)
        self.assertIn(chant, response.context["chants"])

        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]), {"op": "contains"}
        )
        self.assertIn(chant, response.context["chants"])

        response = self.client.get(reverse("csv-export", args=[source.id]))
        self.assertIn(chant.cantus_id, response.content.decode())

    def test_sequence_database_source_with_sequences_stays_a_sequence_source(
        self,
    ) -> None:
        bower = Segment.objects.get_or_create(
            id=settings.BOWER_SEGMENT_ID, defaults={"name": "Bower Sequence Database"}
        )[0]
        source = make_fake_source(published=True, segment=[bower])
        sequence = make_fake_sequence(source=source)
        make_fake_chant(source=source)
        response = self.client.get(reverse("source-detail", args=[source.id]))
        self.assertTrue(response.context["bower_segment"])
        self.assertIn(sequence, response.context["sequences"])

    def test_add_image_links_entry_is_superuser_only(self) -> None:
        """The edit-options card's "Add image links" entry is superuser-only.

        ``SourceAddImageLinksView`` is gated on ``is_superuser``, but the card
        it lives in is gated on the broader ``user_can_edit_chants``. An editor
        who can edit chants must not see a link that would 403 them.
        """
        source = self.sources["editor_assigned_source"]
        detail_url = reverse("source-detail", args=[source.id])
        image_links_url = reverse("source-add-image-links", args=[source.id])
        with self.subTest("Superuser sees the link"):
            self.client.force_login(self.users["superuser"])
            self.assertContains(self.client.get(detail_url), image_links_url)
        with self.subTest("Editor with edit access does not see the link"):
            self.client.force_login(self.users["editor"])
            response = self.client.get(detail_url)
            # The edit-options card renders for the editor...
            self.assertContains(response, reverse("chant-create", args=[source.id]))
            # ...but the superuser-only image-links entry is absent.
            self.assertNotContains(response, image_links_url)

    def test_csv_export_link_uses_response_filename(self) -> None:
        source = make_fake_source()
        response = self.client.get(reverse("source-detail", args=[source.id]))

        self.assertCsvExportLinkHasNoDownloadAttribute(
            response.content.decode("utf-8"), source.id
        )

    def test_context_chant_folios(self) -> None:
        # create a source and several chants in it
        source = make_fake_source()
        make_fake_chant(source=source, folio="001r")
        make_fake_chant(source=source, folio="001r")
        make_fake_chant(source=source, folio="001v")
        make_fake_chant(source=source, folio="001v")
        make_fake_chant(source=source, folio="002r")
        make_fake_chant(source=source, folio="002v")
        # request the page
        response = self.client.get(reverse("source-detail", args=[source.id]))
        # the element in "folios" should be unique and ordered in this way
        folios = response.context["folios"]
        self.assertEqual(list(folios), ["001r", "001v", "002r", "002v"])

    def test_context_sequence_folios(self) -> None:
        # create a sequence source and several sequences in it
        bower_segment = make_fake_segment(
            id=settings.BOWER_SEGMENT_ID, name="Bower Sequence Database"
        )
        source = make_fake_source(
            shelfmark="a sequence source", published=True, segment=[bower_segment]
        )
        make_fake_sequence(source=source, folio="001r")
        make_fake_sequence(source=source, folio="001r")
        make_fake_sequence(source=source, folio="001v")
        make_fake_sequence(source=source, folio="001v")
        make_fake_sequence(source=source, folio="002r")
        make_fake_sequence(source=source, folio="002v")
        # request the page
        response = self.client.get(reverse("source-detail", args=[source.id]))
        # the element in "folios" should be unique and ordered in this way
        folios = response.context["folios"]
        self.assertEqual(list(folios), ["001r", "001v", "002r", "002v"])
        # the folios should be ordered by the "folio" field
        self.assertEqual(folios.query.order_by, ("folio",))

    def test_context_sequences(self) -> None:
        # create a sequence source and several sequences in it
        source = make_fake_source(
            segment=[
                make_fake_segment(
                    id=settings.BOWER_SEGMENT_ID, name="Bower Sequence Database"
                )
            ],
            shelfmark="a sequence source",
            published=True,
        )
        sequence = make_fake_sequence(source=source)
        # request the page
        response = self.client.get(reverse("source-detail", args=[source.id]))
        # the sequence should be in the list of sequences
        self.assertIn(sequence, response.context["sequences"])
        # the list of sequences should be ordered by the "sequence" field
        self.assertEqual(response.context["sequences"].query.order_by, ("s_sequence",))

    def test_sequences_show_order_and_folio_in_their_own_columns(self) -> None:
        # #2327: the order within the source, then the folio, apart from the siglum
        source = make_fake_source(
            segment=[make_fake_segment(id=settings.BOWER_SEGMENT_ID)],
            published=True,
        )
        sequence = make_fake_sequence(source=source)
        Sequence.objects.filter(pk=sequence.pk).update(s_sequence="03", folio="125r")
        response = self.client.get(reverse("source-detail", args=[source.id]))
        page = response.content.decode()
        self.assertLess(page.index(">Order</th>"), page.index(">Folio</th>"))
        self.assertContains(
            response, '<td class="text-wrap text-center">03</td>', html=True
        )
        self.assertContains(
            response, '<td class="text-wrap text-center"><b>125r</b></td>', html=True
        )

    def test_chant_list_link(self) -> None:
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        cantus_source = make_fake_source(segment=[cantus_segment])
        # Add a chant so the source has content and link should appear
        make_fake_chant(source=cantus_source)
        chant_list_link = reverse("browse-chants", args=[cantus_source.id])

        cantus_source_response = self.client.get(
            reverse("source-detail", args=[cantus_source.id])
        )
        cantus_source_html = str(cantus_source_response.content)
        self.assertIn(chant_list_link, cantus_source_html)

        # Sources without chants should not show the link
        source_no_chants = make_fake_source(segment=[cantus_segment])
        no_chants_response = self.client.get(
            reverse("source-detail", args=[source_no_chants.id])
        )
        no_chants_html = str(no_chants_response.content)
        no_chants_link = reverse("browse-chants", args=[source_no_chants.id])
        self.assertNotIn(no_chants_link, no_chants_html)

    def test_json_response(self) -> None:
        source = make_fake_source()
        response = self.client.get(
            reverse(
                "source-detail",
                args=[source.id],
            ),
            headers={"Accept": "application/json"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertEqual(response.json()["source"]["id"], source.id)

    def test_description_and_bibliography_render_markdown(self) -> None:
        """The source page renders the markdown the widget's Preview shows.

        The description and selected bibliography are edited through
        ``MarkdownWidget``, so markdown typed with its toolbar has to render
        here too. Before this, the page printed ``**bold**`` literally while
        Preview showed it in bold.
        """
        source = make_fake_source(
            description="**bold** description\nsecond line",
            selected_bibliography="A *cited* work",
        )
        html = self.client.get(
            reverse("source-detail", args=[source.id])
        ).content.decode("utf-8")
        self.assertIn("<strong>bold</strong> description", html)
        self.assertIn("<em>cited</em>", html)
        # A single newline stays a line break, as it did under `linebreaks`.
        self.assertIn("<strong>bold</strong> description<br>\nsecond line", html)
        self.assertNotIn("**bold**", html)

    def test_description_keeps_html_written_before_the_markdown_widget(self) -> None:
        """Sanitizing imported HTML keeps ordinary formatting and citation text."""
        source = make_fake_source(
            description="<p>A <i>legacy</i> paragraph</p>",
            selected_bibliography="<ul>\r\n<li>Author. 2018. <i>Title.</i></li>\r\n</ul>",
        )
        html = self.client.get(
            reverse("source-detail", args=[source.id])
        ).content.decode("utf-8")
        self.assertIn("A <i>legacy</i> paragraph", html)
        self.assertIn("<li>Author. 2018. <i>Title.</i></li>", html)
        self.assertNotIn("raw HTML omitted", html)

    def test_description_preserves_authored_folio_numbers(self) -> None:
        source = make_fake_source(
            description="1. First leaf\n4. Fourth leaf\n9. Ninth leaf"
        )
        html = self.client.get(
            reverse("source-detail", args=[source.id])
        ).content.decode()
        for number, text in [(1, "First"), (4, "Fourth"), (9, "Ninth")]:
            self.assertIn(f'<li value="{number}">{text} leaf</li>', html)
        self.assertNotIn("data-sourcepos", html)

    def test_description_neutralizes_script_tags(self) -> None:
        """Saved script markup cannot create an executable script element."""
        source = make_fake_source(description="<script>alert(1)</script>")
        html = self.client.get(
            reverse("source-detail", args=[source.id])
        ).content.decode("utf-8")
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("<script>alert(1)</script>", html)

    def test_provenance_notes_displayed(self) -> None:
        notes = "test_provenance_notes_value"
        source = make_fake_source(provenance_notes=notes)
        response = self.client.get(reverse("source-detail", args=[source.id]))
        html = response.content.decode("utf-8")
        self.assertIn("Provenance notes:", html)
        self.assertIn(notes, html)

    def test_provenance_notes_not_displayed_when_empty(self) -> None:
        source = make_fake_source(provenance_notes="")
        response = self.client.get(reverse("source-detail", args=[source.id]))
        html = response.content.decode("utf-8")
        self.assertNotIn("Provenance notes:", html)

    def test_notation_not_displayed(self) -> None:
        # The notation field is hidden from the sidebar for now (#2307).
        source = make_fake_source()
        response = self.client.get(reverse("source-detail", args=[source.id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertNotIn("Notation:", html)

    def test_notation_not_displayed_bower(self) -> None:
        bower_segment = make_fake_segment(
            id=settings.BOWER_SEGMENT_ID, name="Bower Sequence Database"
        )
        source = make_fake_source(segment=[bower_segment])
        response = self.client.get(reverse("source-detail", args=[source.id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertNotIn("Notation (Bower):", html)

    def test_image_link_displayed_when_no_source_links(self) -> None:
        source = make_fake_source(image_link="https://example.com/images")
        response = self.client.get(reverse("source-detail", args=[source.id]))
        html = str(response.content)
        self.assertIn("https://example.com/images", html)
        self.assertIn("View images on external site", html)

    def test_image_link_hidden_when_external_images_source_link_exists(self) -> None:
        source = make_fake_source(image_link="https://example.com/images")
        SourceURL.objects.create(
            source=source,
            url="https://example.com/external",
            url_type=SourceURL.URLTypes.EXTERNAL_IMAGES,
        )
        response = self.client.get(reverse("source-detail", args=[source.id]))
        html = str(response.content)
        # The SourceURL supersedes the legacy field: its link renders and the
        # legacy image_link does not, so the gallery link appears exactly once.
        self.assertIn("https://example.com/external", html)
        self.assertNotIn("https://example.com/images", html)
        self.assertEqual(html.count("View images on external site"), 1)

    def test_external_images_branch_does_not_leak_template_comment(self) -> None:
        # Regression test: the EXTERNAL_IMAGES branch's explanatory comment must
        # use {% comment %}, not a multi-line {# #} — Django only strips {# #}
        # on a single line, so a multi-line one renders verbatim to the user.
        source = make_fake_source(image_link="")
        SourceURL.objects.create(
            source=source,
            url="https://example.com/external",
            url_type=SourceURL.URLTypes.EXTERNAL_IMAGES,
        )
        response = self.client.get(reverse("source-detail", args=[source.id]))
        html = response.content.decode("utf-8")
        self.assertIn("View images on external site", html)
        self.assertNotIn("Same label as the legacy", html)
        self.assertNotIn("{#", html)

    def test_image_link_displayed_when_only_non_image_source_link_exists(self) -> None:
        source = make_fake_source(image_link="https://example.com/images")
        SourceURL.objects.create(
            source=source,
            url="https://example.com/iiif/manifest.json",
            url_type=SourceURL.URLTypes.IIIF_MANIFEST,
        )
        response = self.client.get(reverse("source-detail", args=[source.id]))
        html = str(response.content)
        self.assertIn("https://example.com/images", html)
        self.assertIn("View images on external site", html)

    def test_image_link_not_displayed_when_empty(self) -> None:
        source = make_fake_source(image_link="")
        response = self.client.get(reverse("source-detail", args=[source.id]))
        html = str(response.content)
        self.assertNotIn("View images on external site", html)
        # The property is a template boolean; a blank image_link must not leak "" through.
        self.assertIs(source.show_legacy_image_link, False)

    def test_iiif_manifest_link_renders_viewer(self) -> None:
        # Guards the template's url_type comparison: if it stops matching
        # IIIF_MANIFEST, this link silently degrades to the generic {% else %}
        # branch instead of the Universal Viewer.
        source = make_fake_source(image_link="")
        SourceURL.objects.create(
            source=source,
            url="https://example.com/iiif/manifest.json",
            url_type=SourceURL.URLTypes.IIIF_MANIFEST,
        )
        response = self.client.get(reverse("source-detail", args=[source.id]))
        html = response.content.decode("utf-8")
        self.assertIn("viewer/uv.html", html)
        self.assertIn("#?manifest=https://example.com/iiif/manifest.json", html)
        self.assertIn("View in IIIF Viewer", html)
        # The generic branch renders the url_type display name instead.
        self.assertNotIn("IIIF Manifest</a>", html)

    def test_non_iiif_source_link_renders_generic_label(self) -> None:
        source = make_fake_source(image_link="")
        SourceURL.objects.create(
            source=source,
            url="https://example.com/catalogue/record",
            url_type=SourceURL.URLTypes.HOST_INSTITUTION_RECORD,
        )
        response = self.client.get(reverse("source-detail", args=[source.id]))
        html = response.content.decode("utf-8")
        self.assertIn("https://example.com/catalogue/record", html)
        self.assertIn("Host Institution Record", html)
        self.assertNotIn("viewer/uv.html", html)


class SourceInventoryViewTest(HTMLContentsTestMixin, SourcePermissionsTestCase):
    view_name = "source-inventory"

    def test_permissions(self) -> None:
        self._run_get_permissions_test()

    def test_url_and_templates(self):
        source = make_fake_source()
        make_fake_chant(source=source)
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "full_inventory.html")

    def test_no_chants_returns_404(self):
        # Test that sources without chants return 404
        source_no_chants = make_fake_source(published=True)
        response = self.client.get(
            reverse("source-inventory", args=[source_no_chants.id])
        )
        self.assertEqual(response.status_code, 404)

    def test_chant_source_queryset(self):
        chant_source = make_fake_source()
        chant = make_fake_chant(source=chant_source)
        response = self.client.get(reverse("source-inventory", args=[chant_source.id]))
        self.assertEqual(chant_source, response.context["source"])
        self.assertIn(chant, response.context["chants"])

    def test_sequence_source_queryset(self):
        seq_source = make_fake_source(
            segment=[
                make_fake_segment(
                    id=settings.BOWER_SEGMENT_ID, name="Clavis Sequentiarium"
                )
            ],
            shelfmark="a sequence source",
            published=True,
        )
        sequence = make_fake_sequence(source=seq_source)
        response = self.client.get(reverse("source-inventory", args=[seq_source.id]))
        self.assertEqual(seq_source, response.context["source"])
        self.assertIn(sequence, response.context["chants"])

    def test_shelfmark_column(self):
        shelfmark = "Sigl-01"
        source = make_fake_source(published=True, shelfmark=shelfmark)
        make_fake_chant(source=source)
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        expected_html_substring = (
            f'<td title="{source.heading}">{source.short_heading}</td>'
        )
        self.assertContains(response, expected_html_substring, html=True)

    def test_marginalia_column(self):
        source = make_fake_source(published=True)
        chant = make_fake_chant(source=source)
        marginalia = chant.marginalia
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        html = str(response.content)
        self.assertIn(marginalia, html)
        expected_html_substring = f"<td>{marginalia}</td>"
        self.assertIn(expected_html_substring, html)

    def test_folio_column(self):
        source = make_fake_source(published=True)
        chant = make_fake_chant(source=source)
        folio = chant.folio
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        html = str(response.content)
        self.assertIn(folio, html)
        expected_html_substring = f"<td>{folio}</td>"
        self.assertIn(expected_html_substring, html)

    def test_sequence_column_for_chant_source(self):
        source = make_fake_source(published=True)
        chant = make_fake_chant(source=source)
        c_sequence = str(chant.c_sequence)
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        html = str(response.content)
        self.assertIn(c_sequence, html)
        self.assertIn(">Seq</th>", html)

    def test_sequence_column_for_sequence_source(self):
        bower_segment = make_fake_segment(
            id=settings.BOWER_SEGMENT_ID, name="Bower Sequence Database"
        )
        source = make_fake_source(published=True, segment=[bower_segment])
        sequence = make_fake_sequence(source=source)
        s_sequence = sequence.s_sequence
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        html = str(response.content)
        self.assertIn(s_sequence, html)
        self.assertIn(">Order</th>", html)  # #2327

    def test_feast_column(self):
        source = make_fake_source(published=True)
        feast = make_fake_feast()
        feast_name = feast.name
        feast_description = feast.description
        make_fake_chant(
            source=source,
            feast=feast,
        )
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        html = str(response.content)
        self.assertIn(feast_name, html)
        self.assertIn(feast_description, html)

    def test_service_column(self):
        source = make_fake_source(published=True)
        service = make_fake_service()
        service_name = service.name
        service_description = service.description
        fulltext = "manuscript full text"
        make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
            service=service,
        )
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        html = str(response.content)
        self.assertIn(service_name, html)
        self.assertIn(service_description, html)

    def test_genre_column(self):
        source = make_fake_source(published=True)
        genre = make_fake_genre()
        genre_name = genre.name
        genre_description = genre.description
        make_fake_chant(
            source=source,
            genre=genre,
        )
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        html = str(response.content)
        self.assertIn(genre_name, html)
        self.assertIn(genre_description, html)

    def test_position_column(self):
        source = make_fake_source(published=True)
        chant = make_fake_chant(
            source=source,
        )
        position = chant.position
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        html = str(response.content)
        self.assertIn(position, html)

    def test_incipit_column_for_chant_source(self):
        source = make_fake_source(published=True)
        chant = make_fake_chant(source=source)
        incipit = chant.incipit
        url = reverse("chant-detail", args=[chant.id])
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        html = str(response.content)
        self.assertIn(incipit, html)
        self.assertIn(url, html)
        expected_html_substring = f'<a href="{url}" target="_blank">{incipit}</a>'
        self.assertIn(expected_html_substring, html)

    def test_incipit_column_for_sequence_source(self):
        bower_segment = make_fake_segment(
            id=settings.BOWER_SEGMENT_ID, name="Bower Sequence Database"
        )
        source = make_fake_source(published=True, segment=[bower_segment])
        sequence = make_fake_sequence(source=source)
        incipit = sequence.incipit
        url = reverse("sequence-detail", args=[sequence.id])
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        html = str(response.content)
        self.assertIn(incipit, html)
        self.assertIn(url, html)
        expected_html_substring = f'<a href="{url}" target="_blank">{incipit}</a>'
        self.assertIn(expected_html_substring, html)

    def test_cantus_id_column(self):
        source = make_fake_source(published=True)
        chant = make_fake_chant(source=source)
        cantus_id = chant.cantus_id
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        html = str(response.content)
        self.assertIn(cantus_id, html)
        expected_html_substring = f"<td>{cantus_id}</td>"
        self.assertIn(expected_html_substring, html)

    def test_mode_column(self):
        source = make_fake_source(published=True)
        chant = make_fake_chant(
            source=source,
        )
        mode = "this is the mode"  # not a representative value, but
        # single numerals are found elsewhere in the template
        chant.mode = mode
        chant.save()
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        html = str(response.content)
        self.assertIn(mode, html)
        expected_html_substring = f"<td>{mode}</td>"
        self.assertIn(expected_html_substring, html)

    def test_diff_column(self):
        source = make_fake_source(published=True)
        differentia = "this is a differentia"  # not a representative value, but
        # most differentia are one or two characters, likely to be found elsewhere
        # in the template
        make_fake_chant(
            source=source,
            differentia=differentia,
        )
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        html = str(response.content)
        self.assertIn(differentia, html)
        expected_html_substring = f"<td>{differentia}</td>"
        self.assertIn(expected_html_substring, html)

    def test_dd_column(self):
        source: Source = make_fake_source(published=True)
        diff_id: str = make_random_string(3, "0123456789") + make_random_string(
            1, "abcd"
        )  # e.g., "012a"
        diff_db: Differentia = Differentia.objects.create(differentia_id=diff_id)
        chant: Chant = make_fake_chant(
            source=source,
        )
        chant.diff_db = diff_db
        chant.save()

        response = self.client.get(reverse("source-inventory", args=[source.id]))
        expected_html_substring: str = (
            f'<a href="https://differentiaedatabase.ca/differentia/{diff_id}" target="_blank">'
        )
        self.assertParsedContains(response, expected_html_substring)

    def test_redirect_with_source_parameter(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        source_id = source.id
        make_fake_chant(source=source)

        url = reverse("redirect-source-inventory")
        response = self.client.get(f"{url}?source={source_id}")
        self.assertRedirects(
            response, reverse("source-inventory", args=[source_id]), status_code=301
        )

    def test_redirect_without_source_parameter(self):
        url = reverse("redirect-source-inventory")
        # Omitting the source parameter to simulate a bad request
        response = self.client.get(url)
        self.assertEqual(response.status_code, 400)
        self.assertTemplateUsed(response, "400.html")


class SourceBrowseChantsViewTest(CsvExportLinkTestMixin, SourcePermissionsTestCase):
    view_name = "browse-chants"

    def test_permissions(self) -> None:
        self.run_request_permissions_test(
            url=reverse(self.view_name, args=[self.sources["unassigned_source"].id]),
            get_allowed_users=["superuser", "global viewer"],
            post_allowed_users=["superuser"],
            test_name="Unassigned source",
        )
        self.run_request_permissions_test(
            url=reverse(self.view_name, args=[self.sources["user_assigned_source"].id]),
            get_allowed_users=["user", "superuser", "global viewer"],
            post_allowed_users=["user", "superuser"],
            test_name="User assigned source",
        )
        self.run_request_permissions_test(
            url=reverse(
                self.view_name, args=[self.sources["editor_assigned_source"].id]
            ),
            get_allowed_users=["editor", "superuser", "global viewer"],
            post_allowed_users=["editor", "superuser"],
            test_name="Editor assigned source",
        )

    def test_url_and_templates(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        make_fake_chant(source=source)
        response = self.client.get(reverse("browse-chants", args=[source.id]))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "base.html")
        self.assertTemplateUsed(response, "browse_chants.html")

    def test_csv_export_link_uses_response_filename(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        make_fake_chant(source=source)
        response = self.client.get(reverse("browse-chants", args=[source.id]))

        self.assertCsvExportLinkHasNoDownloadAttribute(
            response.content.decode("utf-8"), source.id
        )

    def test_chant_rows_have_anchor_ids(self):
        # SourceEditChantsView.get_success_url redirects to `#chant-<pk>` after an
        # edit, so each row must carry the matching anchor or the user lands at
        # the top of the list instead of on the chant they edited (#1433).
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        chant = make_fake_chant(source=source)
        response = self.client.get(reverse("browse-chants", args=[source.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'id="chant-{chant.id}"')

    def test_external_images_link_prefers_source_url(self):
        # This page renders a single images link and does not render
        # source_links, so it must follow the SourceURL that supersedes
        # image_link rather than showing the stale legacy URL.
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(
            segment=[cantus_segment], image_link="https://example.com/legacy-images"
        )
        make_fake_chant(source=source)
        SourceURL.objects.create(
            source=source,
            url="https://example.com/source-url-images",
            url_type=SourceURL.URLTypes.EXTERNAL_IMAGES,
        )
        response = self.client.get(reverse("browse-chants", args=[source.id]))
        html = response.content.decode("utf-8")
        self.assertIn("https://example.com/source-url-images", html)
        self.assertNotIn("https://example.com/legacy-images", html)

    def test_external_images_link_falls_back_to_legacy_field(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(
            segment=[cantus_segment], image_link="https://example.com/legacy-images"
        )
        make_fake_chant(source=source)
        response = self.client.get(reverse("browse-chants", args=[source.id]))
        html = response.content.decode("utf-8")
        self.assertIn("https://example.com/legacy-images", html)
        self.assertIn("View images on external site", html)

    def test_visibility_by_segment(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        cantus_source = make_fake_source(segment=[cantus_segment], published=True)
        # Add a chant so the source has content
        make_fake_chant(source=cantus_source)
        response_1 = self.client.get(reverse("browse-chants", args=[cantus_source.id]))
        self.assertEqual(response_1.status_code, 200)

        # Sources without chants should return 404
        bower_segment = make_fake_segment(id=settings.BOWER_SEGMENT_ID)
        bower_source = make_fake_source(segment=[bower_segment], published=True)
        response_1 = self.client.get(reverse("browse-chants", args=[bower_source.id]))
        self.assertEqual(response_1.status_code, 404)

    def test_non_cantus_segment_source_appears_in_dropdown(self):
        # A source outside the CantusDatabase segment must appear in the sources dropdown so it can be marked as selected.
        make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        other_segment = make_fake_segment(id=9999)
        non_cantus_source = make_fake_source(segment=[other_segment], published=True)
        make_fake_chant(source=non_cantus_source)
        response = self.client.get(
            reverse("browse-chants", args=[non_cantus_source.id])
        )
        self.assertEqual(response.status_code, 200)
        sources_in_context = response.context["sources"]
        self.assertIn(non_cantus_source, sources_in_context)

    def test_no_chants_returns_404(self):
        # Test that sources without chants return 404
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source_no_chants = make_fake_source(segment=[cantus_segment], published=True)
        response = self.client.get(reverse("browse-chants", args=[source_no_chants.id]))
        self.assertEqual(response.status_code, 404)

    def test_filter_by_source(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        another_source = make_fake_source(segment=[cantus_segment])
        chant_in_source = make_fake_chant(source=source)
        chant_in_another_source = make_fake_chant(source=another_source)
        response = self.client.get(reverse("browse-chants", args=[source.id]))
        chants = response.context["chants"]
        self.assertIn(chant_in_source, chants)
        self.assertNotIn(chant_in_another_source, chants)

    def test_filter_by_feast(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        feast = make_fake_feast()
        another_feast = make_fake_feast()
        chant_in_feast = make_fake_chant(source=source, feast=feast)
        chant_in_another_feast = make_fake_chant(source=source, feast=another_feast)
        response = self.client.get(
            reverse("browse-chants", args=[source.id]), {"feast": feast.id}
        )
        chants = response.context["chants"]
        self.assertIn(chant_in_feast, chants)
        self.assertNotIn(chant_in_another_feast, chants)

    def test_filter_by_genre(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        genre = make_fake_genre()
        another_genre = make_fake_genre()
        chant_in_genre = make_fake_chant(source=source, genre=genre)
        chant_in_another_genre = make_fake_chant(source=source, genre=another_genre)
        response = self.client.get(
            reverse("browse-chants", args=[source.id]), {"genre": genre.id}
        )
        chants = response.context["chants"]
        self.assertIn(chant_in_genre, chants)
        self.assertNotIn(chant_in_another_genre, chants)

    def test_filter_by_folio(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        chant_on_folio = make_fake_chant(source=source, folio="001r")
        chant_on_another_folio = make_fake_chant(source=source, folio="002r")
        response = self.client.get(
            reverse("browse-chants", args=[source.id]), {"folio": "001r"}
        )
        chants = response.context["chants"]
        self.assertIn(chant_on_folio, chants)
        self.assertNotIn(chant_on_another_folio, chants)

    def test_folio_with_no_chants_left_shows_an_empty_list(self):
        # e.g. after every chant on 002r was renumbered in Bulk Edit (#2298)
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        make_fake_chant(source=source, folio="001r")
        make_fake_chant(source=source, folio="003r")
        response = self.client.get(
            reverse("browse-chants", args=[source.id]), {"folio": "002r"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["chants"]), [])
        self.assertContains(response, "No chants found.")
        self.assertIsNone(response.context.get("previous_folio"))
        self.assertIsNone(response.context.get("next_folio"))

    def test_no_folio_selected_shows_no_folio_navigation(self):
        # a chant without a folio must not count as the selected folio
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        make_fake_chant(source=source, folio=None)
        make_fake_chant(source=source, folio="001r")
        url = reverse("browse-chants", args=[source.id])
        for params in ({}, {"folio": ""}):
            with self.subTest(params=params):
                response = self.client.get(url, params)
                self.assertEqual(response.status_code, 200)
                self.assertIsNone(response.context.get("previous_folio"))
                self.assertIsNone(response.context.get("next_folio"))

    def test_page_past_the_end_shows_the_last_page(self):
        # e.g. a filter changed on page 5, or fewer chants match since (#2300)
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        chant = make_fake_chant(source=source, folio="001r")
        url = reverse("browse-chants", args=[source.id])
        for params in (
            {"page": "5"},
            {"page": "5", "folio": "001r"},
            {"page": "last"},
        ):
            with self.subTest(params=params):
                response = self.client.get(url, params)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["page_obj"].number, 1)
                self.assertIn(chant, response.context["chants"])

    def test_page_number_still_selects_the_page(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        for _ in range(SourceBrowseChantsView.paginate_by + 1):
            make_fake_chant(source=source, folio="001r")
        url = reverse("browse-chants", args=[source.id])
        for page, expected in (("2", 2), ("last", 2), ("1", 1), ("abc", 1)):
            with self.subTest(page=page):
                response = self.client.get(url, {"page": page})
                self.assertEqual(response.context["page_obj"].number, expected)

    def test_search_full_text(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        chant = make_fake_chant(source=source, manuscript_full_text=faker.sentence())
        search_term = get_random_search_term(chant.manuscript_full_text)
        response = self.client.get(
            reverse("browse-chants", args=[source.id]), {"search_text": search_term}
        )
        self.assertIn(chant, response.context["chants"])

    def test_search_incipit(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=faker.sentence(),
        )
        search_term = get_random_search_term(chant.incipit)
        response = self.client.get(
            reverse("browse-chants", args=[source.id]), {"search_text": search_term}
        )
        self.assertIn(chant, response.context["chants"])

    def test_search_full_text_std_spelling(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=faker.sentence(),
        )
        search_term = get_random_search_term(chant.manuscript_full_text_std_spelling)
        response = self.client.get(
            reverse("browse-chants", args=[source.id]), {"search_text": search_term}
        )
        self.assertIn(chant, response.context["chants"])

    def test_search_proofread(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        chant_std_proofread = make_fake_chant(
            source=source,
            manuscript_full_text_std_proofread=True,
            manuscript_full_text_proofread=False,
            volpiano_proofread=False,
        )
        chant_ft_proofread = make_fake_chant(
            source=source,
            manuscript_full_text_std_proofread=False,
            manuscript_full_text_proofread=True,
            volpiano_proofread=False,
        )
        chant_volpiano_proofread = make_fake_chant(
            source=source,
            manuscript_full_text_std_proofread=False,
            manuscript_full_text_proofread=False,
            volpiano_proofread=True,
        )
        response = self.client.get(
            reverse("browse-chants", args=[source.id]),
        )
        self.assertIn(chant_std_proofread, response.context["chants"])
        self.assertIn(chant_ft_proofread, response.context["chants"])
        self.assertIn(chant_volpiano_proofread, response.context["chants"])

        response = self.client.get(
            reverse("browse-chants", args=[source.id]),
            {"manuscript_full_text_std_proofread": True},
        )
        self.assertIn(chant_std_proofread, response.context["chants"])
        self.assertNotIn(chant_ft_proofread, response.context["chants"])
        self.assertNotIn(chant_volpiano_proofread, response.context["chants"])

        response = self.client.get(
            reverse("browse-chants", args=[source.id]),
            {"manuscript_full_text_std_proofread": False},
        )
        self.assertNotIn(chant_std_proofread, response.context["chants"])
        self.assertIn(chant_ft_proofread, response.context["chants"])
        self.assertIn(chant_volpiano_proofread, response.context["chants"])

        response = self.client.get(
            reverse("browse-chants", args=[source.id]),
            {"manuscript_full_text_proofread": True},
        )
        self.assertNotIn(chant_std_proofread, response.context["chants"])
        self.assertIn(chant_ft_proofread, response.context["chants"])
        self.assertNotIn(chant_volpiano_proofread, response.context["chants"])

        response = self.client.get(
            reverse("browse-chants", args=[source.id]),
            {"manuscript_full_text_proofread": False},
        )
        self.assertIn(chant_std_proofread, response.context["chants"])
        self.assertNotIn(chant_ft_proofread, response.context["chants"])
        self.assertIn(chant_volpiano_proofread, response.context["chants"])

        response = self.client.get(
            reverse("browse-chants", args=[source.id]),
            {"volpiano_proofread": True},
        )
        self.assertNotIn(chant_std_proofread, response.context["chants"])
        self.assertNotIn(chant_ft_proofread, response.context["chants"])
        self.assertIn(chant_volpiano_proofread, response.context["chants"])

        response = self.client.get(
            reverse("browse-chants", args=[source.id]),
            {"volpiano_proofread": False},
        )
        self.assertIn(chant_std_proofread, response.context["chants"])
        self.assertIn(chant_ft_proofread, response.context["chants"])
        self.assertNotIn(chant_volpiano_proofread, response.context["chants"])

    def test_context_source(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        make_fake_chant(source=source)
        response = self.client.get(reverse("browse-chants", args=[source.id]))
        self.assertEqual(source, response.context["source"])

    def test_context_folios(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        make_fake_chant(source=source, folio="001r")
        make_fake_chant(source=source, folio="001r")
        make_fake_chant(source=source, folio="001v")
        make_fake_chant(source=source, folio="001v")
        make_fake_chant(source=source, folio="002r")
        make_fake_chant(source=source, folio="002v")
        response = self.client.get(reverse("browse-chants", args=[source.id]))
        # the element in "folios" should be unique and ordered in this way
        folios = response.context["folios"]
        self.assertEqual(list(folios), ["001r", "001v", "002r", "002v"])

    def test_redirect_with_source_parameter(self):
        cantus_segment = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        source = make_fake_source(segment=[cantus_segment])
        make_fake_chant(source=source)
        source_id = source.id

        url = reverse("redirect-chants")
        response = self.client.get(f"{url}?source={source_id}")
        self.assertRedirects(
            response, reverse("browse-chants", args=[source_id]), status_code=301
        )

    def test_redirect_without_source_parameter(self):
        url = reverse("redirect-chants")

        # Omitting the source parameter to simulate a bad request
        response = self.client.get(url)
        self.assertEqual(response.status_code, 400)
        self.assertTemplateUsed(response, "400.html")


class SourceListViewTest(CustomAccessTestMixin, TestCase):

    def test_url_and_templates(self):
        response = self.client.get(reverse("source-list"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "base.html")
        self.assertTemplateUsed(response, "source_lists/source_list.html")

    def test_images_column_prefers_source_url(self):
        source = make_fake_source(
            published=True, image_link="https://example.com/legacy-images"
        )
        SourceURL.objects.create(
            source=source,
            url="https://example.com/source-url-images",
            url_type=SourceURL.URLTypes.EXTERNAL_IMAGES,
        )
        response = self.client.get(reverse("source-list"))
        html = response.content.decode("utf-8")
        self.assertIn("https://example.com/source-url-images", html)
        self.assertNotIn("https://example.com/legacy-images", html)

    def test_images_column_does_not_query_per_source(self):
        # The Images column calls Source.external_images_url on every row, so
        # the list queryset prefetches source_links. Without it this page costs
        # one extra query per source, up to paginate_by = 100.
        for _ in range(5):
            source = make_fake_source(published=True)
            SourceURL.objects.create(
                source=source,
                url="https://example.com/source-url-images",
                url_type=SourceURL.URLTypes.EXTERNAL_IMAGES,
            )
        with CaptureQueriesContext(connection) as ctx:
            self.client.get(reverse("source-list"))
        source_link_queries = [
            q for q in ctx.captured_queries if "main_app_sourceurl" in q["sql"]
        ]
        self.assertEqual(len(source_link_queries), 1, source_link_queries)

    def test_provenances_and_date_range_in_context(self):
        """`provenances` are options in the selector; `date_range_min`/`date_range_max`
        bound the year-range slider."""
        provenance = make_fake_provenance()
        make_fake_century(name="10th century")
        make_fake_century(name="15th century")
        response = self.client.get(reverse("source-list"))
        provenances = response.context["provenances"]
        self.assertIn({"id": provenance.id, "name": provenance.name}, provenances)
        self.assertEqual(response.context["date_range_min"], 900)
        self.assertEqual(response.context["date_range_max"], 1500)

    def test_permissions(self) -> None:
        published_source = make_fake_source(published=True)
        editor_assigned_source = make_fake_source(
            published=False, current_editors=[self.users["editor"]]
        )
        user_assigned_source = make_fake_source(
            published=False, current_editors=[self.users["user"]]
        )
        unassigned_source = make_fake_source(published=False)
        with self.subTest("Visible to anonymous user"):
            resp = self.client.get(reverse("source-list"))
            sources = resp.context["sources"]
            self.assertCountEqual(sources, [published_source])
        with self.subTest("Visible to superuser"):
            self.client.force_login(self.users["superuser"])
            resp = self.client.get(reverse("source-list"))
            sources = resp.context["sources"]
            self.assertCountEqual(
                sources,
                [
                    published_source,
                    editor_assigned_source,
                    user_assigned_source,
                    unassigned_source,
                ],
            )
        with self.subTest("Visible to global viewer"):
            self.client.force_login(self.users["global viewer"])
            resp = self.client.get(reverse("source-list"))
            sources = resp.context["sources"]
            self.assertCountEqual(
                sources,
                [
                    published_source,
                    editor_assigned_source,
                    user_assigned_source,
                    unassigned_source,
                ],
            )
        with self.subTest("Visible to editor"):
            self.client.force_login(self.users["editor"])
            resp = self.client.get(reverse("source-list"))
            sources = resp.context["sources"]
            self.assertCountEqual(sources, [published_source, editor_assigned_source])
        with self.subTest("Visible to user"):
            self.client.force_login(self.users["user"])
            resp = self.client.get(reverse("source-list"))
            sources = resp.context["sources"]
            self.assertCountEqual(sources, [published_source, user_assigned_source])
        with self.subTest("Visible to expired global viewer"):
            self.client.force_login(self.users["expired global viewer"])
            resp = self.client.get(reverse("source-list"))
            sources = resp.context["sources"]
            self.assertCountEqual(sources, [published_source])

    def test_filter_by_segment(self):
        """The source list can be filtered by `segment`, `country`, `provenance`, `century`, and `full_source`"""
        cantus_segment = make_fake_segment(name="cantus")
        clavis_segment = make_fake_segment(name="clavis")
        chant_source = make_fake_source(
            segment=[cantus_segment], shelfmark="chant source", published=True
        )
        seq_source = make_fake_source(
            segment=[clavis_segment], shelfmark="sequence source", published=True
        )

        # display chant sources only
        response = self.client.get(
            reverse("source-list"), {"segment": cantus_segment.id}
        )
        sources = response.context["sources"]
        self.assertIn(chant_source, sources)
        self.assertNotIn(seq_source, sources)

        # display sequence sources only
        response = self.client.get(
            reverse("source-list"), {"segment": clavis_segment.id}
        )
        sources = response.context["sources"]
        self.assertIn(seq_source, sources)
        self.assertNotIn(chant_source, sources)

    def test_filter_by_country(self):
        hold_inst_austria = make_fake_institution(country="Austria")
        hold_inst_germany = make_fake_institution(country="Germany")
        austria_source = make_fake_source(
            holding_institution=hold_inst_austria,
            published=True,
            shelfmark="source from Austria",
        )
        germany_source = make_fake_source(
            holding_institution=hold_inst_germany,
            published=True,
            shelfmark="source from Germany",
        )
        no_country_source = make_fake_source(
            holding_institution=None,
            published=True,
            shelfmark="source with no country",
        )

        # Display sources from Austria only
        response = self.client.get(reverse("source-list"), {"country": "Austria"})
        sources = response.context["sources"]
        self.assertIn(austria_source, sources)
        self.assertNotIn(germany_source, sources)
        self.assertNotIn(no_country_source, sources)

        # Display sources from Germany only
        response = self.client.get(reverse("source-list"), {"country": "Germany"})
        sources = response.context["sources"]
        self.assertIn(germany_source, sources)
        self.assertNotIn(austria_source, sources)
        self.assertNotIn(no_country_source, sources)

        # Display sources with no country filter (all published sources)
        response = self.client.get(reverse("source-list"))
        sources = response.context["sources"]
        self.assertIn(austria_source, sources)
        self.assertIn(germany_source, sources)
        self.assertIn(no_country_source, sources)

    def test_filter_by_provenance(self):
        aachen = make_fake_provenance()
        albi = make_fake_provenance()
        aachen_source = make_fake_source(
            provenance=aachen,
            published=True,
            shelfmark="source originated in Aachen",
        )
        albi_source = make_fake_source(
            provenance=albi,
            published=True,
            shelfmark="source originated in Albi",
        )
        no_provenance_source = make_fake_source(
            published=True,
            provenance=None,
            shelfmark="source with empty provenance",
        )

        # display sources in Aachen
        response = self.client.get(reverse("source-list"), {"provenance": aachen.id})
        sources = response.context["sources"]
        # only aachen_source should be in the list
        self.assertIn(aachen_source, sources)
        self.assertNotIn(albi_source, sources)
        self.assertNotIn(no_provenance_source, sources)

    def test_filter_by_date_range(self):
        ninth_century = make_fake_century(name="09th century")
        tenth_century = make_fake_century(name="10th century")
        fifteenth_century = make_fake_century(name="15th century")

        ninth_century_source = make_fake_source(published=True, shelfmark="9th")
        ninth_century_source.century.set([ninth_century])

        tenth_century_source = make_fake_source(published=True, shelfmark="10th")
        tenth_century_source.century.set([tenth_century])

        fifteenth_century_source = make_fake_source(published=True, shelfmark="15th")
        fifteenth_century_source.century.set([fifteenth_century])

        # Range 800-999 overlaps 9th and 10th centuries; not 15th
        response = self.client.get(
            reverse("source-list"), {"dateStart": 800, "dateEnd": 999}
        )
        sources = response.context["sources"]
        self.assertIn(ninth_century_source, sources)
        self.assertIn(tenth_century_source, sources)
        self.assertNotIn(fifteenth_century_source, sources)

        # Only dateStart: sources whose century max_date >= 1400
        response = self.client.get(reverse("source-list"), {"dateStart": 1400})
        sources = response.context["sources"]
        self.assertNotIn(ninth_century_source, sources)
        self.assertNotIn(tenth_century_source, sources)
        self.assertIn(fifteenth_century_source, sources)

        # Only dateEnd: sources whose century min_date <= 999
        response = self.client.get(reverse("source-list"), {"dateEnd": 999})
        sources = response.context["sources"]
        self.assertIn(ninth_century_source, sources)
        self.assertIn(tenth_century_source, sources)
        self.assertNotIn(fifteenth_century_source, sources)

    def test_date_range_does_not_hide_sources_without_century(self) -> None:
        """A source with no century assigned must not disappear from the list
        just because the date-range form was submitted at its default (full)
        span -- it should only be filtered out when the range is actually
        narrowed. Regression test for undated sources vanishing from search.
        """
        # Dated centuries establish the outer slider bounds: 800-1499, which
        # the view rounds/clips to a default range of 800-1500.
        make_fake_century(name="09th century")
        tenth_century = make_fake_century(name="10th century")
        make_fake_century(name="15th century")

        undated_source = make_fake_source(published=True, shelfmark="no century")
        undated_source.century.set([])
        tenth_century_source = make_fake_source(published=True, shelfmark="10th")
        tenth_century_source.century.set([tenth_century])

        with self.subTest("No date params: undated source is shown"):
            response = self.client.get(reverse("source-list"))
            self.assertIn(undated_source, response.context["sources"])

        with self.subTest("Default full-range params: undated source is shown"):
            response = self.client.get(
                reverse("source-list"), {"dateStart": 800, "dateEnd": 1500}
            )
            self.assertIn(undated_source, response.context["sources"])

        with self.subTest("Range beyond the bounds: undated source is shown"):
            response = self.client.get(
                reverse("source-list"), {"dateStart": 600, "dateEnd": 3000}
            )
            self.assertIn(undated_source, response.context["sources"])

        with self.subTest("Genuine narrowing: undated source is filtered out"):
            response = self.client.get(
                reverse("source-list"), {"dateStart": 900, "dateEnd": 999}
            )
            sources = response.context["sources"]
            self.assertNotIn(undated_source, sources)
            self.assertIn(tenth_century_source, sources)

    def test_ccdb_browse_date_range_does_not_hide_sources_without_century(
        self,
    ) -> None:
        """`CcdbBrowseView` reuses `SourceListView`'s date-range filtering
        unchanged, so it must exhibit the same undated-source regression
        fix as the plain source list: shown at the default (full) range,
        filtered out only once the range is genuinely narrowed.
        """
        ccdb_segment = make_fake_segment(id=settings.CCDB_SEGMENT_ID)
        make_fake_century(name="09th century")
        tenth_century = make_fake_century(name="10th century")
        make_fake_century(name="15th century")

        undated_source = make_fake_source(
            segment=[ccdb_segment], published=True, shelfmark="no century"
        )
        undated_source.century.set([])
        tenth_century_source = make_fake_source(
            segment=[ccdb_segment], published=True, shelfmark="10th"
        )
        tenth_century_source.century.set([tenth_century])

        with self.subTest("No date params: undated source is shown"):
            response = self.client.get(reverse("ccdb-browse"))
            self.assertIn(undated_source, response.context["sources"])

        with self.subTest("Default full-range params: undated source is shown"):
            response = self.client.get(
                reverse("ccdb-browse"), {"dateStart": 800, "dateEnd": 1500}
            )
            self.assertIn(undated_source, response.context["sources"])

        with self.subTest("Genuine narrowing: undated source is filtered out"):
            response = self.client.get(
                reverse("ccdb-browse"), {"dateStart": 900, "dateEnd": 999}
            )
            sources = response.context["sources"]
            self.assertNotIn(undated_source, sources)
            self.assertIn(tenth_century_source, sources)

    def test_search_by_identifier_does_not_hide_undated_source(self) -> None:
        """Regression test for an undated source (e.g. Otto Ege MS 22)
        disappearing from an identifier search. The source list form submits
        the date-range slider's default (full) bounds alongside any search
        term, so a general/identifier search must not be affected by that.
        """
        make_fake_century(name="09th century")
        make_fake_century(name="15th century")

        undated_source = make_fake_source(published=True, shelfmark="Otto Ege MS 22")
        undated_source.century.set([])
        SourceIdentifier.objects.create(
            source=undated_source,
            identifier="Ege-22",
            type=SourceIdentifier.OTHER,
        )

        response = self.client.get(
            reverse("source-list"),
            {"general": "Ege-22", "dateStart": 800, "dateEnd": 1500},
        )
        self.assertIn(undated_source, response.context["sources"])

    def test_advanced_search_active_reflects_date_range_narrowing(self) -> None:
        """`advanced_search_active` controls whether the advanced-search
        panel opens by default; it must not flip on just because the
        date-range slider submits its default (full) bounds.
        """
        make_fake_century(name="09th century")
        make_fake_century(name="15th century")

        with self.subTest("No params: advanced search not active"):
            response = self.client.get(reverse("source-list"))
            self.assertFalse(response.context["advanced_search_active"])

        with self.subTest("Default full-range params: advanced search not active"):
            response = self.client.get(
                reverse("source-list"), {"dateStart": 800, "dateEnd": 1500}
            )
            self.assertFalse(response.context["advanced_search_active"])

        with self.subTest("Narrowed range: advanced search active"):
            response = self.client.get(
                reverse("source-list"), {"dateStart": 900, "dateEnd": 999}
            )
            self.assertTrue(response.context["advanced_search_active"])

    def test_filter_by_full_source(self) -> None:
        full_source = make_fake_source(
            source_completeness=Source.SourceCompletenessChoices.FULL_SOURCE,
            published=True,
            shelfmark="full source",
        )
        fragment = make_fake_source(
            source_completeness=Source.SourceCompletenessChoices.FRAGMENT,
            published=True,
            shelfmark="fragment",
        )
        reconstruction = make_fake_source(
            source_completeness=Source.SourceCompletenessChoices.RECONSTRUCTION,
            published=True,
            shelfmark="reconstruction",
        )
        fragmented = make_fake_source(
            source_completeness=Source.SourceCompletenessChoices.FRAGMENTED,
            published=True,
            shelfmark="fragmented",
        )

        with self.subTest("Display all sources: No query params"):
            response = self.client.get(reverse("source-list"))
            sources = response.context["sources"]
            self.assertIn(full_source, sources)
            self.assertIn(fragment, sources)
            self.assertIn(reconstruction, sources)
            self.assertIn(fragmented, sources)

        with self.subTest("Display all sources: All sourceCompleteness params"):
            response = self.client.get(
                reverse("source-list"),
                {"sourceCompleteness": Source.SourceCompletenessChoices.values},
            )
            sources = response.context["sources"]
            self.assertIn(full_source, sources)
            self.assertIn(fragment, sources)
            self.assertIn(reconstruction, sources)
            self.assertIn(fragmented, sources)

        with self.subTest("Display full sources only"):
            response = self.client.get(
                reverse("source-list"),
                {"sourceCompleteness": Source.SourceCompletenessChoices.FULL_SOURCE},
            )
            sources = response.context["sources"]
            self.assertIn(full_source, sources)
            self.assertNotIn(fragment, sources)
            self.assertNotIn(reconstruction, sources)
            self.assertNotIn(fragmented, sources)

        with self.subTest("Display fragments"):
            response = self.client.get(
                reverse("source-list"),
                {"sourceCompleteness": Source.SourceCompletenessChoices.FRAGMENT},
            )
            sources = response.context["sources"]
            self.assertNotIn(full_source, sources)
            self.assertIn(fragment, sources)
            self.assertNotIn(reconstruction, sources)
            self.assertNotIn(fragmented, sources)

        with self.subTest("Display fragmented sources"):
            response = self.client.get(
                reverse("source-list"),
                {"sourceCompleteness": Source.SourceCompletenessChoices.FRAGMENTED},
            )
            sources = response.context["sources"]
            self.assertNotIn(full_source, sources)
            self.assertNotIn(fragment, sources)
            self.assertNotIn(reconstruction, sources)
            self.assertIn(fragmented, sources)

        with self.subTest(
            "Display multiple source types: fragmented and reconstructions"
        ):
            response = self.client.get(
                reverse("source-list"),
                {
                    "sourceCompleteness": [
                        Source.SourceCompletenessChoices.FRAGMENTED,
                        Source.SourceCompletenessChoices.RECONSTRUCTION,
                    ]
                },
            )
            sources = response.context["sources"]
            self.assertNotIn(full_source, sources)
            self.assertNotIn(fragment, sources)
            self.assertIn(reconstruction, sources)
            self.assertIn(fragmented, sources)

    def test_filter_by_production_method(self) -> None:
        manuscript_source = make_fake_source(
            production_method=Source.ProductionMethodChoices.MANUSCRIPT, published=True
        )
        print_source = make_fake_source(
            production_method=Source.ProductionMethodChoices.PRINT, published=True
        )
        with self.subTest("All sources"):
            response = self.client.get(reverse("source-list"))
            sources = response.context["sources"]
            self.assertIn(manuscript_source, sources)
            self.assertIn(print_source, sources)
        with self.subTest("Manuscript sources only"):
            response = self.client.get(
                reverse("source-list"),
                {"prodMethod": Source.ProductionMethodChoices.MANUSCRIPT},
            )
            sources = response.context["sources"]
            self.assertIn(manuscript_source, sources)
            self.assertNotIn(print_source, sources)
        with self.subTest("Print sources only"):
            response = self.client.get(
                reverse("source-list"),
                {"prodMethod": Source.ProductionMethodChoices.PRINT},
            )
            sources = response.context["sources"]
            self.assertNotIn(manuscript_source, sources)
            self.assertIn(print_source, sources)

    def test_filter_by_inventoried(self) -> None:
        inventoried_source = make_fake_source(number_of_chants=5, published=True)
        zero_chants_source = make_fake_source(number_of_chants=0, published=True)
        null_chants_source = make_fake_source(number_of_chants=None, published=True)

        with self.subTest("No parameter: all sources shown"):
            response = self.client.get(reverse("source-list"))
            sources = response.context["sources"]
            self.assertIn(inventoried_source, sources)
            self.assertIn(zero_chants_source, sources)
            self.assertIn(null_chants_source, sources)

        with self.subTest("inventoried=all: all sources shown"):
            response = self.client.get(reverse("source-list"), {"inventoried": "all"})
            sources = response.context["sources"]
            self.assertIn(inventoried_source, sources)
            self.assertIn(zero_chants_source, sources)
            self.assertIn(null_chants_source, sources)

        with self.subTest(
            "inventoried=inventoried: only sources with chants are shown"
        ):
            response = self.client.get(
                reverse("source-list"), {"inventoried": "inventoried"}
            )
            sources = response.context["sources"]
            self.assertIn(inventoried_source, sources)
            self.assertNotIn(zero_chants_source, sources)
            self.assertNotIn(null_chants_source, sources)

        with self.subTest(
            "inventoried=nonInventoried: sources with chants are excluded"
        ):
            response = self.client.get(
                reverse("source-list"), {"inventoried": "nonInventoried"}
            )
            sources = response.context["sources"]
            self.assertNotIn(inventoried_source, sources)
            self.assertIn(zero_chants_source, sources)
            self.assertIn(null_chants_source, sources)

    def test_search_by_title(self) -> None:
        """The "general search" field searches in `title`, `shelfmark`, `description`, and `summary`"""
        source = make_fake_source(
            shelfmark=faker.sentence(),
            published=True,
        )
        search_term = get_random_search_term(source.shelfmark)

        # Partial matching
        response = self.client.get(reverse("source-list"), {"general": search_term})
        self.assertIn(source, response.context["sources"])

        # Exact matching
        response = self.client.get(
            reverse("source-list"), {"general": f'"{source.shelfmark}"'}
        )
        self.assertIn(source, response.context["sources"])

        # Test that postgres searches unaccented version of title
        unaccented_title = source.shelfmark
        accented_title = add_accents_to_string(unaccented_title)
        source.title = accented_title
        source.save()
        response = self.client.get(
            reverse("source-list"), {"general": f'"{source.title}"'}
        )
        self.assertIn(source, response.context["sources"])

    def test_search_by_shelfmark(self) -> None:
        hinst = make_fake_institution(name="Fake Institution", siglum="FA-Ke")
        source = make_fake_source(
            published=True, shelfmark="title", holding_institution=hinst
        )
        search_term = get_random_search_term(source.shelfmark)

        # Partial matching
        response = self.client.get(reverse("source-list"), {"general": search_term})
        self.assertIn(source, response.context["sources"])

        # Exact matching
        response = self.client.get(
            reverse("source-list"), {"general": f'"{source.shelfmark}"'}
        )
        self.assertIn(source, response.context["sources"])

        # Test that postgres searches unaccented version of shelfmark
        unaccented_siglum = source.shelfmark
        accented_siglum = add_accents_to_string(unaccented_siglum)
        source.siglum = accented_siglum
        source.save()
        response = self.client.get(
            reverse("source-list"), {"general": f'"{source.siglum}"'}
        )
        self.assertIn(source, response.context["sources"])

    def test_search_by_description(self) -> None:
        source = make_fake_source(
            description=faker.sentence(),
            published=True,
            shelfmark="title",
        )
        search_term = get_random_search_term(source.description)

        # Partial matching
        response = self.client.get(reverse("source-list"), {"general": search_term})
        self.assertIn(source, response.context["sources"])

        # Exact matching
        response = self.client.get(
            reverse("source-list"), {"general": f'"{source.description}"'}
        )
        self.assertIn(source, response.context["sources"])

        # Test that postgres searches unaccented version of description
        unaccented_description = source.description
        accented_description = add_accents_to_string(unaccented_description)
        source.description = accented_description
        source.save()
        response = self.client.get(
            reverse("source-list"), {"general": f'"{source.description}"'}
        )
        self.assertIn(source, response.context["sources"])

    def test_search_by_summary(self) -> None:
        source = make_fake_source(
            summary=faker.sentence(),
            published=True,
            shelfmark="title",
        )
        search_term = get_random_search_term(source.summary)

        # Partial matching
        response = self.client.get(reverse("source-list"), {"general": search_term})
        self.assertIn(source, response.context["sources"])

        # Exact matching
        response = self.client.get(
            reverse("source-list"), {"general": f'"{source.summary}"'}
        )
        self.assertIn(source, response.context["sources"])

        # Test that postgres searches unaccented version of summary
        unaccented_summary = source.summary
        accented_summary = add_accents_to_string(unaccented_summary)
        source.summary = accented_summary
        source.save()
        response = self.client.get(
            reverse("source-list"), {"general": f'"{source.summary}"'}
        )
        self.assertIn(source, response.context["sources"])

    def test_search_by_indexing_notes(self) -> None:
        """The "indexing notes" field searches in `indexing_notes` and indexer/editor related fields"""
        source = make_fake_source(
            indexing_notes=faker.sentence(),
            published=True,
            shelfmark="title",
        )
        search_term = get_random_search_term(source.indexing_notes)

        # Partial matching
        response = self.client.get(reverse("source-list"), {"indexing": search_term})
        self.assertIn(source, response.context["sources"])

        # Exact matching
        response = self.client.get(
            reverse("source-list"), {"indexing": f'"{source.indexing_notes}"'}
        )
        self.assertIn(source, response.context["sources"])

        # Test that postgres searches unaccented version of indexing_notes
        unaccented_indexing_notes = source.indexing_notes
        accented_indexing_notes = add_accents_to_string(unaccented_indexing_notes)
        source.indexing_notes = accented_indexing_notes
        source.save()
        response = self.client.get(
            reverse("source-list"), {"indexing": f'"{source.indexing_notes}"'}
        )
        self.assertIn(source, response.context["sources"])

    def test_search_by_name(self) -> None:
        source = make_fake_source(
            name=faker.sentence(), published=True, shelfmark="title"
        )
        search_term = get_random_search_term(source.name)

        # Partial matching
        response = self.client.get(reverse("source-list"), {"general": search_term})
        self.assertIn(source, response.context["sources"])

        # Exact matching
        response = self.client.get(
            reverse("source-list"), {"general": f'"{source.name}"'}
        )
        self.assertIn(source, response.context["sources"])

    def test_search_by_provenance_and_trailing_punctuation(self) -> None:
        provenance = make_fake_provenance()
        provenance.name = "Kremsmünster"
        provenance.save()
        source = make_fake_source(
            provenance=provenance,
            published=True,
            shelfmark="title",
        )

        for term in ["Kremsmünster", "Kremsmünster,"]:
            with self.subTest(term=term):
                response = self.client.get(reverse("source-list"), {"general": term})
                self.assertIn(source, response.context["sources"])

    def test_search_by_identifier_with_colon_and_trailing_punctuation(self) -> None:
        source = make_fake_source(
            published=True,
            shelfmark="title",
            dact_id="D:06e4d",
            fragmentarium_id="F:01a2b",
        )
        SourceIdentifier.objects.create(
            source=source,
            identifier="ID:123",
            type=SourceIdentifier.OTHER,
        )

        for term in ["D:06e4d", "D:06e4d,", "F:01a2b", "ID:123", "ID:123,"]:
            with self.subTest(term=term):
                response = self.client.get(reverse("source-list"), {"general": term})
                self.assertIn(source, response.context["sources"])

    def test_ordering(self) -> None:
        """
        Order is currently available by country, city + institution name (parameter:
        "city_institution"), and siglum + shelfmark. Siglum + shelfmark is the default.
        """
        sources = []
        # Add a source from a private collector
        private_collector = make_fake_institution(is_private_collector=True)
        sources.append(make_fake_source(holding_institution=private_collector))
        # Add a source with no holding institution
        sources.append(make_fake_source(holding_institution=None))
        # Create a bunch of other sources
        for _ in range(10):
            inst = make_fake_institution()
            sources.append(make_fake_source(holding_institution=inst))
        # Make sure we have a source with the same country but different holding
        # institution than our other sources.
        sources.append(
            make_fake_source(
                holding_institution=make_fake_institution(country=inst.country)
            )
        )
        # Make sure we have a source with the same institution as another source
        sources.append(make_fake_source(holding_institution=inst))
        # Default ordering is by siglum and shelfmark, ascending
        with self.subTest("Default ordering"):
            response = self.client.get(reverse("source-list"))
            response_sources = response.context["sources"]
            expected_source_order = sorted(
                sources,
                key=lambda source: (
                    source.holding_institution is None
                    or source.holding_institution.is_private_collector,
                    (
                        source.holding_institution.siglum
                        if source.holding_institution
                        and not source.holding_institution.is_private_collector
                        else ""
                    ),
                    source.shelfmark,
                ),
            )
            self.assertEqual(list(expected_source_order), list(response_sources))
            response_reverse = self.client.get(reverse("source-list"), {"sort": "desc"})
            response_sources_reverse = response_reverse.context["sources"]
            self.assertEqual(
                list(reversed(expected_source_order)), list(response_sources_reverse)
            )
        with self.subTest("Order by country"):
            response = self.client.get(reverse("source-list"), {"order": "country"})
            response_sources = response.context["sources"]
            expected_source_order = sorted(
                sources,
                key=lambda source: (
                    source.holding_institution is None,
                    (
                        source.holding_institution.country
                        if source.holding_institution
                        else ""
                    ),
                    (
                        (
                            source.holding_institution.siglum is None,
                            source.holding_institution.siglum or "",
                        )
                        if source.holding_institution
                        else (True, "")
                    ),
                    source.shelfmark,
                    source.pk,
                ),
            )
            self.assertEqual(list(expected_source_order), list(response_sources))
            response_reverse = self.client.get(
                reverse("source-list"), {"order": "country", "sort": "desc"}
            )
            response_sources_reverse = response_reverse.context["sources"]
            self.assertEqual(
                list(reversed(expected_source_order)), list(response_sources_reverse)
            )
        with self.subTest("Order by city and institution name"):
            response = self.client.get(
                reverse("source-list"), {"order": "city_institution"}
            )
            response_sources = response.context["sources"]
            expected_source_order = sorted(
                sources,
                key=lambda source: (
                    source.holding_institution is None,
                    (
                        source.holding_institution.city
                        if source.holding_institution
                        else ""
                    ),
                    (
                        source.holding_institution.name
                        if source.holding_institution
                        else ""
                    ),
                    (
                        source.holding_institution.siglum
                        if source.holding_institution
                        and source.holding_institution.is_private_collector
                        else ""
                    ),
                    source.shelfmark,
                ),
            )
            self.assertEqual(list(expected_source_order), list(response_sources))
            response_reverse = self.client.get(
                reverse("source-list"), {"order": "city_institution", "sort": "desc"}
            )
            response_sources_reverse = response_reverse.context["sources"]
            self.assertEqual(
                list(reversed(expected_source_order)), list(response_sources_reverse)
            )

    def test_ordering_by_has_image(self) -> None:
        """
        The Image Link column sorts on whether a source has an external image
        gallery, grouping the sources that show an "Images" link ahead of those
        that do not on the first (ascending) click.

        The column renders `Source.external_images_url`, which reads an
        EXTERNAL_IMAGES SourceURL first and only falls back to the legacy
        `image_link` field, so the assertions below read the same property
        rather than `image_link`: a sort that looked at `image_link` alone
        would group every SourceURL-backed gallery with the imageless sources.
        """
        with_images = []
        without_images = []

        # Legacy field only.
        with_images.append(make_fake_source(image_link="https://example.com/legacy"))
        # SourceURL only — the case a sort on `image_link` alone gets wrong.
        src_source_url_only = make_fake_source(image_link=None)
        SourceURL.objects.create(
            source=src_source_url_only,
            url="https://example.com/source-url-images",
            url_type=SourceURL.URLTypes.EXTERNAL_IMAGES,
        )
        with_images.append(src_source_url_only)
        # SourceURL superseding an empty legacy field.
        src_both = make_fake_source(image_link="")
        SourceURL.objects.create(
            source=src_both,
            url="https://example.com/supersedes-empty",
            url_type=SourceURL.URLTypes.EXTERNAL_IMAGES,
        )
        with_images.append(src_both)

        without_images.append(make_fake_source(image_link=None))
        without_images.append(make_fake_source(image_link=""))
        # A SourceURL of some other type is not an image gallery.
        src_manifest_only = make_fake_source(image_link=None)
        SourceURL.objects.create(
            source=src_manifest_only,
            url="https://example.com/manifest.json",
            url_type=SourceURL.URLTypes.IIIF_MANIFEST,
        )
        without_images.append(src_manifest_only)

        for sort_param, expect_images_first in [("asc", True), ("desc", False)]:
            with self.subTest(sort=sort_param):
                response = self.client.get(
                    reverse("source-list"),
                    {"order": "has_image", "sort": sort_param},
                )
                result = list(response.context["sources"])
                result_ids = {source.id for source in result}
                for source in with_images + without_images:
                    self.assertIn(source.id, result_ids)

                # Assert on the rendered property, not the sort key.
                groups = [bool(source.external_images_url) for source in result]
                self.assertEqual(
                    groups,
                    sorted(groups, reverse=expect_images_first),
                    f"sort={sort_param}: sources with and without an image "
                    f"gallery are interleaved",
                )

    def test_ordering_by_num_chants(self) -> None:
        """
        The Chants / Melodies column sorts by chant count, and the first
        (ascending) click brings the sources with no indexed chants to the top
        (#2012).

        `number_of_chants` is NULL rather than 0 for a source that has never
        held a chant, since it is only written when a chant or sequence is
        saved or deleted. The column renders those as "0", so the sort treats
        them as 0 too — sorting NULLs last in both directions would leave them
        unreachable.
        """
        src_many = make_fake_source(number_of_chants=100)
        src_few = make_fake_source(number_of_chants=5)
        src_zero = make_fake_source(number_of_chants=0)
        src_null = make_fake_source(number_of_chants=None)

        def positions(sort_param: str) -> dict[int, int]:
            response = self.client.get(
                reverse("source-list"), {"order": "num_chants", "sort": sort_param}
            )
            result = list(response.context["sources"])
            self.assertEqual(len(result), 4)
            return {source.id: index for index, source in enumerate(result)}

        with self.subTest(sort="asc"):
            pos = positions("asc")
            # A NULL count sorts with the literal 0 it is displayed as, ahead
            # of every source that has chants.
            self.assertLess(pos[src_null.id], pos[src_few.id])
            self.assertLess(pos[src_zero.id], pos[src_few.id])
            self.assertLess(pos[src_few.id], pos[src_many.id])

        with self.subTest(sort="desc"):
            pos = positions("desc")
            self.assertLess(pos[src_many.id], pos[src_few.id])
            self.assertLess(pos[src_few.id], pos[src_null.id])
            self.assertLess(pos[src_few.id], pos[src_zero.id])

    def test_ordering_by_num_chants_breaks_ties_by_siglum(self) -> None:
        """
        Chant counts tie constantly, so equal counts fall back to the same
        siglum/shelfmark tiebreakers the other orderings use. The tiebreakers
        do not flip with the sort direction, so ties stay alphabetical in both.
        """
        src_b = make_fake_source(
            number_of_chants=7,
            holding_institution=make_fake_institution(siglum="BB-Bb"),
        )
        src_a = make_fake_source(
            number_of_chants=7,
            holding_institution=make_fake_institution(siglum="AA-Aa"),
        )

        for sort_param in ["asc", "desc"]:
            with self.subTest(sort=sort_param):
                response = self.client.get(
                    reverse("source-list"),
                    {"order": "num_chants", "sort": sort_param},
                )
                result = list(response.context["sources"])
                self.assertEqual([src_a, src_b], result)

    def test_pagination(self):
        paginate_by = SourceListView.paginate_by
        full_pages = 2
        for _ in range(paginate_by * full_pages):
            make_fake_source(published=True)

        for page_num in range(1, full_pages + 1):
            response = self.client.get(reverse("source-list"), {"page": page_num})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["is_paginated"])
            self.assertEqual(len(response.context["sources"]), paginate_by)

        random.seed(0)
        overflow = random.randint(1, paginate_by - 1)
        for _ in range(overflow):
            make_fake_source(published=True)

        response = self.client.get(reverse("source-list"), {"page": full_pages + 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["sources"]), overflow)

        response = self.client.get(reverse("source-list"), {"page": "last"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["sources"]), overflow)

        for invalid_page in [-1, 0, "lst", full_pages + 2]:
            response = self.client.get(reverse("source-list"), {"page": invalid_page})
            self.assertEqual(response.status_code, 404)


class SourceAddImageLinksViewTest(CustomAccessTestMixin, TestCase):
    source: Source
    default_user = "superuser"

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.source = make_fake_source(published=True)
        for folio in ["001r", "001v", "003", "004A"]:
            make_fake_chant(source=cls.source, folio=folio, image_link=None)
        # Make a second chant for one of the folios, with an existing image link.
        # We'll update this image_link in the process.
        make_fake_chant(
            source=cls.source, folio="001v", image_link="https://i-already-exist.com"
        )
        # Make a final chant for a different folio with an existing image link. We
        # won't update this image_link in the process.
        make_fake_chant(
            source=cls.source, folio="004B", image_link="https://i-already-exist.com/2"
        )

    def test_permissions(self) -> None:
        self.run_request_permissions_test(
            reverse("source-add-image-links", args=[self.source.id]),
            get_allowed_users=["superuser"],
            post_allowed_users=["superuser"],
            test_name="Any source",
        )

    @staticmethod
    def image_link_data(rows: list[list[str]]) -> dict[str, str]:
        """
        Build the POST data the page sends: the previewed rows as one field.
        """
        return {"image_links": json.dumps(rows)}

    def post_image_links(
        self, rows: list[list[str]], source: Optional[Source] = None
    ) -> HttpResponse:
        return self.client.post(
            reverse("source-add-image-links", args=[(source or self.source).id]),
            self.image_link_data(rows),
        )

    def test_form(self) -> None:
        with self.subTest("Test form fields"):
            response = self.client.get(
                reverse("source-add-image-links", args=[self.source.id])
            )
            self.assertEqual(response.status_code, 200)
            self.assertTemplateUsed(response, "source_add_image_links.html")
            form = response.context["form"]
            self.assertListEqual(list(form.fields.keys()), ["image_links"])
            # The page lists the folios for its CSV preview to read, rather
            # than carrying one form field per folio.
            self.assertListEqual(
                response.context["source_folios"],
                ["001r", "001v", "003", "004A", "004B"],
            )
        with self.subTest("Test form submission"):
            response = self.post_image_links(
                [
                    ["001r", "https://example.com/001r"],
                    ["001v", "https://example.com/001v"],
                    ["004A", "https://example.com/004A"],
                ]
            )
            self.assertRedirects(
                response,
                reverse("source-detail", args=[self.source.id]),
                status_code=302,
                target_status_code=200,
            )
        with self.subTest("Test saved data"):
            chants_001r = Chant.objects.filter(source=self.source, folio="001r").all()
            self.assertEqual(len(chants_001r), 1)
            self.assertEqual(chants_001r[0].image_link, "https://example.com/001r")
            chants_001v = Chant.objects.filter(source=self.source, folio="001v").all()
            self.assertEqual(len(chants_001v), 2)
            for chant in chants_001v:
                self.assertEqual(chant.image_link, "https://example.com/001v")
            chants_003 = Chant.objects.filter(source=self.source, folio="003").all()
            self.assertEqual(len(chants_003), 1)
            self.assertIsNone(chants_003[0].image_link)
            chants_004B = Chant.objects.filter(source=self.source, folio="004B").all()
            self.assertEqual(len(chants_004B), 1)
            self.assertEqual(chants_004B[0].image_link, "https://i-already-exist.com/2")

    def test_blank_links_keep_the_stored_value(self) -> None:
        response = self.post_image_links(
            [
                ["001r", "https://example.com/001r"],
                ["004B", ""],
            ]
        )
        self.assertEqual(response.status_code, 302)
        chant_004B = Chant.objects.get(source=self.source, folio="004B")
        self.assertEqual(chant_004B.image_link, "https://i-already-exist.com/2")

    def test_preview_receives_the_server_import_limits(self) -> None:
        for byte_limit, expected_limit in (
            (8192, 8192),
            (2621440, 1048576),
            (None, 1048576),
        ):
            with self.subTest(byte_limit=byte_limit), self.settings(
                DATA_UPLOAD_MAX_MEMORY_SIZE=byte_limit
            ):
                response = self.client.get(
                    reverse("source-add-image-links", args=[self.source.id])
                )
                match = re.search(
                    r'<script id="imageLinkImportLimits" type="application/json">(.*?)</script>',
                    response.content.decode(),
                )
                self.assertIsNotNone(match)
                self.assertEqual(
                    json.loads(match.group(1)),
                    {"maxRows": MAX_IMAGE_LINK_ROWS, "maxRequestBytes": expected_limit},
                )

    @override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=2621440)
    def test_urlencoded_request_size_can_bind_before_the_row_limit(self) -> None:
        """Reserved URL characters expand in the browser's form encoding."""
        prefix = "https://example.com/"
        for suffix, expected_status in (("a", 302), ("/", 400)):
            with self.subTest(suffix=suffix):
                link = prefix + suffix * (200 - len(prefix))
                rows = [["001r", link]] * MAX_IMAGE_LINK_ROWS
                payload = urlencode(
                    {
                        "csrfmiddlewaretoken": "a" * 64,
                        "image_links": json.dumps(rows, separators=(",", ":")),
                    }
                )
                self.assertEqual(
                    len(payload) > settings.DATA_UPLOAD_MAX_MEMORY_SIZE,
                    expected_status == 400,
                )
                before = dict(self.source.chant_set.values_list("pk", "image_link"))
                response = self.client.post(
                    reverse("source-add-image-links", args=[self.source.id]),
                    payload,
                    content_type="application/x-www-form-urlencoded",
                )
                self.assertEqual(response.status_code, expected_status)
                if expected_status == 302:
                    self.assertEqual(
                        self.source.chant_set.get(folio="001r").image_link, link
                    )
                else:
                    self.assertEqual(
                        dict(self.source.chant_set.values_list("pk", "image_link")),
                        before,
                    )

    def test_two_folios_can_share_one_image(self) -> None:
        """A photograph of an opening gives both its folios the same link."""
        shared = "https://example.com/opening-1v-2r.jpg"
        response = self.post_image_links([["001r", shared], ["001v", shared]])
        self.assertEqual(response.status_code, 302)
        for folio in ("001r", "001v"):
            for chant in Chant.objects.filter(source=self.source, folio=folio):
                self.assertEqual(chant.image_link, shared)

    def test_a_folio_listed_twice_keeps_the_last_row(self) -> None:
        self.post_image_links(
            [
                ["001r", "https://example.com/first"],
                ["001r", "https://example.com/second"],
            ]
        )
        chant = Chant.objects.get(source=self.source, folio="001r")
        self.assertEqual(chant.image_link, "https://example.com/second")

    def test_final_blank_overrides_an_earlier_link_without_clearing_the_database(
        self,
    ) -> None:
        response = self.post_image_links(
            [["004B", "https://example.com/earlier"], ["004B", ""]]
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            Chant.objects.get(source=self.source, folio="004B").image_link,
            "https://i-already-exist.com/2",
        )

    def test_only_the_final_link_for_a_folio_is_validated(self) -> None:
        for earlier in ("invalid earlier value", "javascript:alert(1)"):
            with self.subTest(earlier=earlier):
                response = self.post_image_links(
                    [["001r", earlier], ["001r", "https://example.com/final"]]
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(
                    Chant.objects.get(source=self.source, folio="001r").image_link,
                    "https://example.com/final",
                )

    def test_folios_of_other_sources_are_left_alone(self) -> None:
        """
        A row naming a folio this source does not have is reported and skipped.

        Another source's chant on a folio of the same name must not be touched.
        """
        other_source = make_fake_source(published=True)
        other_chant = make_fake_chant(
            source=other_source,
            folio="900r",
            image_link="https://untouched.example.com",
        )
        response = self.post_image_links(
            [
                ["001r", "https://example.com/001r"],
                ["900r", "https://example.com/900r"],
            ],
        )
        self.assertEqual(response.status_code, 302)
        other_chant.refresh_from_db()
        self.assertEqual(other_chant.image_link, "https://untouched.example.com")
        messages = [str(message) for message in get_messages(response.wsgi_request)]
        self.assertIn(
            "Image links saved for 1 folio. Skipped 1 row naming folios "
            "this source does not have.",
            messages,
        )

    def test_invalid_submissions_are_rejected_with_a_visible_error(self) -> None:
        stored = Chant.objects.get(source=self.source, folio="004B").image_link
        too_long = "https://example.com/" + "a" * 200
        cases: dict[str, tuple[dict[str, str], str]] = {
            "no file selected": ({}, "Select a CSV file"),
            "empty list": (
                self.image_link_data([]),
                "Select a CSV file",
            ),
            "not JSON": (
                {"image_links": "001r,https://example.com/001r"},
                "could not be read",
            ),
            "not a list of pairs": (
                {"image_links": json.dumps({"001r": "https://example.com/001r"})},
                "could not be read",
            ),
            "row of the wrong length": (
                {"image_links": json.dumps([["001r"]])},
                "could not be read",
            ),
            "row that is not text": (
                {"image_links": json.dumps([[1, 2]])},
                "could not be read",
            ),
            "null row": ({"image_links": "[null]"}, "could not be read"),
            "string row": ({"image_links": '["001r"]'}, "could not be read"),
            "object row": (
                {"image_links": '[{"folio": "001r"}]'},
                "could not be read",
            ),
            "null URL": ({"image_links": '[["001r", null]]'}, "could not be read"),
            "row with extra values": (
                {"image_links": '[["001r", "https://example.com/r", "note"]]'},
                "could not be read",
            ),
            "boolean JSON": ({"image_links": "true"}, "could not be read"),
            "number JSON": ({"image_links": "42"}, "could not be read"),
            "string JSON": ({"image_links": '"text"'}, "could not be read"),
            "not a URL": (
                self.image_link_data([["001r", "not a url"]]),
                "Fix the image links for these folios: 001r",
            ),
            # Chant.image_link is a 200-character column, so a longer link
            # would fail in the database rather than in the form.
            "URL too long for the column": (
                self.image_link_data([["001r", too_long]]),
                "Fix the image links for these folios: 001r",
            ),
            "no folio of this source": (
                self.image_link_data([["999v", "https://example.com/999v"]]),
                "None of the folios in the file belong to this source",
            ),
            "more rows than an import allows": (
                self.image_link_data(
                    [["001r", "https://example.com/001r"]] * (MAX_IMAGE_LINK_ROWS + 1)
                ),
                f"at most {MAX_IMAGE_LINK_ROWS} can be imported",
            ),
        }
        for name, (data, expected_error) in cases.items():
            with self.subTest(name):
                response = self.client.post(
                    reverse("source-add-image-links", args=[self.source.id]), data
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, expected_error)
                self.assertEqual(
                    Chant.objects.get(source=self.source, folio="004B").image_link,
                    stored,
                )
                self.assertIsNone(
                    Chant.objects.get(source=self.source, folio="003").image_link
                )

    def test_one_invalid_link_prevents_every_change_in_the_batch(self) -> None:
        before = dict(self.source.chant_set.values_list("pk", "image_link"))
        cases = (
            [["001r", "https://example.com/new"], ["004B", "not a URL"]],
            [["001r", "https://example.com/new"], ["001r", "not a URL"]],
        )
        for rows in cases:
            with self.subTest(rows=rows):
                response = self.post_image_links(rows)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Fix the image links for these folios")
                self.assertEqual(
                    dict(self.source.chant_set.values_list("pk", "image_link")),
                    before,
                )

    def test_failure_during_import_rolls_back_earlier_folios(self) -> None:
        """A later failure must not leave part of an image-link import applied."""
        before = dict(self.source.chant_set.values_list("pk", "image_link"))
        original_update = QuerySet.update

        def fail_on_second_link(queryset: QuerySet, **kwargs: str) -> int:
            if kwargs.get("image_link") == "https://example.com/fail":
                raise RuntimeError("simulated import failure")
            return original_update(queryset, **kwargs)

        with patch.object(QuerySet, "update", fail_on_second_link):
            with self.assertRaisesRegex(RuntimeError, "simulated import failure"):
                self.post_image_links(
                    [
                        ["001r", "https://example.com/first"],
                        ["004B", "https://example.com/fail"],
                    ]
                )
        self.assertEqual(
            dict(self.source.chant_set.values_list("pk", "image_link")), before
        )

    def test_another_source_with_the_same_folio_is_not_changed(self) -> None:
        other_chant = make_fake_chant(
            source=make_fake_source(published=True),
            folio="001r",
            image_link="https://example.com/untouched",
        )
        response = self.post_image_links([["001r", "https://example.com/new"]])
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.source.chant_set.get(folio="001r").image_link,
            "https://example.com/new",
        )
        other_chant.refresh_from_db()
        self.assertEqual(other_chant.image_link, "https://example.com/untouched")

    def test_import_preserves_nonstandard_folio_identifiers(self) -> None:
        folios = ["prexi2", "298x", "001R"]
        for folio in folios:
            make_fake_chant(source=self.source, folio=folio, image_link=None)
        rows = [[folio, f"https://example.com/{folio}"] for folio in folios]
        response = self.post_image_links(rows)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            dict(
                self.source.chant_set.filter(folio__in=folios).values_list(
                    "folio", "image_link"
                )
            ),
            dict(rows),
        )
        self.assertIsNone(self.source.chant_set.get(folio="001r").image_link)

    def test_normalized_urls_fit_the_database_column(self) -> None:
        prefix = "https://example.com/"
        cases = (
            ("http://example.com/r", "http://example.com/r"),
            ("ftp://example.com/r", "ftp://example.com/r"),
            ("ftps://example.com/r", "ftps://example.com/r"),
            ("https://münich.example/é.jpg", "https://münich.example/é.jpg"),
            ("https://[2001:db8::1]/r", "https://[2001:db8::1]/r"),
            (f"  {prefix}a b.jpg  ", f"{prefix}a%20b.jpg"),
            (f"{prefix}a%20b.jpg", f"{prefix}a%20b.jpg"),
            (prefix + "a" * (200 - len(prefix)), prefix + "a" * (200 - len(prefix))),
            (
                prefix + "a" * (196 - len(prefix)) + " b",
                prefix + "a" * (196 - len(prefix)) + "%20b",
            ),
        )
        for submitted, expected in cases:
            with self.subTest(url=submitted):
                response = self.post_image_links([["001r", submitted]])
                self.assertEqual(response.status_code, 302)
                self.assertEqual(
                    self.source.chant_set.get(folio="001r").image_link, expected
                )

    def test_invalid_url_boundaries_leave_existing_links_unchanged(self) -> None:
        prefix = "https://example.com/"
        before = dict(self.source.chant_set.values_list("pk", "image_link"))
        for url in (
            prefix + "a" * (201 - len(prefix)),
            prefix + "a" * (198 - len(prefix)) + " b",
            "javascript:alert(1)",
            "data:text/html,hello",
            "file:///tmp/image.jpg",
            prefix + "a\x00b",
            prefix + "caf\ufffd.jpg",
            prefix + "a\nb",
            prefix + "a\rb",
            prefix + "a\tb",
        ):
            with self.subTest(url=url):
                response = self.post_image_links([["004B", url]])
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Fix the image links for these folios")
                self.assertEqual(
                    dict(self.source.chant_set.values_list("pk", "image_link")),
                    before,
                )

    def test_exactly_the_maximum_number_of_rows_can_be_imported(self) -> None:
        rows = [["001r", "https://example.com/earlier"]] * (MAX_IMAGE_LINK_ROWS - 1)
        rows.append(["001r", "https://example.com/final"])
        response = self.post_image_links(rows)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.source.chant_set.get(folio="001r").image_link,
            "https://example.com/final",
        )

    def test_many_invalid_links_produce_a_bounded_visible_error(self) -> None:
        folios = [f"{number:03d}r" for number in range(100, 112)]
        for folio in folios:
            make_fake_chant(source=self.source, folio=folio, image_link=None)
        before = dict(self.source.chant_set.values_list("pk", "image_link"))
        response = self.post_image_links([[folio, "not a URL"] for folio in folios])
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "and 2 more")
        error = " ".join(response.context["form"].errors["image_links"])
        for folio in folios[:10]:
            self.assertIn(folio, error)
        for folio in folios[10:]:
            self.assertNotIn(folio, error)
        self.assertEqual(
            dict(self.source.chant_set.values_list("pk", "image_link")), before
        )


class SourceAddImageLinksLargeSourceTest(CustomAccessTestMixin, TestCase):
    """
    Importing a mapping for a source with more folios than a request has fields.

    Tours 149 (source 123640) has 1044 folios. One form field per folio put the
    request over ``DATA_UPLOAD_MAX_NUMBER_FIELDS`` — 1010 — and Django rejected
    the whole submission with HTTP 400 before form validation.
    """

    source: Source
    folios: list[str]
    default_user = "superuser"

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.source = make_fake_source(published=True)
        cls.folios = [
            f"{leaf:03d}{side}" for leaf in range(1, 551) for side in ("r", "v")
        ]
        Chant.objects.bulk_create(
            Chant(source=cls.source, folio=folio, c_sequence=1) for folio in cls.folios
        )

    def test_a_folio_per_field_would_exceed_the_request_limit(self) -> None:
        """
        Sending one field per folio still fails, which is why the page does not.

        Django counts the fields while parsing the request body, so the whole
        submission is rejected before form validation.
        """
        self.assertGreater(len(self.folios), settings.DATA_UPLOAD_MAX_NUMBER_FIELDS)
        response = self.client.post(
            reverse("source-add-image-links", args=[self.source.id]),
            {folio: f"https://example.com/{folio}.jpg" for folio in self.folios},
        )
        self.assertEqual(response.status_code, 400)

    def test_the_whole_mapping_is_imported(self) -> None:
        rows = [[folio, f"https://example.com/{folio}.jpg"] for folio in self.folios]
        response = self.client.post(
            reverse("source-add-image-links", args=[self.source.id]),
            {"image_links": json.dumps(rows)},
        )
        self.assertRedirects(
            response,
            reverse("source-detail", args=[self.source.id]),
            status_code=302,
            target_status_code=200,
        )
        saved = dict(
            Chant.objects.filter(source=self.source).values_list("folio", "image_link")
        )
        self.assertEqual(saved, dict(rows))


class SourceDeleteViewTest(CustomAccessTestMixin, TestCase):
    source: Source

    def test_permissions(self) -> None:
        unassigned_source = make_fake_source()
        with self.subTest("Test anonymous user"):
            resp = self.client.get(
                reverse("source-delete", args=[unassigned_source.id])
            )
            self.assertEqual(resp.status_code, 302)
            resp = self.client.post(
                reverse("source-delete", args=[unassigned_source.id])
            )
            self.assertEqual(resp.status_code, 302)
            unassigned_source.refresh_from_db()
        with self.subTest("Test unassigned source"):
            for user_type in ["user", "editor", "global viewer"]:
                self.client.force_login(self.users[user_type])
                resp = self.client.get(
                    reverse("source-delete", args=[unassigned_source.id])
                )
                self.assertEqual(resp.status_code, 403)
                resp = self.client.post(
                    reverse("source-delete", args=[unassigned_source.id])
                )
                self.assertEqual(resp.status_code, 403)
                unassigned_source.refresh_from_db()
            self.client.force_login(self.users["superuser"])
            resp = self.client.get(
                reverse("source-delete", args=[unassigned_source.id])
            )
            self.assertEqual(resp.status_code, 200)
            resp = self.client.post(
                reverse("source-delete", args=[unassigned_source.id])
            )
            self.assertEqual(resp.status_code, 302)
            self.assertRaises(ObjectDoesNotExist, unassigned_source.refresh_from_db)
        with self.subTest("Test assigned source"):
            editor_assigned_source = make_fake_source(
                current_editors=[self.users["editor"]]
            )
            user_assigned_source = make_fake_source(
                current_editors=[self.users["user"]]
            )
            # Test that a user can delete neither source
            self.client.force_login(self.users["user"])
            resp = self.client.get(
                reverse("source-delete", args=[editor_assigned_source.id])
            )
            self.assertEqual(resp.status_code, 403)
            resp = self.client.post(
                reverse("source-delete", args=[editor_assigned_source.id])
            )
            self.assertEqual(resp.status_code, 403)
            editor_assigned_source.refresh_from_db()
            resp = self.client.get(
                reverse("source-delete", args=[user_assigned_source.id])
            )
            self.assertEqual(resp.status_code, 403)
            resp = self.client.post(
                reverse("source-delete", args=[user_assigned_source.id])
            )
            self.assertEqual(resp.status_code, 403)
            user_assigned_source.refresh_from_db()
            # Test that an editor can delete their own source only
            self.client.force_login(self.users["editor"])
            resp = self.client.get(
                reverse("source-delete", args=[editor_assigned_source.id])
            )
            self.assertEqual(resp.status_code, 200)
            resp = self.client.post(
                reverse("source-delete", args=[editor_assigned_source.id])
            )
            self.assertEqual(resp.status_code, 302)
            self.assertRaises(
                ObjectDoesNotExist, editor_assigned_source.refresh_from_db
            )
            resp = self.client.get(
                reverse("source-delete", args=[user_assigned_source.id])
            )
            self.assertEqual(resp.status_code, 403)
            resp = self.client.post(
                reverse("source-delete", args=[user_assigned_source.id])
            )
            self.assertEqual(resp.status_code, 403)
            user_assigned_source.refresh_from_db()
