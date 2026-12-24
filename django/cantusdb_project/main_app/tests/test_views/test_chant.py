"""
Test views in views/chant.py
"""

from unittest.mock import patch
import random
from typing import ClassVar, Dict
import urllib.parse
from datetime import timedelta

from django.conf import settings
from django.contrib.messages import constants as message_constants
from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from faker import Faker
from bs4 import BeautifulSoup

from main_app.tests.make_fakes import (
    make_fake_chant,
    make_fake_sequence,
    make_fake_source,
    make_fake_segment,
    make_fake_user,
    make_fake_volpiano,
    make_fake_service,
    make_fake_genre,
    make_fake_feast,
    make_fake_institution,
    make_random_string,
    get_random_search_term,
)
from main_app.tests.test_functions import mock_requests_get
from main_app.tests.mixins import CustomAccessTestMixin
from main_app.forms import ChantEditSyllabificationForm
from main_app.models import Chant, Source, Feast, Service, Differentia, Sequence
from main_app.forms import MAX_CHECKED_TEXT_LENGTH, find_chant_text_problems
from main_app.views.chant import (
    get_feast_selector_options,
    ChantSearchView,
    ChantSearchMSView,
)

# Create a Faker instance with locale set to Latin
faker = Faker("la")


class ChantPermissionsTestCase(CustomAccessTestMixin, TestCase):
    chants: Dict[str, Chant]

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        fake_cantus_id = faker.numerify("######")
        published_source = make_fake_source(published=True)
        published_chant = make_fake_chant(
            source=published_source, cantus_id=fake_cantus_id
        )
        editor_assigned_source = make_fake_source(
            published=False, current_editors=[cls.users["editor"]]
        )
        editor_assigned_chant = make_fake_chant(
            source=editor_assigned_source, cantus_id=fake_cantus_id
        )
        user_assigned_source = make_fake_source(
            published=False, current_editors=[cls.users["user"]]
        )
        user_assigned_chant = make_fake_chant(
            source=user_assigned_source, cantus_id=fake_cantus_id
        )
        unassigned_source = make_fake_source(published=False)
        unassigned_chant = make_fake_chant(
            source=unassigned_source, cantus_id=fake_cantus_id
        )
        cls.chants = {
            "published_chant": published_chant,
            "editor_assigned_chant": editor_assigned_chant,
            "user_assigned_chant": user_assigned_chant,
            "unassigned_chant": unassigned_chant,
        }


class ChantDetailViewTest(ChantPermissionsTestCase):

    def test_url_and_templates(self) -> None:
        chant = make_fake_chant()
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "base.html")
        self.assertTemplateUsed(response, "chant_detail.html")

    def test_sidebar_bolds_only_the_current_chant(self) -> None:
        # #2233: another chant on the folio has the same sequence number
        source = make_fake_source(published=True)
        current = make_fake_chant(source=source, folio="063r", c_sequence=3)
        twin = make_fake_chant(
            source=source, folio="063r", c_sequence=3, feast=current.feast
        )
        # the incipit is derived on save, so set it afterwards
        Chant.objects.filter(pk=current.pk).update(incipit="Domine exaudi")
        Chant.objects.filter(pk=twin.pk).update(incipit="Miserere mihi")
        response = self.client.get(reverse("chant-detail", args=[current.id]))
        self.assertContains(response, "<b>Domine exaudi</b>", html=True)
        self.assertContains(response, "Miserere mihi")
        self.assertNotContains(response, "<b>Miserere mihi</b>", html=True)

    def test_sidebar_shows_no_contributor_for_a_published_source(self) -> None:
        # #1687
        source = make_fake_source(published=True)
        Source.objects.filter(pk=source.pk).update(created_by=make_fake_user())
        chant = make_fake_chant(source=source)
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        self.assertNotContains(response, "Contributor:")

    def test_context_folios(self) -> None:
        # create a source and several chants in it
        source = make_fake_source()
        chant = make_fake_chant(source=source, folio="001r")
        make_fake_chant(source=source, folio="001r")
        make_fake_chant(source=source, folio="001v")
        make_fake_chant(source=source, folio="001v")
        make_fake_chant(source=source, folio="002r")
        make_fake_chant(source=source, folio="002v")
        # request the page
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        # the element in "folios" should be unique and ordered in this way
        folios = response.context["folios"]
        self.assertEqual(list(folios), ["001r", "001v", "002r", "002v"])

    def test_context_previous_and_next_folio(self) -> None:
        # create a source and several chants in it
        source = make_fake_source()
        # three folios: 001r, 001v, 002r
        chant_without_previous_folio = make_fake_chant(source=source, folio="001r")
        chant_with_previous_and_next_folio = make_fake_chant(
            source=source, folio="001v"
        )
        chant_without_next_folio = make_fake_chant(source=source, folio="002v")
        # request the page and check the context variables
        # for the chant on 001r, there is no previous folio, and the next folio should be 001v
        response = self.client.get(
            reverse("chant-detail", args=[chant_without_previous_folio.id])
        )
        self.assertIsNone(response.context["previous_folio"])
        self.assertEqual(response.context["next_folio"], "001v")

        # for the chant on 001v, previous folio should be 001r, and next folio should be 002v
        response = self.client.get(
            reverse("chant-detail", args=[chant_with_previous_and_next_folio.id])
        )
        self.assertEqual(response.context["previous_folio"], "001r")
        self.assertEqual(response.context["next_folio"], "002v")

        # for the chant on 002v, there is no next folio, and the previous folio should be 001v
        response = self.client.get(
            reverse("chant-detail", args=[chant_without_next_folio.id])
        )
        self.assertEqual(response.context["previous_folio"], "001v")
        self.assertIsNone(response.context["next_folio"])

    def test_permissions(self) -> None:
        self.run_request_permissions_test(
            url=reverse("chant-detail", args=[self.chants["published_chant"].id]),
            get_allowed_users=[
                "superuser",
                "anonymous user",
                "global viewer",
                "editor",
                "user",
            ],
            post_allowed_users=[],
            test_name="Published chant",
        )
        self.run_request_permissions_test(
            url=reverse("chant-detail", args=[self.chants["editor_assigned_chant"].id]),
            get_allowed_users=["superuser", "global viewer", "editor"],
            post_allowed_users=[],
            test_name="Editor assigned chant",
        )
        self.run_request_permissions_test(
            url=reverse("chant-detail", args=[self.chants["user_assigned_chant"].id]),
            get_allowed_users=["superuser", "global viewer", "user"],
            post_allowed_users=[],
            test_name="User assigned chant",
        )
        self.run_request_permissions_test(
            url=reverse("chant-detail", args=[self.chants["unassigned_chant"].id]),
            get_allowed_users=["superuser", "global viewer"],
            post_allowed_users=[],
            test_name="Unassigned chant",
        )

    def test_chant_create_link_visibility(self) -> None:
        cases = [
            ("user", "user_assigned_chant", True),
            ("editor", "editor_assigned_chant", True),
            ("superuser", "unassigned_chant", True),
            ("anonymous user", "published_chant", False),
            ("user", "published_chant", False),
            ("editor", "published_chant", False),
            ("global viewer", "published_chant", False),
        ]
        for user_key, chant_key, visible in cases:
            with self.subTest(user=user_key, chant=chant_key):
                self.client.logout()
                if user_key != "anonymous user":
                    self.client.force_login(self.users[user_key])
                chant = self.chants[chant_key]
                create_url = reverse("chant-create", args=[chant.source_id])
                response = self.client.get(reverse("chant-detail", args=[chant.id]))

                if visible:
                    self.assertContains(
                        response,
                        f'<a href="{create_url}">Add new chant</a>',
                        count=1,
                        html=True,
                    )
                else:
                    self.assertNotContains(response, "Add new chant")
                    self.assertNotContains(response, f'href="{create_url}"')

    def test_chant_edit_link(self) -> None:
        source = make_fake_source()
        chant = make_fake_chant(source=source, folio="001r")

        self.client.force_login(self.users["superuser"])

        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        expected_url_fragment = (
            f"edit-chants/{source.id}?pk={chant.id}&folio={chant.folio}"
        )

        self.assertIn(expected_url_fragment, str(response.content))

    def test_chant_with_volpiano_with_no_fulltext(self) -> None:
        # in the past, a Chant Detail page will error rather than loading
        # properly when the chant has volpiano but no fulltext
        source = make_fake_source()
        chant = make_fake_chant(
            source=source,
            volpiano="1---c--g--e---e---d---c---c---f---e---e--d---d---c",
            manuscript_full_text=None,
            manuscript_full_text_std_spelling=None,
        )

        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        self.assertEqual(response.status_code, 200)

    def test_chant_with_volpiano_with_no_incipit(self) -> None:
        # in the past, a Chant Detail page will error rather than loading properly
        # when the chant has volpiano but no fulltext/incipit
        source = make_fake_source()
        chant = make_fake_chant(
            source=source,
            volpiano="1---g---a---g--a---g---e---c--e---|---f---g--f--g---f--d---9--d",
        )
        chant.manuscript_full_text = None
        chant.manuscript_full_text_std_spelling = None
        chant.incipit = None
        chant.save()
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        self.assertEqual(response.status_code, 200)

    def test_json_response(self) -> None:
        chant = make_fake_chant()
        response = self.client.get(
            reverse("chant-detail", args=[chant.id]), HTTP_ACCEPT="application/json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        resp_chant = response.json()["chant"]
        self.assertEqual(resp_chant["id"], chant.id)
        self.assertEqual(resp_chant["manuscript_full_text"], chant.manuscript_full_text)

    def test_notation_not_displayed(self) -> None:
        # The notation field is hidden from the sidebar for now (#2307).
        source = make_fake_source()
        chant = make_fake_chant(source=source)
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertNotIn("Notation:", html)

    def test_notation_not_displayed_bower(self) -> None:
        bower_segment = make_fake_segment(
            id=settings.BOWER_SEGMENT_ID, name="Bower Sequence Database"
        )
        source = make_fake_source(segment=[bower_segment])
        chant = make_fake_chant(source=source)
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertNotIn("Notation (Bower):", html)


class MelodyWithTextRenderingTest(TestCase):
    def test_missing_music_wraps_without_changing_text_or_melody(self) -> None:
        user = make_fake_user()
        source = make_fake_source(current_editors=[user])
        text = "Oremus. {Fidelium deus omnium conditor et redemptor} Amen"
        chant = make_fake_chant(
            source=source,
            folio="001r",
            manuscript_full_text=text,
            manuscript_full_text_std_spelling=text,
            manuscript_syllabized_full_text=None,
            volpiano="1---k--jk--k---6------6---k--k---4",
        )
        self.client.force_login(user)
        urls = [
            reverse("chant-detail", args=[chant.pk]),
            reverse("source-edit-chants", args=[source.pk]) + f"?pk={chant.pk}",
            reverse("source-edit-syllabification", args=[chant.pk]),
        ]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                alignment = response.context["syllabized_text_with_melody"]
                soup = BeautifulSoup(response.content, "html.parser")
                syllables = soup.select("pre")
                texts = [syllable.get_text() for syllable in syllables]
                melodies = [
                    syllable.parent.find_previous_sibling("div").get_text()
                    for syllable in syllables
                ]
                self.assertIn("{Fidelium ", texts)
                self.assertIn("deus ", texts)
                self.assertIn("redemptor}", texts)
                self.assertEqual("".join(texts), "".join(t for t, _ in alignment))
                self.assertEqual("".join(melodies), "".join(m for _, m in alignment))


class ChantAttributionFooterTest(CustomAccessTestMixin, TestCase):
    """
    Tests for the "Record contributed by" / "Last modified by" lines on the
    chant detail page. These are visible to anyone, for any chant, as long
    as the corresponding field is set. See issue #2056.
    """

    CREATED_BY_LABEL = "Record contributed by"
    MODIFIED_BY_LABEL = "Last modified by"
    CREATOR_NAME = "Linda Pearse"
    EDITOR_NAME = "Debra Lacoste"

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        creator = make_fake_user()
        creator.full_name = cls.CREATOR_NAME
        creator.save()
        editor = make_fake_user()
        editor.full_name = cls.EDITOR_NAME
        editor.save()
        source = make_fake_source(published=True)
        cls.chant_with_attribution = make_fake_chant(
            source=source, created_by=creator, last_updated_by=editor
        )
        cls.chant_without_attribution = make_fake_chant(source=source)

        admin = make_fake_user()
        admin.full_name = "Cantus Database Administrator"
        admin.save()
        cls.chant_with_generic_admin = make_fake_chant(
            source=source, created_by=admin, last_updated_by=admin
        )

    def assert_field_visibility(self, chant, user_keys, visible) -> None:
        for user_key in user_keys:
            with self.subTest(user=user_key):
                self.client.logout()
                if user_key != "anonymous user":
                    self.client.force_login(self.users[user_key])
                response = self.client.get(reverse("chant-detail", args=[chant.id]))
                self.assertEqual(response.status_code, 200)
                if visible:
                    self.assertContains(response, self.CREATED_BY_LABEL)
                    self.assertContains(response, self.CREATOR_NAME)
                    self.assertContains(response, self.MODIFIED_BY_LABEL)
                    self.assertContains(response, self.EDITOR_NAME)
                else:
                    self.assertNotContains(response, self.CREATED_BY_LABEL)
                    self.assertNotContains(response, self.MODIFIED_BY_LABEL)

    def test_field_visible_to_everyone(self) -> None:
        self.assert_field_visibility(
            self.chant_with_attribution,
            ["superuser", "editor", "user", "global viewer", "anonymous user"],
            visible=True,
        )

    def test_field_hidden_when_attribution_missing(self) -> None:
        self.assert_field_visibility(
            self.chant_without_attribution,
            ["superuser", "anonymous user"],
            visible=False,
        )

    def test_field_hidden_when_attributed_to_generic_admin(self) -> None:
        self.assert_field_visibility(
            self.chant_with_generic_admin,
            ["superuser", "anonymous user"],
            visible=False,
        )


class SourceEditChantsViewTest(ChantPermissionsTestCase):
    default_user = "superuser"

    def test_permissions(self) -> None:
        self.run_request_permissions_test(
            url=reverse(
                "source-edit-chants", args=[self.chants["published_chant"].source.id]
            ),
            get_allowed_users=["superuser"],
            post_allowed_users=["superuser"],
            test_name="Published chant",
        )
        self.run_request_permissions_test(
            url=reverse(
                "source-edit-chants",
                args=[self.chants["editor_assigned_chant"].source.id],
            ),
            get_allowed_users=["superuser", "editor"],
            post_allowed_users=["superuser", "editor"],
            test_name="Editor assigned chant",
        )
        self.run_request_permissions_test(
            url=reverse(
                "source-edit-chants",
                args=[self.chants["user_assigned_chant"].source.id],
            ),
            get_allowed_users=["superuser", "user"],
            post_allowed_users=["superuser", "user"],
            test_name="User assigned chant",
        )
        self.run_request_permissions_test(
            url=reverse(
                "source-edit-chants", args=[self.chants["unassigned_chant"].source.id]
            ),
            get_allowed_users=["superuser"],
            post_allowed_users=["superuser"],
            test_name="Unassigned chant",
        )

    def test_url_and_templates(self):
        source1 = make_fake_source()

        # must specify folio, or SourceEditChantsView.get_queryset will fail when it tries to default to displaying the first folio
        make_fake_chant(source=source1, folio="001r")

        with patch("requests.get", mock_requests_get):
            response = self.client.get(reverse("source-edit-chants", args=[source1.id]))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "chant_edit.html")
        response = self.client.get(
            reverse("source-edit-chants", args=[source1.id + 100])
        )
        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, "404.html")

        # trying to access chant-edit with a source that has no chant should return 200
        source2 = make_fake_source()
        with patch("requests.get", mock_requests_get):
            response = self.client.get(reverse("source-edit-chants", args=[source2.id]))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "chant_edit.html")

    def test_sidebar_bolds_the_chant_being_edited(self):
        # #567: as on the chant page, the edited chant is bold in Source navigation.
        source = make_fake_source()
        feast = make_fake_feast()
        edited = make_fake_chant(source=source, folio="001r", c_sequence=1, feast=feast)
        other = make_fake_chant(source=source, folio="001r", c_sequence=2, feast=feast)
        Chant.objects.filter(pk=edited.pk).update(incipit="Edited incipit")
        Chant.objects.filter(pk=other.pk).update(incipit="Other incipit")
        url = reverse("source-edit-chants", args=[source.id])
        for params in ({"folio": "001r"}, {"feast": feast.id}):
            with self.subTest(**params):
                with patch("requests.get", mock_requests_get):
                    response = self.client.get(url, {"pk": edited.pk, **params})
                self.assertContains(response, "<b>Edited incipit</b>", html=True)
                self.assertNotContains(response, "<b>Other incipit</b>", html=True)
                self.assertContains(response, "Other incipit")

    def test_update_chant(self):
        source = make_fake_source()
        chant = make_fake_chant(
            source=source, manuscript_full_text_std_spelling="initial"
        )
        response = self.client.get(
            reverse("source-edit-chants", args=[source.id]), {"pk": chant.id}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "chant_edit.html")

        folio = chant.folio
        c_sequence = chant.c_sequence
        response = self.client.post(
            reverse("source-edit-chants", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "test",
                "pk": chant.id,
                "folio": folio,
                "c_sequence": c_sequence,
            },
        )
        self.assertEqual(response.status_code, 302)
        # Check that after the edit, the user is redirected to the source-edit-chants page
        self.assertRedirects(response, reverse("source-edit-chants", args=[source.id]))
        chant.refresh_from_db()
        self.assertEqual(chant.manuscript_full_text_std_spelling, "test")

    def _save(self, chant, **extra):
        return self.client.post(
            reverse("source-edit-chants", args=[chant.source.id]),
            {
                "manuscript_full_text_std_spelling": "test",
                "pk": chant.pk,
                "folio": chant.folio,
                "c_sequence": chant.c_sequence,
                **extra,
            },
        )

    def test_save_and_next_opens_the_next_chant_on_the_folio(self):
        # #103
        source = make_fake_source()
        first = make_fake_chant(source=source, folio="001r", c_sequence=1)
        second = make_fake_chant(source=source, folio="001r", c_sequence=2)
        response = self._save(first, save_and_next="1")
        self.assertRedirects(
            response,
            reverse("source-edit-chants", args=[source.id])
            + f"?pk={second.pk}&folio=001r",
            fetch_redirect_response=False,
        )
        first.refresh_from_db()
        self.assertEqual(first.manuscript_full_text_std_spelling, "test")

    def test_save_and_next_goes_through_chants_sharing_a_sequence(self):
        # a chant that shares its folio and sequence can be saved (#1781)
        source = make_fake_source()
        first = make_fake_chant(source=source, folio="001r", c_sequence=1)
        twin = make_fake_chant(source=source, folio="001r", c_sequence=1)
        after = make_fake_chant(source=source, folio="001r", c_sequence=2)
        for current, expected in [(first, twin), (twin, after)]:
            with self.subTest(current=current.pk):
                response = self._save(current, save_and_next="1")
                self.assertRedirects(
                    response,
                    reverse("source-edit-chants", args=[source.id])
                    + f"?pk={expected.pk}&folio=001r",
                    fetch_redirect_response=False,
                )

    def test_save_and_next_moves_on_to_the_next_folio(self):
        source = make_fake_source()
        last_on_folio = make_fake_chant(source=source, folio="001v", c_sequence=5)
        # folio names that the old "001v -> 002r" guess would miss
        next_folio = make_fake_chant(source=source, folio="001w", c_sequence=1)
        make_fake_chant(source=source, folio="002r", c_sequence=1)
        response = self._save(last_on_folio, save_and_next="1")
        self.assertRedirects(
            response,
            reverse("source-edit-chants", args=[source.id])
            + f"?pk={next_folio.pk}&folio=001w",
            fetch_redirect_response=False,
        )

    def test_save_and_next_on_the_last_chant_stays_put(self):
        source = make_fake_source()
        last = make_fake_chant(source=source, folio="001r", c_sequence=1)
        response = self._save(last, save_and_next="1")
        self.assertRedirects(
            response,
            reverse("source-edit-chants", args=[source.id]),
            fetch_redirect_response=False,
        )
        messages = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertIn("This is the last chant in the source.", messages)

    def test_edit_page_offers_save_and_next(self):
        chant = make_fake_chant()
        with patch("requests.get", mock_requests_get):
            response = self.client.get(
                reverse("source-edit-chants", args=[chant.source.id]), {"pk": chant.pk}
            )
        self.assertContains(response, 'name="save_and_next"')

    def test_chant_sharing_its_folio_and_sequence_can_still_be_saved(self):
        # #1781: an old duplicate blocked every other edit to the chant
        source = make_fake_source()
        chant = make_fake_chant(source=source, folio="023v", c_sequence=1)
        twin = make_fake_chant(source=source, folio="023v", c_sequence=1)
        Chant.objects.filter(pk=twin.pk).update(incipit="Ave maria")
        response = self.client.post(
            reverse("source-edit-chants", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "new text",
                "pk": chant.id,
                "folio": "023v",
                "c_sequence": 1,
            },
            follow=True,
        )
        chant.refresh_from_db()
        self.assertEqual(chant.manuscript_full_text_std_spelling, "new text")
        self.assertContains(
            response,
            f"Folio 023v, sequence 1 is also used by chant {twin.id} (Ave maria).",
        )

    def test_a_sequence_that_is_not_a_number_is_an_error_not_a_crash(self):
        source = make_fake_source()
        chant = make_fake_chant(source=source, folio="023v", c_sequence=1)
        data = {"manuscript_full_text_std_spelling": "new text", "folio": "023v"}
        for url, extra in [
            (reverse("source-edit-chants", args=[source.id]), {"pk": chant.id}),
            (reverse("chant-create", args=[source.id]), {}),
        ]:
            with self.subTest(url=url):
                response = self.client.post(url, {**data, **extra, "c_sequence": "3a"})
                self.assertEqual(response.status_code, 200)
                self.assertFormError(
                    response.context["form"], "c_sequence", "Enter a whole number."
                )

    def test_changing_to_a_used_folio_and_sequence_names_that_chant(self):
        source = make_fake_source()
        chant = make_fake_chant(source=source, folio="023v", c_sequence=1)
        other = make_fake_chant(source=source, folio="023v", c_sequence=2)
        Chant.objects.filter(pk=other.pk).update(incipit="Ave maria")
        response = self.client.post(
            reverse("source-edit-chants", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "new text",
                "pk": chant.id,
                "folio": "023v",
                "c_sequence": 2,
            },
        )
        self.assertFormError(
            response.context["form"],
            None,
            f"Folio 023v, sequence 2 is already used by chant {other.id} (Ave maria).",
        )
        chant.refresh_from_db()
        self.assertEqual(chant.c_sequence, 1)

    def test_edit_gabc_and_preserve_it_after_segment_removal(self) -> None:
        segment = make_fake_segment(id=settings.CHINESE_CATHOLIC_PLAINCHANT_SEGMENT_ID)
        source = make_fake_source(segment=[segment])
        chant = make_fake_chant(source=source, gabc="(c4) A(f)men(g) (::)")
        url = reverse("source-edit-chants", args=[source.pk])
        self.assertContains(self.client.get(url, {"pk": chant.pk}), chant.gabc)
        data = {
            "pk": chant.pk,
            "folio": chant.folio,
            "c_sequence": chant.c_sequence,
            "manuscript_full_text_std_spelling": "Amen",
            "gabc": "(c4) A(h)men(g) (::)",
        }
        self.assertEqual(self.client.post(url, data).status_code, 302)
        chant.refresh_from_db()
        self.assertEqual(chant.gabc, data["gabc"])
        detail = self.client.get(reverse("chant-detail", args=[chant.pk]))
        self.assertNotContains(detail, chant.gabc)

        source.segment_m2m.remove(segment)
        self.assertNotContains(self.client.get(url, {"pk": chant.pk}), 'name="gabc"')
        self.assertEqual(self.client.post(url, {**data, "gabc": ""}).status_code, 302)
        chant.refresh_from_db()
        self.assertEqual(chant.gabc, data["gabc"])

        source.segment_m2m.add(segment)
        # An editor may still have the form from before the segment was re-added.
        old_form = {key: value for key, value in data.items() if key != "gabc"}
        self.assertEqual(self.client.post(url, old_form).status_code, 302)
        chant.refresh_from_db()
        self.assertEqual(chant.gabc, data["gabc"])

        self.assertEqual(self.client.post(url, {**data, "gabc": ""}).status_code, 302)
        chant.refresh_from_db()
        self.assertIsNone(chant.gabc)

    def test_update_chant_returns_to_edited_chant_row(self):
        # When editing from the browse-chants list (ref=chant-list), the user is
        # returned to the edited chant's row via a URL fragment so they keep their
        # place in the long list (#1433).
        source = make_fake_source()
        chant = make_fake_chant(
            source=source, manuscript_full_text_std_spelling="initial"
        )
        referrer = reverse("browse-chants", args=[source.id])
        response = self.client.post(
            reverse("source-edit-chants", args=[source.id]) + "?ref=chant-list",
            {
                "manuscript_full_text_std_spelling": "test",
                "pk": chant.id,
                "folio": chant.folio,
                "c_sequence": chant.c_sequence,
                "referrer": referrer,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, f"{referrer}#chant-{chant.id}")

    def test_update_chant_ignores_off_site_referrer(self):
        # `referrer` is a client-supplied form field, so an off-site value must
        # never become the redirect target (open redirect).
        source = make_fake_source()
        chant = make_fake_chant(
            source=source, manuscript_full_text_std_spelling="initial"
        )
        edit_url = reverse("source-edit-chants", args=[source.id])
        response = self.client.post(
            edit_url + "?ref=chant-list",
            {
                "manuscript_full_text_std_spelling": "test",
                "pk": chant.id,
                "folio": chant.folio,
                "c_sequence": chant.c_sequence,
                "referrer": "https://evil.example.com/phish",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("evil.example.com", response.url)
        # Falls back to staying on the edit page.
        self.assertEqual(response.url, f"{edit_url}?ref=chant-list")
        # The edit itself still went through.
        chant.refresh_from_db()
        self.assertEqual(chant.manuscript_full_text_std_spelling, "test")

    def test_update_chant_without_referrer_stays_on_edit_page(self):
        # The Referer header is optional, so `referrer` can arrive empty. That
        # must fall back to the edit page rather than redirect to nowhere.
        source = make_fake_source()
        chant = make_fake_chant(
            source=source, manuscript_full_text_std_spelling="initial"
        )
        edit_url = reverse("source-edit-chants", args=[source.id])
        response = self.client.post(
            edit_url + "?ref=chant-list",
            {
                "manuscript_full_text_std_spelling": "test",
                "pk": chant.id,
                "folio": chant.folio,
                "c_sequence": chant.c_sequence,
                "referrer": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, f"{edit_url}?ref=chant-list")

    def test_volpiano_signal(self):
        source = make_fake_source()
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="ut queant lactose",
            source=source,
            folio="001r",
            c_sequence=1,
        )
        self.client.post(
            reverse("source-edit-chants", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "ut queant lactose",
                "pk": chant_1.id,
                "folio": "001r",
                "c_sequence": "1",
                # liquescents, to be converted to lowercase
                #                    vv v v v v v v
                "volpiano": "9abcdefg)A-B1C2D3E4F5G67?. yiz",
                #                      ^ ^ ^ ^ ^ ^ ^^^^^^^^
                # clefs, accidentals, etc., to be deleted
            },
        )
        chant_1 = Chant.objects.get(
            manuscript_full_text_std_spelling="ut queant lactose"
        )
        self.assertEqual(chant_1.volpiano, "9abcdefg)A-B1C2D3E4F5G67?. yiz")
        self.assertEqual(chant_1.volpiano_notes, "9abcdefg9abcdefg")

        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="resonare foobaz",
            source=source,
            folio="001r",
            c_sequence=2,
        )
        expected_volpiano: str = "abacadaeafagahaja"
        expected_intervals: str = "1-12-23-34-45-56-67-78-8"
        self.client.post(
            reverse("source-edit-chants", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "resonare foobaz",
                "folio": "001r",
                "c_sequence": "2",
                "volpiano": "abacadaeafagahaja",
                "pk": chant_2.id,
            },
        )
        chant_2 = Chant.objects.get(manuscript_full_text_std_spelling="resonare foobaz")
        self.assertEqual(chant_2.volpiano, expected_volpiano)
        self.assertEqual(chant_2.volpiano_intervals, expected_intervals)

    def test_chant_with_volpiano_with_no_fulltext(self):
        # in the past, a Chant Edit page will error rather than loading properly when the chant has volpiano but no fulltext
        source = make_fake_source()
        chant = make_fake_chant(source=source, volpiano="1---f--e---f--d---e--c---d--d")
        chant.manuscript_full_text = None
        chant.manuscript_full_text_std_spelling = None
        chant.save()
        response = self.client.get(
            reverse("source-edit-chants", args=[source.id]), {"pk": chant.id}
        )
        self.assertEqual(response.status_code, 200)

    def test_chant_with_volpiano_with_no_incipit(self):
        # in the past, a Chant Edit page will error rather than loading properly when the chant has volpiano but no fulltext/incipit
        source = make_fake_source()
        chant = make_fake_chant(
            source=source,
            volpiano="1---d---da--g--f--e---e-eg--fed---d-nmn-mn---d",
        )
        chant.manuscript_full_text = None
        chant.manuscript_full_text_std_spelling = None
        chant.incipit = None
        chant.save()
        response = self.client.get(
            reverse("source-edit-chants", args=[source.id]), {"pk": chant.id}
        )
        self.assertEqual(response.status_code, 200)

    def test_proofread_chant(self):
        chant = make_fake_chant(
            manuscript_full_text_std_spelling="lorem ipsum",
            folio="001r",
            manuscript_full_text_std_proofread=False,
        )
        folio = chant.folio
        c_sequence = chant.c_sequence
        ms_std = chant.manuscript_full_text_std_spelling
        self.assertIs(chant.manuscript_full_text_std_proofread, False)
        source = chant.source
        response = self.client.post(
            reverse("source-edit-chants", args=[source.id]),
            {
                "manuscript_full_text_std_proofread": "True",
                "folio": folio,
                "c_sequence": c_sequence,
                "manuscript_full_text_std_spelling": ms_std,
                "pk": chant.id,
            },
        )
        self.assertEqual(response.status_code, 302)  # 302 Found
        chant.refresh_from_db()
        self.assertIs(chant.manuscript_full_text_std_proofread, True)

    def test_invalid_text_warns_but_saves(self) -> None:
        """
        Editing a chant so that its text is invalid (either invalid characters
        or unmatched brackets) should not be blocked. When the edit is submitted
        without acknowledging the problems (the no-JavaScript fallback), the edit
        is saved and the user is shown a non-blocking warning message rather than
        a form error (see #1681).
        """
        source = make_fake_source()
        invalid_texts = [
            (
                "invalid characters",
                "this is a ch@nt t%xt with inv&lid ch!ra+ers",
                "001r",
            ),
            ("unmatched brackets", "this is a chant with [ unmatched brackets", "002r"),
            # A line break silently joins the words on either side of it when
            # the text is aligned with a melody, so it's worth warning about.
            ("line break", "this is a chant\nsplit over two lines", "004r"),
        ]
        for description, invalid_text, folio in invalid_texts:
            with self.subTest(description):
                chant = make_fake_chant(
                    source=source,
                    folio=folio,
                    manuscript_full_text_std_spelling="Plena sum",
                )
                response = self.client.post(
                    reverse("source-edit-chants", args=[source.id]),
                    {
                        "manuscript_full_text_std_spelling": invalid_text,
                        "folio": chant.folio,
                        "c_sequence": chant.c_sequence,
                        "pk": chant.id,
                    },
                )
                # The save succeeds (redirect), rather than re-rendering the
                # form with an error.
                self.assertEqual(response.status_code, 302)
                chant.refresh_from_db()
                self.assertEqual(chant.manuscript_full_text_std_spelling, invalid_text)
                # ...and a non-blocking warning was shown.
                message_levels = [m.level for m in get_messages(response.wsgi_request)]
                self.assertIn(message_constants.WARNING, message_levels)

    def test_conforming_text_saves_without_warning(self) -> None:
        """
        The counterpart to ``test_invalid_text_warns_but_saves``: text that
        follows the entry protocols must not warn, or the warning is noise.
        This includes the asterisk that ends an incipit, which is allowed even
        though the syllabifier itself treats it as a disallowed character (see
        DDMAL/volpiano-display-utilities#17 and #1674).
        """
        source = make_fake_source()
        valid_texts = [
            ("plain text", "Plena sum", "001r"),
            ("incipit asterisk", "Plena sum* ecce", "002r"),
            ("matched brackets", "Plena sum [ecce] iam", "003r"),
        ]
        for description, valid_text, folio in valid_texts:
            with self.subTest(description):
                chant = make_fake_chant(
                    source=source,
                    folio=folio,
                    manuscript_full_text_std_spelling="Plena sum",
                )
                response = self.client.post(
                    reverse("source-edit-chants", args=[source.id]),
                    {
                        "manuscript_full_text_std_spelling": valid_text,
                        "folio": chant.folio,
                        "c_sequence": chant.c_sequence,
                        "pk": chant.id,
                    },
                )
                self.assertEqual(response.status_code, 302)
                chant.refresh_from_db()
                self.assertEqual(chant.manuscript_full_text_std_spelling, valid_text)
                message_levels = [m.level for m in get_messages(response.wsgi_request)]
                self.assertNotIn(message_constants.WARNING, message_levels)

    def test_spelling_warning_rules_do_not_block_saving(self) -> None:
        source = make_fake_source()
        chant = make_fake_chant(
            source=source, folio="010r", manuscript_full_text_std_spelling="Plena sum"
        )
        cases = (
            ("Plena {sum}", "Plena [sum]", False, 2),
            ("Plena [sum]", "Plena {sum}. ecce*", False, 0),
            ("Ora pro nobis. Ut digni.", "", False, 0),
            ("Plena {sum}", "Plena [sum]", True, 0),
        )
        for sequence, (standard, source_text, confirmed, warning_count) in enumerate(
            cases, start=1
        ):
            with self.subTest(
                standard=standard, source_text=source_text, confirmed=confirmed
            ):
                data = {
                    "manuscript_full_text_std_spelling": standard,
                    "manuscript_full_text": source_text,
                    "folio": "010r",
                    "c_sequence": sequence,
                }
                if confirmed:
                    data["confirm_invalid_text"] = "1"
                data["pk"] = chant.pk
                response = self.client.post(
                    reverse("source-edit-chants", args=[source.id]), data, follow=True
                )
                chant.refresh_from_db()
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.redirect_chain)
                self.assertEqual(chant.manuscript_full_text_std_spelling, standard)
                self.assertEqual(chant.manuscript_full_text, source_text)
                warnings = [
                    str(m)
                    for m in get_messages(response.wsgi_request)
                    if m.level == message_constants.WARNING
                ]
                self.assertEqual(len(warnings), warning_count)
                if warning_count:
                    self.assertTrue(
                        any("standardized spelling" in message for message in warnings)
                    )
                    self.assertTrue(
                        any("source spelling" in message for message in warnings)
                    )

    def test_invalid_text_confirmed_suppresses_warning(self) -> None:
        """
        When the user has acknowledged the invalid text via the "Save anyway"
        flow (which posts ``confirm_invalid_text=1``), the chant is saved and no
        warning message is shown -- they already saw the confirmation dialog
        (see #1681).
        """
        source = make_fake_source()
        chant = make_fake_chant(
            source=source,
            folio="003r",
            manuscript_full_text_std_spelling="Plena sum",
        )
        response = self.client.post(
            reverse("source-edit-chants", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "this is a ch@nt",
                "folio": chant.folio,
                "c_sequence": chant.c_sequence,
                "pk": chant.id,
                "confirm_invalid_text": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        chant.refresh_from_db()
        self.assertEqual(chant.manuscript_full_text_std_spelling, "this is a ch@nt")
        message_levels = [m.level for m in get_messages(response.wsgi_request)]
        self.assertNotIn(message_constants.WARNING, message_levels)

    def test_full_text_requirement(self):
        """
        When editing a chant, we generally require a full text to be provided
        (this is also true when creating a chant); however, some chants were
        created before this was required and so may not have full text. In
        these cases, the user should be allowed to save edits to a chant (for
        example, a correction to another field) without having to provide a
        full text.
        """
        source = make_fake_source()
        with self.subTest("Chant with full text"):
            chant_w_fulltext = make_fake_chant(
                source=source, manuscript_full_text_std_spelling="Plena sum", mode=None
            )
            response = self.client.post(
                reverse("source-edit-chants", args=[source.id]),
                {
                    "manuscript_full_text_std_spelling": "",
                    "folio": chant_w_fulltext.folio,
                    "c_sequence": chant_w_fulltext.c_sequence,
                    "pk": chant_w_fulltext.id,
                    "mode": "2",
                },
            )
            self.assertEqual(response.status_code, 200)
            self.assertFormError(
                response.context["form"],
                "manuscript_full_text_std_spelling",
                "This field cannot be blank for this chant.",
            )
            self.assertEqual(response.context["form"]["mode"].data, "2")
            self.assertEqual(
                response.context["form"]["manuscript_full_text_std_spelling"].data,
                "Plena sum",
            )
            chant_w_fulltext.refresh_from_db()
            self.assertEqual(
                chant_w_fulltext.manuscript_full_text_std_spelling, "Plena sum"
            )
            self.assertIsNone(chant_w_fulltext.mode)
        with self.subTest("Chant with no full text"):
            chant_wo_fulltext = make_fake_chant(
                source=source, manuscript_full_text_std_spelling=None, mode="1"
            )
            response = self.client.post(
                reverse("source-edit-chants", args=[source.id]),
                {
                    "folio": chant_wo_fulltext.folio,
                    "c_sequence": chant_wo_fulltext.c_sequence,
                    "pk": chant_wo_fulltext.id,
                    "mode": "2",
                },
            )
            self.assertEqual(response.status_code, 302)
            chant_wo_fulltext.refresh_from_db()
            self.assertEqual(chant_wo_fulltext.mode, "2")
            self.assertEqual(chant_wo_fulltext.manuscript_full_text, "")


class ChantEditSyllabificationViewTest(ChantPermissionsTestCase):
    default_user = "superuser"

    def test_permissions(self) -> None:
        self.run_request_permissions_test(
            url=reverse(
                "source-edit-syllabification", args=[self.chants["published_chant"].id]
            ),
            get_allowed_users=["superuser"],
            post_allowed_users=["superuser"],
            test_name="Published chant",
        )
        self.run_request_permissions_test(
            url=reverse(
                "source-edit-syllabification",
                args=[self.chants["editor_assigned_chant"].id],
            ),
            get_allowed_users=["superuser", "editor"],
            post_allowed_users=["superuser", "editor"],
            test_name="Editor assigned chant",
        )
        self.run_request_permissions_test(
            url=reverse(
                "source-edit-syllabification",
                args=[self.chants["user_assigned_chant"].id],
            ),
            get_allowed_users=["superuser", "user"],
            post_allowed_users=["superuser", "user"],
            test_name="User assigned chant",
        )
        self.run_request_permissions_test(
            url=reverse(
                "source-edit-syllabification", args=[self.chants["unassigned_chant"].id]
            ),
            get_allowed_users=["superuser"],
            post_allowed_users=["superuser"],
            test_name="Unassigned chant",
        )

    def test_view_url_and_templates(self):
        chant = make_fake_chant()
        chant_id = chant.id

        response_1 = self.client.get(f"/edit-syllabification/{chant_id}")
        self.assertEqual(response_1.status_code, 200)
        self.assertTemplateUsed(response_1, "base.html")
        self.assertTemplateUsed(response_1, "chant_syllabification_edit.html")

        response_2 = self.client.get(
            reverse("source-edit-syllabification", args=[chant_id])
        )
        self.assertEqual(response_2.status_code, 200)

        self.client.logout()
        response_3 = self.client.get(
            reverse("source-edit-syllabification", args=[chant_id])
        )
        self.assertEqual(response_3.status_code, 302)  # 302: redirect to login page

    def test_edit_syllabification(self):
        chant = make_fake_chant(manuscript_syllabized_full_text="lorem ipsum")
        self.assertEqual(chant.manuscript_syllabized_full_text, "lorem ipsum")
        response = self.client.post(
            f"/edit-syllabification/{chant.id}",
            {
                "manuscript_full_text": "lorem ipsum",
                "manuscript_syllabized_full_text": "lore-m i-psum",
            },
        )
        self.assertEqual(response.status_code, 302)  # 302 Found
        chant.refresh_from_db()
        self.assertEqual(chant.manuscript_syllabized_full_text, "lore-m i-psum")

    def test_invalid_syllabification_warns_but_saves(self) -> None:
        """
        Editing a chant's syllabification so that it can no longer be
        syllabified should not be blocked: the edit saves and the user is shown
        a non-blocking warning naming the offending field (see #1681).
        """
        chant = make_fake_chant(manuscript_syllabized_full_text="lore-m i-psum")
        response = self.client.post(
            f"/edit-syllabification/{chant.id}",
            {
                "manuscript_full_text": "lorem ipsum",
                "manuscript_syllabized_full_text": "lore-m i-psum!",
            },
        )
        self.assertEqual(response.status_code, 302)
        chant.refresh_from_db()
        self.assertEqual(chant.manuscript_syllabized_full_text, "lore-m i-psum!")
        warnings = [
            str(m)
            for m in get_messages(response.wsgi_request)
            if m.level == message_constants.WARNING
        ]
        self.assertEqual(len(warnings), 1)
        self.assertIn("Syllabized full text", warnings[0])

    def test_invalid_syllabification_confirmed_suppresses_warning(self) -> None:
        """
        As on the create/edit pages, the "Save anyway" flow posts
        ``confirm_invalid_text=1`` and the redundant server-side warning is
        suppressed (see #1681).
        """
        chant = make_fake_chant(manuscript_syllabized_full_text="lore-m i-psum")
        response = self.client.post(
            f"/edit-syllabification/{chant.id}",
            {
                "manuscript_full_text": "lorem ipsum",
                "manuscript_syllabized_full_text": "lore-m i-psum!",
                "confirm_invalid_text": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        chant.refresh_from_db()
        self.assertEqual(chant.manuscript_syllabized_full_text, "lore-m i-psum!")
        message_levels = [m.level for m in get_messages(response.wsgi_request)]
        self.assertNotIn(message_constants.WARNING, message_levels)

    def test_source_spelling_rules_on_syllabification_save(self) -> None:
        chant = make_fake_chant(manuscript_syllabized_full_text="Ple-na sum")
        for text, confirmed, warning_count in (
            ("Plena [sum]", False, 1),
            ("Plena {sum}. ecce*", False, 0),
            ("Plena [sum]", True, 0),
        ):
            with self.subTest(text=text, confirmed=confirmed):
                response = self.client.post(
                    reverse("source-edit-syllabification", args=[chant.pk]),
                    {
                        "manuscript_full_text": text,
                        "manuscript_syllabized_full_text": "Ple-na sum",
                        "confirm_invalid_text": "1" if confirmed else "",
                    },
                    follow=True,
                )
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.redirect_chain)
                chant.refresh_from_db()
                self.assertEqual(chant.manuscript_full_text, text)
                self.assertEqual(chant.manuscript_syllabized_full_text, "Ple-na sum")
                warnings = [
                    str(m)
                    for m in get_messages(response.wsgi_request)
                    if m.level == message_constants.WARNING
                ]
                self.assertEqual(len(warnings), warning_count)
                if warning_count:
                    self.assertIn("source spelling", warnings[0])

    def test_valid_syllabification_saves_without_warning(self) -> None:
        """
        Syllabified text is checked as *pre-syllabified*, so its hyphens are
        syllable boundaries rather than something to syllabify. A conforming
        syllabification must not warn.
        """
        chant = make_fake_chant(manuscript_syllabized_full_text="lorem ipsum")
        response = self.client.post(
            f"/edit-syllabification/{chant.id}",
            {
                "manuscript_full_text": "lorem ipsum",
                "manuscript_syllabized_full_text": "lo-re-m i-psum",
            },
        )
        self.assertEqual(response.status_code, 302)
        chant.refresh_from_db()
        self.assertEqual(chant.manuscript_syllabized_full_text, "lo-re-m i-psum")
        message_levels = [m.level for m in get_messages(response.wsgi_request)]
        self.assertNotIn(message_constants.WARNING, message_levels)

    def test_save_cannot_revert_a_lock_set_while_the_editor_was_open(self) -> None:
        """
        Saving a chant recalculates its source's chant and melody counts, and
        it recalculates them on the copy of the source loaded when the request
        was authorized. A full-row write there carries that copy's
        `source_status` back into the row, undoing a proofreading lock applied
        while the syllabification edit was in flight (issue #1962).

        The lock has to land after the request loads the source, so the form's
        own `is_valid()` stands in for the concurrent submission.
        """
        chant = self.chants["user_assigned_chant"]
        source = chant.source
        real_is_valid = ChantEditSyllabificationForm.is_valid

        def submit_then_validate(form):
            Source.objects.get(pk=source.pk).submit_for_proofreading(
                self.users["editor"]
            )
            return real_is_valid(form)

        self.client.force_login(self.users["user"])
        with patch.object(
            ChantEditSyllabificationForm, "is_valid", submit_then_validate
        ):
            response = self.client.post(
                reverse("source-edit-syllabification", args=[chant.id]),
                {
                    "manuscript_full_text": "lorem ipsum",
                    "manuscript_syllabized_full_text": "lore-m i-psum",
                },
            )

        self.assertEqual(response.status_code, 302)
        source.refresh_from_db()
        self.assertEqual(source.source_status, Source.PROOFREAD_PENDING_STATUS)
        chant.refresh_from_db()
        self.assertEqual(chant.manuscript_syllabized_full_text, "lore-m i-psum")


class ChantByCantusIDViewTest(ChantPermissionsTestCase):
    def test_url_and_templates(self):
        chant = make_fake_chant()
        response = self.client.get(
            reverse("chant-by-cantus-id", args=[chant.cantus_id])
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "base.html")
        self.assertTemplateUsed(response, "chant_seq_by_cantus_id.html")

    def test_queryset(self):
        chant = make_fake_chant()
        response = self.client.get(
            reverse("chant-by-cantus-id", args=[chant.cantus_id])
        )
        self.assertIn(chant, response.context["chants"])

    def test_permissions(self) -> None:
        # Chants in self.chants all have the same Cantus ID
        cantus_id = self.chants["published_chant"].cantus_id
        all_chants = self.chants.values()
        with self.subTest("Anonymous user"):
            response = self.client.get(reverse("chant-by-cantus-id", args=[cantus_id]))
            listed_chants = response.context["chants"]
            self.assertCountEqual([self.chants["published_chant"]], listed_chants)
        with self.subTest("Global viewer"):
            self.client.force_login(self.users["global viewer"])
            response = self.client.get(reverse("chant-by-cantus-id", args=[cantus_id]))
            listed_chants = response.context["chants"]
            self.assertCountEqual(all_chants, listed_chants)
        with self.subTest("Superuser"):
            self.client.force_login(self.users["superuser"])
            response = self.client.get(reverse("chant-by-cantus-id", args=[cantus_id]))
            listed_chants = response.context["chants"]
            self.assertCountEqual(all_chants, listed_chants)
        with self.subTest("Editor"):
            self.client.force_login(self.users["editor"])
            response = self.client.get(reverse("chant-by-cantus-id", args=[cantus_id]))
            listed_chants = response.context["chants"]
            self.assertCountEqual(
                [self.chants["published_chant"], self.chants["editor_assigned_chant"]],
                listed_chants,
            )
        with self.subTest("User"):
            self.client.force_login(self.users["user"])
            response = self.client.get(reverse("chant-by-cantus-id", args=[cantus_id]))
            listed_chants = response.context["chants"]
            self.assertCountEqual(
                [self.chants["published_chant"], self.chants["user_assigned_chant"]],
                listed_chants,
            )


class ChantSearchViewTest(CustomAccessTestMixin, TestCase):
    def test_cantusindex_search_link(self) -> None:
        for url_name in ("chant-search", "ccdb-chant-search"):
            for params in ({"keyword": "alleluia"}, {"keyword": ""}, {}):
                with self.subTest(url_name=url_name, params=params):
                    response = self.client.get(reverse(url_name), params)
                    if params.get("keyword"):
                        self.assertContains(
                            response,
                            '<a href="https://cantusindex.org/search?t=alleluia" '
                            'title="Search alleluia on CantusIndex.org" '
                            'target="_blank">Search <b>alleluia</b> on CantusIndex.org</a>',
                            html=True,
                        )
                    else:
                        self.assertNotContains(
                            response, "https://cantusindex.org/search?t="
                        )

    def test_view_url_path(self):
        response = self.client.get("/chant-search/")
        self.assertEqual(response.status_code, 200)

    def test_url_and_templates(self):
        response = self.client.get(reverse("chant-search"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "base.html")
        self.assertTemplateUsed(response, "chant_search.html")

    def test_permissions(self) -> None:
        # We create the desired chants here, rather than using
        # the ChantPermissionsTestCase because we want these additions
        # rolled back before other tests in this class.
        published_chant = make_fake_chant(source=make_fake_source(published=True))
        cantus_id = published_chant.cantus_id
        editor_assigned_chant = make_fake_chant(
            source=make_fake_source(
                published=False, current_editors=[self.users["editor"]]
            ),
            cantus_id=cantus_id,
        )
        user_assigned_chant = make_fake_chant(
            source=make_fake_source(
                published=False, current_editors=[self.users["user"]]
            ),
            cantus_id=cantus_id,
        )
        unassigned_chant = make_fake_chant(
            source=make_fake_source(published=False), cantus_id=cantus_id
        )
        all_chants = [
            published_chant,
            editor_assigned_chant,
            user_assigned_chant,
            unassigned_chant,
        ]
        with self.subTest("Anonymous user"):
            response = self.client.get(
                reverse("chant-search"), {"cantus_id": cantus_id}
            )
            listed_chants = response.context["chants"]
            self.assertCountEqual([published_chant], listed_chants)
        with self.subTest("Global viewer"):
            self.client.force_login(self.users["global viewer"])
            response = self.client.get(
                reverse("chant-search"), {"cantus_id": cantus_id}
            )
            listed_chants = response.context["chants"]
            self.assertCountEqual(all_chants, listed_chants)
        with self.subTest("Superuser"):
            self.client.force_login(self.users["superuser"])
            response = self.client.get(
                reverse("chant-search"), {"cantus_id": cantus_id}
            )
            listed_chants = response.context["chants"]
            self.assertCountEqual(all_chants, listed_chants)
        with self.subTest("Editor"):
            self.client.force_login(self.users["editor"])
            response = self.client.get(
                reverse("chant-search"), {"cantus_id": cantus_id}
            )
            listed_chants = response.context["chants"]
            self.assertCountEqual(
                [published_chant, editor_assigned_chant],
                listed_chants,
            )
        with self.subTest("User"):
            self.client.force_login(self.users["user"])
            response = self.client.get(
                reverse("chant-search"), {"cantus_id": cantus_id}
            )
            listed_chants = response.context["chants"]
            self.assertCountEqual(
                [published_chant, user_assigned_chant],
                listed_chants,
            )

    def test_segments_excludes_benedicamus_and_lists_cantus_first(self):
        make_fake_segment(
            name="Benedicamus Domino", id=settings.BENEDICAMUS_DOMINO_SEGMENT_ID
        )
        make_fake_segment(name="Zzz Cantus Database", id=settings.CANTUS_SEGMENT_ID)
        make_fake_segment(name="Aaa Sequence Database")
        response = self.client.get(reverse("chant-search"))
        segments = list(response.context["segments"])
        segment_ids = [segment["id"] for segment in segments]
        segment_names = [segment["name"] for segment in segments]
        self.assertNotIn(settings.BENEDICAMUS_DOMINO_SEGMENT_ID, segment_ids)
        # "Cantus Database" is listed first (right after "Any"), despite
        # sorting last alphabetically among the fake segment names used here.
        self.assertEqual(segment_names[0], "Zzz Cantus Database")
        self.assertEqual(segment_names[1], "Aaa Sequence Database")

    def test_search_by_service(self):
        source = make_fake_source(published=True)
        service = make_fake_service()
        chant = make_fake_chant(source=source, service=service)
        search_term = service.id
        response = self.client.get(reverse("chant-search"), {"service": search_term})
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_filter_by_genre(self):
        source = make_fake_source(published=True)
        genre = make_fake_genre()
        chant = make_fake_chant(source=source, genre=genre)
        response = self.client.get(reverse("chant-search"), {"genre": genre.id})
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_search_by_cantus_id(self):
        source = make_fake_source(published=True)
        chant = make_fake_chant(source=source, cantus_id=faker.numerify("######"))
        search_term = get_random_search_term(chant.cantus_id)
        response = self.client.get(reverse("chant-search"), {"cantus_id": search_term})
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_search_by_mode(self):
        source = make_fake_source(published=True)
        chant = make_fake_chant(source=source, mode=faker.numerify("#"))
        search_term = get_random_search_term(chant.mode)
        response = self.client.get(reverse("chant-search"), {"mode": search_term})
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_search_by_feast(self):
        source = make_fake_source(published=True)
        feast = make_fake_feast()
        chant = make_fake_chant(source=source, feast=feast)
        response = self.client.get(reverse("chant-search"), {"feast": feast.id})
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_search_by_differentia_id(self):
        source = make_fake_source(published=True)
        diff_db = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        chant = make_fake_chant(source=source, diff_db=diff_db)
        make_fake_chant(source=source)
        response = self.client.get(
            reverse("chant-search"), {"differentia_id": diff_db.id}
        )
        listed_chants = response.context["chants"]
        self.assertEqual(len(listed_chants), 1)
        self.assertEqual(chant.id, listed_chants[0].id)

    def test_search_by_differentia_id_excludes_chants_with_other_differentiae(self):
        source = make_fake_source(published=True)
        diff_db_a = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        diff_db_b = Differentia.objects.create(differentia_id=faker.numerify("###b"))
        chant_a = make_fake_chant(source=source, diff_db=diff_db_a)
        make_fake_chant(source=source, diff_db=diff_db_b)
        response = self.client.get(
            reverse("chant-search"), {"differentia_id": diff_db_a.id}
        )
        listed_chants = response.context["chants"]
        self.assertEqual(len(listed_chants), 1)
        self.assertEqual(chant_a.id, listed_chants[0].id)

    def test_search_by_differentia_id_no_matching_chants(self):
        source = make_fake_source(published=True)
        diff_db = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        make_fake_chant(source=source)  # not linked to diff_db
        response = self.client.get(
            reverse("chant-search"), {"differentia_id": diff_db.id}
        )
        listed_chants = response.context["chants"]
        self.assertEqual(len(listed_chants), 0)

    def test_search_by_differentia_id_nonexistent_id_returns_no_chants(self):
        source = make_fake_source(published=True)
        make_fake_chant(source=source)
        nonexistent_id = Differentia.objects.count() + 1000
        response = self.client.get(
            reverse("chant-search"), {"differentia_id": nonexistent_id}
        )
        listed_chants = response.context["chants"]
        self.assertEqual(len(listed_chants), 0)

    def test_search_by_differentia_id_non_numeric_value_is_ignored(self):
        # The dropdown widget always submits a Differentia pk. A non-numeric
        # value (e.g. a stale/tampered query string) should be ignored rather
        # than raising, falling back to an unfiltered (all chants) result.
        source = make_fake_source(published=True)
        chant = make_fake_chant(source=source)
        response = self.client.get(
            reverse("chant-search"), {"differentia_id": "not-a-valid-id"}
        )
        self.assertEqual(response.status_code, 200)
        listed_chants = response.context["chants"]
        self.assertEqual(len(listed_chants), 1)
        self.assertEqual(chant.id, listed_chants[0].id)

    def test_search_by_differentia_id_marks_advanced_search_active(self):
        diff_db = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        response = self.client.get(
            reverse("chant-search"), {"differentia_id": diff_db.id}
        )
        self.assertTrue(response.context["advanced_search_active"])

    def test_search_by_differentia_id_populates_search_form_initial(self):
        diff_db = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        response = self.client.get(
            reverse("chant-search"), {"differentia_id": diff_db.id}
        )
        search_form = response.context["search_form"]
        self.assertEqual(search_form.initial.get("differentia_id"), str(diff_db.id))

    def test_search_by_differentia_id_included_in_url_with_search_params(self):
        diff_db = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        response = self.client.get(
            reverse("chant-search"), {"differentia_id": diff_db.id}
        )
        self.assertIn(
            f"differentia_id={diff_db.id}", response.context["url_with_search_params"]
        )

    def test_search_by_differentia_id_respects_source_permissions(self):
        diff_db = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        published_chant = make_fake_chant(
            source=make_fake_source(published=True), diff_db=diff_db
        )
        unassigned_chant = make_fake_chant(
            source=make_fake_source(published=False), diff_db=diff_db
        )
        with self.subTest("Anonymous user"):
            response = self.client.get(
                reverse("chant-search"), {"differentia_id": diff_db.id}
            )
            self.assertCountEqual([published_chant], response.context["chants"])
        with self.subTest("Superuser"):
            self.client.force_login(self.users["superuser"])
            response = self.client.get(
                reverse("chant-search"), {"differentia_id": diff_db.id}
            )
            self.assertCountEqual(
                [published_chant, unassigned_chant], response.context["chants"]
            )

    def test_search_by_liturgical_function(self):
        source = make_fake_source(published=True)
        chant = make_fake_chant(source=source, liturgical_function=Chant.PROCESSIONAL)
        make_fake_chant(source=source, liturgical_function=Chant.HISTORIAE)
        response = self.client.get(
            reverse("chant-search"), {"liturgical_function": Chant.PROCESSIONAL}
        )
        self.assertEqual(len(response.context["chants"]), 1)
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_search_by_position(self):
        source = make_fake_source(published=True)
        position = 1
        chant = make_fake_chant(source=source, position=position)
        search_term = "1"
        response = self.client.get(reverse("chant-search"), {"position": search_term})
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_filter_by_melody(self):
        source = make_fake_source(published=True)
        chant_with_melody = make_fake_chant(
            source=source,
            volpiano=make_fake_volpiano(),
        )
        # Create a chant without a melody
        make_fake_chant(source=source, volpiano=None)
        response = self.client.get(reverse("chant-search"), {"melodies": "true"})
        # only chants with melodies should be in the result
        self.assertEqual(len(response.context["chants"]), 1)
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(context_chant_id, chant_with_melody.id)

    def test_keyword_search_starts_with(self):
        source = make_fake_source(published=True)
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=faker.sentence(),
        )
        # use the beginning part of the full text as the search term
        random.seed(0)
        search_term = chant.manuscript_full_text_std_spelling[
            0 : random.randint(1, len(chant.manuscript_full_text_std_spelling))
        ]
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "starts_with"}
        )
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_keyword_search_contains(self):
        source = make_fake_source(published=True)
        chant = make_fake_chant(
            source=source,
            manuscript_full_text="hoc tantum possum dicere",
        )
        search_term = "tantum possum"
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_keyword_search_ends_with(self):
        source = make_fake_source(published=True)
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=faker.sentence(),
        )
        # use the end of the full text as the search term
        full_text = chant.manuscript_full_text_std_spelling
        search_term = full_text[random.randint(0, len(full_text) - 1) :]
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "ends_with"}
        )
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_indexing_notes_search_starts_with(self):
        source = make_fake_source(published=True)
        search_term = "quick"

        # We have three chants to make sure the result is only chant 1 where quick is the first word
        chant_1 = make_fake_chant(
            source=source,
            indexing_notes="quick brown fox jumps over the lazy dog",
        )
        make_fake_chant(
            source=source,
            indexing_notes="brown fox jumps over the lazy dog",
        )
        make_fake_chant(
            source=source,
            indexing_notes="lazy brown fox jumps quick over the dog",
        )
        response = self.client.get(
            reverse("chant-search"),
            {"indexing_notes": search_term, "indexing_notes_op": "starts_with"},
        )
        self.assertEqual(len(response.context["chants"]), 1)
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant_1.id, context_chant_id)

    def test_indexing_notes_search_contains(self):
        source = make_fake_source(published=True)
        search_term = "quick"
        chant_1 = make_fake_chant(
            source=source,
            indexing_notes="Quick brown fox jumps over the lazy dog",
        )
        # Make a chant that won't be returned by the search term
        make_fake_chant(
            source=source,
            indexing_notes="brown fox jumps over the lazy dog",
        )
        chant_3 = make_fake_chant(
            source=source,
            indexing_notes="lazy brown fox jumps quickly over the dog",
        )
        response = self.client.get(
            reverse("chant-search"),
            {"indexing_notes": search_term, "indexing_notes_op": "contains"},
        )
        first_context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant_1.id, first_context_chant_id)
        second_context_chant_id = response.context["chants"][1].id
        self.assertEqual(chant_3.id, second_context_chant_id)

    def test_indexing_notes_search_matches_sequence(self):
        source = make_fake_source(published=True)
        search_term = "quick"
        sequence = make_fake_sequence(
            source=source,
            indexing_notes="quick brown fox jumps over the lazy dog",
        )
        response = self.client.get(
            reverse("chant-search"),
            {"indexing_notes": search_term, "indexing_notes_op": "contains"},
        )
        self.assertEqual(len(response.context["chants"]), 1)
        context_sequence_id = response.context["chants"][0].id
        self.assertEqual(sequence.id, context_sequence_id)

    def test_sequences_show_and_sort_by_standardized_incipit(self):
        source = make_fake_source(published=True)
        standardized = make_fake_sequence(source=source, indexing_notes="marker")
        plain = make_fake_sequence(source=source, indexing_notes="marker")
        Sequence.objects.filter(id=standardized.id).update(
            incipit="Zeta", incipit_std_spelling="Alpha"
        )
        Sequence.objects.filter(id=plain.id).update(
            incipit="Beta", incipit_std_spelling=None
        )
        response = self.client.get(
            reverse("chant-search"),
            {
                "indexing_notes": "marker",
                "indexing_notes_op": "contains",
                "order": "incipit",
                "sort": "asc",
            },
        )
        self.assertEqual(
            [s.id for s in response.context["chants"]], [standardized.id, plain.id]
        )
        self.assertContains(response, ">Alpha</a>")
        self.assertNotContains(response, ">Zeta</a>")

    def test_chants_sort_by_the_incipit_they_show(self):
        source = make_fake_source(published=True)
        with_standardized = make_fake_chant(source=source, indexing_notes="marker")
        plain = make_fake_chant(source=source, indexing_notes="marker")
        Chant.objects.filter(id=with_standardized.id).update(
            incipit="Zeta", incipit_std_spelling="Alpha"
        )
        Chant.objects.filter(id=plain.id).update(incipit="Beta")
        response = self.client.get(
            reverse("chant-search"),
            {
                "indexing_notes": "marker",
                "indexing_notes_op": "contains",
                "order": "incipit",
                "sort": "asc",
            },
        )
        self.assertEqual(
            [c.id for c in response.context["chants"]], [plain.id, with_standardized.id]
        )

    def test_keyword_search_matches_standardized_incipit(self):
        source = make_fake_source(published=True)
        sequence = make_fake_sequence(source=source)
        Sequence.objects.filter(id=sequence.id).update(
            incipit="Letabundus exultet", incipit_std_spelling="Laetabundus exsultet"
        )
        response = self.client.get(
            reverse("chant-search"), {"keyword": "Laetabundus", "op": "starts_with"}
        )
        self.assertIn(sequence.id, [s.id for s in response.context["chants"]])

    def test_indexing_notes_search_box_renders_on_global_search(self):
        response = self.client.get(reverse("chant-search"))
        self.assertContains(response, 'name="indexing_notes"')
        self.assertContains(response, 'name="indexing_notes_op"')

    def test_search_bar_search(self):
        # note to developers: if you are changing the behavior of search_bar
        # searches, be sure to check static/js/chant_search.js to see if it needs
        # updating (among other things, this script populates the search fields on
        # the Chant Search page if a user arrives via the Global Search Bar)
        chant_with_incipit_only = make_fake_chant(
            manuscript_full_text="The first three*", cantus_id="987654"
        )
        chant_with_full_text = make_fake_chant(
            manuscript_full_text="The entire text is present for this one",
            cantus_id="098765",
        )
        chant_with_ascending_cantus_id = make_fake_chant(
            manuscript_full_text="Full text contains, but does not start with 'the'",
            cantus_id="123456",
        )
        # Create a chant starting with a number that won't be found by either
        # search term
        make_fake_chant(
            manuscript_full_text=(
                "1 is a number. How unusual, to find an arabic numeral in a chant!"
            ),
            cantus_id="234567",
        )

        # if the search term contains no numerals, we should be doing an incipit
        # search. Non-letter, non-numeral characters like "*" should not cause
        # a switch to searching by Cantus ID
        full_incipit_search_term = "the first three*"
        response_1 = self.client.get(
            reverse("chant-search"), {"search_bar": full_incipit_search_term}
        )
        context_chants_1 = response_1.context["chants"]
        self.assertEqual(len(context_chants_1), 1)
        context_chant_1_id = context_chants_1[0].id
        self.assertEqual(context_chant_1_id, chant_with_incipit_only.id)

        short_incipit_search_term = "the"
        response_2 = self.client.get(
            reverse("chant-search"), {"search_bar": short_incipit_search_term}
        )
        context_chants_2 = response_2.context["chants"]
        self.assertEqual(len(context_chants_2), 2)
        context_chants_2_ids = context_chants_2[0].id, context_chants_2[1].id
        self.assertIn(chant_with_incipit_only.id, context_chants_2_ids)
        self.assertIn(chant_with_full_text.id, context_chants_2_ids)
        self.assertNotIn(chant_with_ascending_cantus_id.id, context_chants_2_ids)

        # if the search term contains even a single numeral, we should be doing
        # a Cantus ID search
        numeric_search_term = "1"
        response_3 = self.client.get(
            reverse("chant-search"), {"search_bar": numeric_search_term}
        )
        context_chants_3 = response_3.context["chants"]
        self.assertEqual(len(context_chants_3), 1)
        context_chant_3_id = context_chants_3[0].id
        self.assertEqual(context_chant_3_id, chant_with_ascending_cantus_id.id)

        letters_and_numbers_search_term = "1 is"
        response_4 = self.client.get(
            reverse("chant-search"), {"search_bar": letters_and_numbers_search_term}
        )
        context_chants_4 = response_4.context["chants"]
        self.assertEqual(len(context_chants_4), 0)

    def test_order_by_siglum(self):
        hinst_1 = make_fake_institution(siglum="AA-Bb")
        source_1 = make_fake_source(
            published=True, shelfmark="sigl-1", holding_institution=hinst_1
        )
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="thing 1", source=source_1
        )

        hinst_2 = make_fake_institution(siglum="BB-Cc")
        source_2 = make_fake_source(
            published=True, shelfmark="sigl-2", holding_institution=hinst_2
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="thing 2", source=source_2
        )

        search_term = "thing"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "siglum",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "siglum",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_siglum_global_search(self):
        hinst_1 = make_fake_institution(siglum="AA-Bb")
        source_1 = make_fake_source(
            published=True, shelfmark="sigl-1", holding_institution=hinst_1
        )
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="thing 1", source=source_1
        )

        hinst_2 = make_fake_institution(siglum="BB-Cc")
        source_2 = make_fake_source(
            published=True, shelfmark="sigl-2", holding_institution=hinst_2
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="thing 2", source=source_2
        )
        search_term = "thing"
        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "siglum",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "siglum",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_incipit(self):
        source = make_fake_source(published=True)
        chant_1 = make_fake_chant(
            source=source, manuscript_full_text_std_spelling="higgledy"
        )
        chant_2 = make_fake_chant(
            source=source, manuscript_full_text_std_spelling="piggledy"
        )

        search_term = "iggl"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "incipit",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "incipit",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_feast(self):
        source = make_fake_source(published=True)
        feast1 = make_fake_feast(name="A")
        feast2 = make_fake_feast(name="B")
        chant_1 = make_fake_chant(source=source, feast=feast1)
        chant_2 = make_fake_chant(source=source, feast=feast2)

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "order": "feast",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_feast = ascending_results[0].feast
        self.assertEqual(first_result_feast, chant_1.feast)
        last_result_feast = ascending_results[1].feast
        self.assertEqual(last_result_feast, chant_2.feast)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "order": "feast",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_feast = descending_results[0].feast
        self.assertEqual(first_result_feast, chant_2.feast)
        last_result_feast = descending_results[1].feast
        self.assertEqual(last_result_feast, chant_1.feast)

    def test_order_by_incipit_global_search(self):
        source = make_fake_source(published=True)
        chant_1 = make_fake_chant(
            source=source, manuscript_full_text_std_spelling="jiggle"
        )
        chant_2 = make_fake_chant(
            source=source, manuscript_full_text_std_spelling="jigsaw"
        )

        search_term = "jig"
        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "incipit",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "incipit",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_service(self):
        # currently, service sort works by ID rather than by name
        service_1 = make_fake_service(name="A")
        service_2 = make_fake_service(name="B")

        chant_1 = make_fake_chant(
            service=service_1, manuscript_full_text_std_spelling="hocus"
        )
        chant_2 = make_fake_chant(
            service=service_2, manuscript_full_text_std_spelling="pocus"
        )

        search_term = "ocu"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "service",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "service",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_service_global_search(self):
        # currently, service sort works by ID rather than by name
        service_1 = make_fake_service(name="A")
        service_2 = make_fake_service(name="B")
        chant_1 = make_fake_chant(
            service=service_1, manuscript_full_text_std_spelling="fluffy"
        )
        chant_2 = make_fake_chant(
            service=service_2, manuscript_full_text_std_spelling="fluster"
        )

        search_term = "flu"
        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "service",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "service",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_genre(self):
        # currently, genre sort works by ID rather than by name
        genre_1 = make_fake_genre(name="A")
        genre_2 = make_fake_genre(name="B")
        chant_1 = make_fake_chant(
            genre=genre_1, manuscript_full_text_std_spelling="hocus"
        )
        chant_2 = make_fake_chant(
            genre=genre_2, manuscript_full_text_std_spelling="focus"
        )

        search_term = "ocu"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "genre",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "genre",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_genre_global_search(self):
        # currently, genre sort works by ID rather than by name
        genre_1 = make_fake_genre(name="A")
        genre_2 = make_fake_genre(name="B")
        chant_1 = make_fake_chant(
            genre=genre_1, manuscript_full_text_std_spelling="chuckle"
        )
        chant_2 = make_fake_chant(
            genre=genre_2, manuscript_full_text_std_spelling="chunky"
        )

        search_term = "chu"
        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "genre",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "genre",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_cantus_id(self):
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="isaac", cantus_id="121393"
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="baal", cantus_id="196418"
        )

        search_term = "aa"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "cantus_id",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "cantus_id",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_cantus_id_global_search(self):
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="twinkle", cantus_id="121393"
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="twirl", cantus_id="196413"
        )

        search_term = "13"
        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "cantus_id",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "cantus_id",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_mode(self):
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="For first he looks upon his forepaws to see if they are clean",
            mode="1",
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="For secondly he kicks up behind to clear away there",
            mode="2",
        )

        search_term = "for"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "mode",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "mode",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_mode_global_search(self):
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="doodle",
            mode="1",
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="doodad",
            mode="2",
        )

        search_term = "doo"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "mode",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "mode",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_ms_fulltext(self):
        chant_1 = make_fake_chant(
            manuscript_full_text="this is a chant with a MS spelling fylltexte",
            manuscript_full_text_std_spelling="this is a chant with a MS spelling fulltext",
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="this will become a chant without a MS spelling fulltext",
        )
        chant_2.manuscript_full_text = ""
        chant_2.save()

        search_term = "a chant wit"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "has_fulltext",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "has_fulltext",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_ms_fulltext_global_search(self):
        chant_1 = make_fake_chant(
            manuscript_full_text="this is a chant with a MS spelling fylltexte",
            manuscript_full_text_std_spelling="this is a chant with a MS spelling fulltext",
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="this will become a chant without a MS spelling fulltext",
        )
        chant_2.manuscript_full_text = ""
        chant_2.save()

        search_term = "this"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "has_fulltext",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "has_fulltext",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_volpiano(self):
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="this is a chant with volpiano",
            volpiano="1---d---d---a--a---a---e--f--e---d---4",
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="this is a chant about parsley",
        )
        chant_2.volpiano = ""
        chant_2.save()

        search_term = "s is a ch"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "has_melody",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "has_melody",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_volpiano_global_search(self):
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="this is a chant with volpiano",
            volpiano="1---d---d---a--a---a---e--f--e---d---4",
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="this is a chant about mushrooms",
        )
        chant_2.volpiano = ""
        chant_2.save()

        search_term = "this is a chant"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "has_melody",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "has_melody",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_image_link(self):
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="this is a chant with a link",
            image_link="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="this is a chant without",
        )
        chant_2.image_link = ""
        chant_2.save()

        search_term = "a chant with"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "has_image",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "has_image",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_image_link_global_search(self):
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="this is a chant with a link",
            image_link="https://www.youtube.com/watch?v=hyCIpKAIFyo",
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="this is a chant without",
        )
        chant_2.image_link = ""
        chant_2.save()

        search_term = "this is"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "has_image",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
                "order": "has_image",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_nulls_last(self):
        source = make_fake_source(published=True)
        feast = make_fake_feast(name="A")

        chant_with_feast = make_fake_chant(source=source, feast=feast)
        chant_without_feast = make_fake_chant(source=source, feast=None)

        # Ascending sort — null should be last
        response_asc = self.client.get(
            reverse("chant-search"),
            {
                "order": "feast",
                "sort": "asc",
            },
        )
        ascending_results = response_asc.context["chants"]
        self.assertIn(chant_with_feast, ascending_results)
        self.assertIn(chant_without_feast, ascending_results)

        self.assertEqual(ascending_results[0].feast, feast)
        self.assertIsNone(ascending_results[1].feast)

        # Descending sort — null should still be last
        response_desc = self.client.get(
            reverse("chant-search"),
            {
                "order": "feast",
                "sort": "desc",
            },
        )
        descending_results = response_desc.context["chants"]
        self.assertEqual(descending_results[0].feast, feast)
        self.assertIsNone(descending_results[1].feast)

    def test_column_header_links(self):
        # these are the 10 column headers users can order by:
        shelfmark = "glum-01"
        fulltext = "so it begins"
        feast = make_fake_feast()
        service = make_fake_service()
        genre = make_fake_genre()
        cantus_id = make_random_string(6, "0123456789")
        mode = make_random_string(1, "0123456789*?")
        mel = make_fake_volpiano()
        image = faker.image_url()

        source = make_fake_source(shelfmark=shelfmark, published=True)

        # additional properties for which there are search fields
        position = make_random_string(1)
        indexing_notes = "edited & revised"
        make_fake_chant(
            manuscript_full_text_std_spelling=fulltext,
            service=service,
            genre=genre,
            cantus_id=cantus_id,
            mode=mode,
            volpiano=mel,
            image_link=image,
            source=source,
            feast=feast,
            position=position,
            indexing_notes=indexing_notes,
        )
        search_term = "so it be"

        response_1 = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
            },
        )
        html_1 = str(response_1.content)
        # if no ordering specified, all 10 links should include "&sort=asc"
        self.assertEqual(html_1.count("&sort=asc"), 10)

        # test that all query parameters are present in all 10 links
        query_keys_and_values = {
            "op": "contains",
            "keyword": search_term,
            "service": service.id,
            "genre": genre.id,
            "cantus_id": cantus_id,
            "mode": mode,
            "feast": feast.id,
            "position": position,
            "melodies": "true",
            "indexing_notes": indexing_notes,
            "indexing_notes_op": "starts_with",
        }

        response_2 = self.client.get(
            reverse("chant-search"),
            query_keys_and_values,
        )
        html_2 = str(response_2.content)

        for k, v in query_keys_and_values.items():
            # Generate URL-encoded parameter with + for spaces (how Django's urlencode works)
            v_str = str(v)
            encoded_param = urllib.parse.quote_plus(v_str)
            expected_query_param = f"{k}={encoded_param}"

            # Assert that it appears 10 times
            self.assertEqual(html_2.count(expected_query_param), 10)

        # Test search_bar in the same way
        response_3 = self.client.get(
            reverse("chant-search"),
            {
                "search_bar": search_term,
            },
        )
        html_3 = str(response_3.content)

        # Use quote_plus to encode with + for spaces
        encoded_search_term = urllib.parse.quote_plus(search_term)
        expected_search_param = f"search_bar={encoded_search_term}"

        # Assert that it appears 10 times
        self.assertEqual(html_3.count(expected_search_param), 10)

        # for each orderable column, check that 'asc' flips to 'desc', and vice versa
        orderings = (
            "siglum",
            "incipit",
            "service",
            "feast",
            "genre",
            "cantus_id",
            "mode",
            "has_fulltext",
            "has_melody",
            "has_image",
        )
        for ordering in orderings:
            response_asc = self.client.get(
                reverse("chant-search"),
                {
                    "search_bar": search_term,
                    "order": ordering,
                    "sort": "asc",
                },
            )
            html_asc = str(response_asc.content)
            # the expected substring should be found in the `href` attribute of the `a` tag
            # in the column header in question. Since the results are currently being ordered
            # by that column, sorted ascending, this link should switch the results to being
            # sorted descending.
            expected_substring = f"&order={ordering}&sort=desc"
            self.assertIn(expected_substring, html_asc)
            # when no `sort=` is specified, all 9 columns should contain a `sort=asc` in
            # their column header link. Since an ascending sorting _is_ specified for one
            # of the columns, that column should have switched from `sort=asc` to `sort=desc`
            self.assertEqual(html_asc.count("sort=asc"), 9)
            response_desc = self.client.get(
                reverse("chant-search"),
                {
                    "search_bar": search_term,
                    "order": ordering,
                    "sort": "desc",
                },
            )
            response_desc = self.client.get(
                reverse("chant-search"),
                {
                    "search_bar": search_term,
                    "order": ordering,
                    "sort": "desc",
                },
            )
            html_desc = str(response_desc.content)
            # the expected substring should be found in the `href` attribute of the `a` tag
            # in the column header in question. Since the results are currently being ordered
            # by that column, sorted descending, this link should switch the results to being
            # sorted ascending.
            expected_substring = f"&order={ordering}&sort=asc"
            self.assertIn(expected_substring, html_desc)

    def test_source_link_column(self):
        shelfmark = "Sigl-01"
        holding_institution = make_fake_institution(
            name="fake institution", siglum="AA-Bb"
        )
        source = make_fake_source(
            published=True, shelfmark=shelfmark, holding_institution=holding_institution
        )
        url = source.get_absolute_url()
        fulltext = "manuscript full text"
        search_term = "full"
        _ = make_fake_chant(source=source, manuscript_full_text_std_spelling=fulltext)
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        self.assertContains(
            response,
            f'<a href="{url}" title="{source.heading}">{source.short_heading}</a>',
            html=True,
        )

    def test_folio_column(self):
        source = make_fake_source(published=True)
        fulltext = "manuscript full text"
        search_term = "full"
        chant = make_fake_chant(
            source=source, manuscript_full_text_std_spelling=fulltext
        )
        folio = chant.folio
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        html = str(response.content)
        self.assertIn(folio, html)

    def test_feast_column(self):
        source = make_fake_source(published=True)
        feast = make_fake_feast()
        feast_name = feast.name
        feast_description = feast.description
        url = feast.get_absolute_url()
        fulltext = "manuscript full text"
        search_term = "full"
        make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
            feast=feast,
        )
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        self.assertContains(
            response,
            f'<a href="{url}" title="{feast_description}">{feast_name}</a>',
            html=True,
        )

    def test_service_column(self):
        source = make_fake_source(published=True)
        service = make_fake_service()
        service_name = service.name
        service_description = service.description
        url = service.get_absolute_url()
        fulltext = "manuscript full text"
        search_term = "full"
        make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
            service=service,
        )
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        self.assertContains(
            response,
            f'<a href="{url}" title="{service_description}">{service_name}</a>',
            html=True,
        )

    def test_genre_column(self):
        source = make_fake_source(published=True)
        genre = make_fake_genre()
        genre_name = genre.name
        genre_description = genre.description
        url = genre.get_absolute_url()
        fulltext = "manuscript full text"
        search_term = "full"
        make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
            genre=genre,
        )
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        self.assertContains(
            response,
            f'<a href="{url}" title="{genre_description}">{genre_name}</a>',
            html=True,
        )

    def test_position_column(self):
        source = make_fake_source(published=True)
        fulltext = "manuscript full text"
        search_term = "full"
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
        )
        position = chant.position
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        html = str(response.content)
        self.assertIn(position, html)

    def test_cantus_id_column(self):
        source = make_fake_source(published=True)
        fulltext = "manuscript full text"
        search_term = "full"
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
        )
        cantus_id = chant.cantus_id
        url = chant.get_ci_url()
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        self.assertContains(
            response, f'<a href="{url}" target="_blank">{cantus_id}</a>', html=True
        )

    def test_mode_column(self):
        source = make_fake_source(published=True)
        fulltext = "manuscript full text"
        search_term = "full"
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
        )
        mode = "this is the mode"  # not a representative value, but
        # single numerals are found elsewhere in the template
        chant.mode = mode
        chant.save()
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        html = str(response.content)
        self.assertIn(mode, html)

    def test_manuscript_full_text_column(self):
        source = make_fake_source(published=True)
        std_fulltext = "standard full text"
        ms_fulltext = "manuscript full text"
        search_term = "full"
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=std_fulltext,
            manuscript_full_text=ms_fulltext,
        )
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        html = str(response.content)
        self.assertIn(
            "\\xe2\\x9c\\x94",  # checkmark character
            html,
        )
        self.assertInHTML(
            '<span title="Chant record includes Manuscript Full Text">\\xe2\\x9c\\x94</span>',
            html,
        )

        chant.manuscript_full_text = None
        chant.save()
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        html = str(response.content)
        self.assertNotIn(
            "\\xe2\\x9c\\x94",  # checkmark character
            html,
        )

    def test_volpiano_column(self):
        source = make_fake_source(published=True)
        full_text = "standard full text"
        search_term = "full"
        volpiano = "1---h--j---k--h---m---m---l"
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=full_text,
            volpiano=volpiano,
        )
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        html = str(response.content)
        self.assertIn(
            "\\xe2\\x99\\xab",  # beamed eighth notes character
            html,
        )
        self.assertIn(
            '<span title="Chant record has Volpiano melody">\\xe2\\x99\\xab</span>',
            html,
        )
        chant.volpiano = None
        chant.save()
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        html = str(response.content)
        self.assertNotIn(
            "\\xe2\\x99\\xab",  # beamed eighth notes character
            html,
        )

    def test_image_link_column(self):
        source = make_fake_source(published=True)
        fulltext = "standard full text"
        search_term = "full"
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
        )
        image_link = "http://www.example.com/image_link"
        chant.image_link = image_link
        chant.save()
        response = self.client.get(
            reverse("chant-search"), {"keyword": search_term, "op": "contains"}
        )
        self.assertContains(
            response, f'<a href="{image_link}" target="_blank">Image</a>', html=True
        )

    def test_pagination(self):
        paginate_by = ChantSearchView.paginate_by
        full_pages = 2
        source = make_fake_source(published=True)
        for _ in range(paginate_by * full_pages):
            make_fake_chant(source=source)

        for page_num in range(1, full_pages + 1):
            response = self.client.get(reverse("chant-search"), {"page": page_num})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["is_paginated"])
            self.assertEqual(len(response.context["chants"]), paginate_by)

        random.seed(0)
        overflow = random.randint(1, paginate_by - 1)
        for _ in range(overflow):
            make_fake_chant(source=source)

        response = self.client.get(reverse("chant-search"), {"page": full_pages + 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["chants"]), overflow)

        response = self.client.get(reverse("chant-search"), {"page": "last"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["chants"]), overflow)

        for invalid_page in [-1, 0, "lst", full_pages + 2]:
            response = self.client.get(reverse("chant-search"), {"page": invalid_page})
            self.assertEqual(response.status_code, 404)


class ChantSearchMSViewTest(ChantPermissionsTestCase):
    def test_url_and_templates(self):
        source = make_fake_source()
        response = self.client.get(reverse("chant-search-ms", args=[source.id]))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "base.html")
        self.assertTemplateUsed(response, "chant_search.html")

    def test_url_without_trailing_slash_redirects(self):
        # Regression test: the URL pattern used to omit the trailing slash,
        # so a URL like /searchms/123/ (with a trailing slash, as commonly
        # typed/shared) would 404 instead of resolving.
        source = make_fake_source()
        url = reverse("chant-search-ms", args=[source.id])
        self.assertTrue(url.endswith("/"))
        response = self.client.get(url.rstrip("/"), follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "chant_search.html")

    def test_permissions(self) -> None:
        published_source = self.chants["published_chant"].source
        self.run_request_permissions_test(
            url=reverse("chant-search-ms", args=[published_source.id]),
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
        user_assigned_source = self.chants["user_assigned_chant"].source
        self.run_request_permissions_test(
            url=reverse("chant-search-ms", args=[user_assigned_source.id]),
            get_allowed_users=["user", "superuser", "global viewer"],
            post_allowed_users=[],
            test_name="User assigned source",
        )
        editor_assigned_source = self.chants["editor_assigned_chant"].source
        self.run_request_permissions_test(
            url=reverse("chant-search-ms", args=[editor_assigned_source.id]),
            get_allowed_users=["editor", "superuser", "global viewer"],
            post_allowed_users=[],
            test_name="Editor assigned source",
        )
        unassigned_source = self.chants["unassigned_chant"].source
        self.run_request_permissions_test(
            url=reverse("chant-search-ms", args=[unassigned_source.id]),
            get_allowed_users=["superuser", "global viewer"],
            post_allowed_users=[],
            test_name="Unassigned source",
        )

    def test_search_by_service(self):
        source = make_fake_source()
        service = make_fake_service()
        chant = make_fake_chant(source=source, service=service)
        search_term = service.id
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]), {"service": search_term}
        )
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_filter_by_genre(self):
        source = make_fake_source()
        genre = make_fake_genre()
        chant = make_fake_chant(source=source, genre=genre)
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]), {"genre": genre.id}
        )
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_search_by_cantus_id(self):
        source = make_fake_source()
        chant = make_fake_chant(source=source, cantus_id=faker.numerify("######"))
        search_term = get_random_search_term(chant.cantus_id)
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]), {"cantus_id": search_term}
        )
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_search_by_mode(self):
        source = make_fake_source()
        chant = make_fake_chant(source=source, mode=faker.numerify("#"))
        search_term = get_random_search_term(chant.mode)
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]), {"mode": search_term}
        )
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_search_by_differentia_id(self):
        source = make_fake_source()
        diff_db = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        chant = make_fake_chant(source=source, diff_db=diff_db)
        make_fake_chant(source=source)
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"differentia_id": diff_db.id},
        )
        listed_chants = response.context["chants"]
        self.assertEqual(len(listed_chants), 1)
        self.assertEqual(chant.id, listed_chants[0].id)

    def test_search_by_differentia_id_excludes_chants_with_other_differentiae(self):
        source = make_fake_source()
        diff_db_a = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        diff_db_b = Differentia.objects.create(differentia_id=faker.numerify("###b"))
        chant_a = make_fake_chant(source=source, diff_db=diff_db_a)
        make_fake_chant(source=source, diff_db=diff_db_b)
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"differentia_id": diff_db_a.id},
        )
        listed_chants = response.context["chants"]
        self.assertEqual(len(listed_chants), 1)
        self.assertEqual(chant_a.id, listed_chants[0].id)

    def test_search_by_differentia_id_no_matching_chants(self):
        source = make_fake_source()
        diff_db = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        make_fake_chant(source=source)  # not linked to diff_db
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"differentia_id": diff_db.id},
        )
        listed_chants = response.context["chants"]
        self.assertEqual(len(listed_chants), 0)

    def test_search_by_differentia_id_only_matches_within_source(self):
        source = make_fake_source()
        other_source = make_fake_source()
        diff_db = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        make_fake_chant(source=other_source, diff_db=diff_db)
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"differentia_id": diff_db.id},
        )
        listed_chants = response.context["chants"]
        self.assertEqual(len(listed_chants), 0)

    def test_search_by_differentia_id_non_numeric_value_is_ignored(self):
        source = make_fake_source()
        chant = make_fake_chant(source=source)
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"differentia_id": "not-a-valid-id"},
        )
        self.assertEqual(response.status_code, 200)
        listed_chants = response.context["chants"]
        self.assertEqual(len(listed_chants), 1)
        self.assertEqual(chant.id, listed_chants[0].id)

    def test_search_by_differentia_id_marks_advanced_search_active(self):
        source = make_fake_source()
        diff_db = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"differentia_id": diff_db.id},
        )
        self.assertTrue(response.context["advanced_search_active"])

    def test_search_by_differentia_id_populates_search_form_initial(self):
        source = make_fake_source()
        diff_db = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"differentia_id": diff_db.id},
        )
        search_form = response.context["search_form"]
        self.assertEqual(search_form.initial.get("differentia_id"), str(diff_db.id))

    def test_search_by_differentia_id_included_in_url_with_search_params(self):
        source = make_fake_source()
        diff_db = Differentia.objects.create(differentia_id=faker.numerify("###a"))
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"differentia_id": diff_db.id},
        )
        self.assertIn(
            f"differentia_id={diff_db.id}", response.context["url_with_search_params"]
        )

    def test_search_by_feast(self):
        source = make_fake_source()
        feast = make_fake_feast()
        chant = make_fake_chant(source=source, feast=feast)
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]), {"feast": feast.id}
        )
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_search_by_liturgical_function(self):
        source = make_fake_source()
        chant = make_fake_chant(source=source, liturgical_function=Chant.PROCESSIONAL)
        make_fake_chant(source=source, liturgical_function=Chant.HISTORIAE)
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"liturgical_function": Chant.PROCESSIONAL},
        )
        self.assertEqual(len(response.context["chants"]), 1)
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_search_by_position(self):
        source = make_fake_source(published=True)
        position = 1
        chant = make_fake_chant(source=source, position=position)
        make_fake_chant(source=source, position=2)
        search_term = "1"
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]), {"position": search_term}
        )
        listed_chants = response.context["chants"]
        self.assertEqual(len(listed_chants), 1)
        context_chant_id = listed_chants[0].id
        self.assertEqual(chant.id, context_chant_id)

    def test_filter_by_melody(self):
        source = make_fake_source()
        chant_with_melody = make_fake_chant(
            source=source,
            volpiano=make_fake_volpiano,
        )
        # Create a chant without melody that won't be in the result
        make_fake_chant(source=source, volpiano=None)
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]), {"melodies": "true"}
        )
        # only chants with melodies should be in the result
        self.assertEqual(len(response.context["chants"]), 1)
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(context_chant_id, chant_with_melody.id)

    def test_keyword_search_starts_with(self):
        source = make_fake_source()
        search_term = "quick"

        # We have three chants to make sure the result is only chant 1 where quick is the first word
        chant_1 = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling="quick brown fox jumps over the lazy dog",
        )
        make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling="brown fox jumps over the lazy dog",
        )
        make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling="lazy brown fox jumps quick over the dog",
        )
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "starts_with"},
        )
        self.assertEqual(len(response.context["chants"]), 1)
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant_1.id, context_chant_id)

    def test_keyword_search_contains(self):
        source = make_fake_source()
        search_term = "quick"
        chant_1 = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling="Quick brown fox jumps over the lazy dog",
        )
        # Make a chant that won't be returned by the search term
        make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling="brown fox jumps over the lazy dog",
        )
        chant_3 = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling="lazy brown fox jumps quickly over the dog",
        )
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        first_context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant_1.id, first_context_chant_id)
        second_context_chant_id = response.context["chants"][1].id
        self.assertEqual(chant_3.id, second_context_chant_id)

    def test_keyword_search_ends_with(self):
        source = make_fake_source()
        search_term = "dog"

        # We have three chants to make sure the result is only chant 1 where dog is the last word
        chant_1 = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling="quick brown fox jumps over the lazy dog",
        )
        make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling="quick brown fox jumps over the lazy",
        )
        make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling="quick brown dog jumps over the lazy fox",
        )
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "ends_with"},
        )
        self.assertEqual(len(response.context["chants"]), 1)
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant_1.id, context_chant_id)

    def test_indexing_notes_search_starts_with(self):
        source = make_fake_source()
        search_term = "quick"

        # We have three chants to make sure the result is only chant 1 where quick is the first word
        chant_1 = make_fake_chant(
            source=source,
            indexing_notes="quick brown fox jumps over the lazy dog",
        )
        make_fake_chant(
            source=source,
            indexing_notes="brown fox jumps over the lazy dog",
        )
        make_fake_chant(
            source=source,
            indexing_notes="lazy brown fox jumps quick over the dog",
        )
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"indexing_notes": search_term, "indexing_notes_op": "starts_with"},
        )
        self.assertEqual(len(response.context["chants"]), 1)
        context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant_1.id, context_chant_id)

    def test_indexing_notes_search_contains(self):
        source = make_fake_source()
        search_term = "quick"
        chant_1 = make_fake_chant(
            source=source,
            indexing_notes="Quick brown fox jumps over the lazy dog",
        )
        # Make a chant that won't be returned by the search term
        make_fake_chant(
            source=source,
            indexing_notes="brown fox jumps over the lazy dog",
        )
        chant_3 = make_fake_chant(
            source=source,
            indexing_notes="lazy brown fox jumps quickly over the dog",
        )
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"indexing_notes": search_term, "indexing_notes_op": "contains"},
        )
        first_context_chant_id = response.context["chants"][0].id
        self.assertEqual(chant_1.id, first_context_chant_id)
        second_context_chant_id = response.context["chants"][1].id
        self.assertEqual(chant_3.id, second_context_chant_id)

    def test_keyword_search_searching_all_fields(self):
        search_term = "brevity"
        includes_search_term = "brevity is the soul of wit"
        doesnt_include_search_term = "longevity is the soul of wit"
        source = make_fake_source()

        make_fake_chant(
            source=source,
            manuscript_full_text=includes_search_term,  # <== includes_search_term
            manuscript_full_text_std_spelling=doesnt_include_search_term,
        )

        make_fake_chant(
            source=source,
            manuscript_full_text=doesnt_include_search_term,
            manuscript_full_text_std_spelling=includes_search_term,  # <==
        )

        # some chants inherited from OldCantus have an incipit but no full-text -
        # we need to ensure these chants appear in the results
        chant_incipit = make_fake_chant(
            source=source,
        )
        Chant.objects.filter(id=chant_incipit.id).update(
            incipit=includes_search_term,  # <==
            manuscript_full_text=None,
            manuscript_full_text_std_spelling=None,
        )

        # This chant contains no search terms
        make_fake_chant(
            source=source,
            manuscript_full_text=doesnt_include_search_term,
            manuscript_full_text_std_spelling=doesnt_include_search_term,
        )

        response_starts_with = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "starts_with"},
        )
        self.assertEqual(len(response_starts_with.context["chants"]), 3)
        response_contains = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        self.assertEqual(len(response_contains.context["chants"]), 3)

    def test_order_by_incipit(self):
        source = make_fake_source(published=True)
        chant_1 = make_fake_chant(
            source=source, manuscript_full_text_std_spelling="higgledy"
        )
        chant_2 = make_fake_chant(
            source=source, manuscript_full_text_std_spelling="piggledy"
        )

        search_term = "iggl"

        response_ascending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "incipit",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "incipit",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_feast(self):
        source = make_fake_source(published=True)
        feast1 = make_fake_feast(name="A")
        feast2 = make_fake_feast(name="B")
        chant_1 = make_fake_chant(source=source, feast=feast1)
        chant_2 = make_fake_chant(source=source, feast=feast2)

        response_ascending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "order": "feast",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_feast = ascending_results[0].feast
        self.assertEqual(first_result_feast, chant_1.feast)
        last_result_feast = ascending_results[1].feast
        self.assertEqual(last_result_feast, chant_2.feast)

        response_descending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "order": "feast",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_feast = descending_results[0].feast
        self.assertEqual(first_result_feast, chant_2.feast)
        last_result_feast = descending_results[1].feast
        self.assertEqual(last_result_feast, chant_1.feast)

    def test_order_by_service(self):
        source = make_fake_source()
        # currently, service sort works by ID rather than by name
        service_1 = make_fake_service(name="A")
        service_2 = make_fake_service(name="B")
        chant_1 = make_fake_chant(
            service=service_1, manuscript_full_text_std_spelling="hocus", source=source
        )
        chant_2 = make_fake_chant(
            service=service_2, manuscript_full_text_std_spelling="pocus", source=source
        )

        search_term = "ocu"

        response_ascending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "service",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "service",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_genre(self):
        source = make_fake_source()
        # currently, genre sort works by ID rather than by name
        genre_1 = make_fake_genre(name="A")
        genre_2 = make_fake_genre(name="B")
        assert genre_1.id < genre_2.id
        chant_1 = make_fake_chant(
            genre=genre_1, manuscript_full_text_std_spelling="hocus", source=source
        )
        chant_2 = make_fake_chant(
            genre=genre_2, manuscript_full_text_std_spelling="pocus", source=source
        )

        search_term = "ocu"

        response_ascending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "genre",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "genre",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_cantus_id(self):
        source = make_fake_source()
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="isaac", cantus_id="121393", source=source
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="baal", cantus_id="196418", source=source
        )

        search_term = "aa"

        response_ascending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "cantus_id",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "cantus_id",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_mode(self):
        source = make_fake_source()
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="For thirdly he works it upon stretch with the forepaws extended",
            mode="1",
            source=source,
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="For fourthly he sharpens his paws by wood",
            mode="2",
            source=source,
        )

        search_term = "for"

        response_ascending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "mode",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "mode",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_ms_fulltext(self):
        source = make_fake_source()
        chant_1 = make_fake_chant(
            manuscript_full_text_std_spelling="this is a chant with a MS spelling fulltext",
            manuscript_full_text="this is a chant with a MS spelling fylltexte",
            source=source,
        )
        chant_2 = make_fake_chant(
            manuscript_full_text_std_spelling="this is a chant without",
            source=source,
        )
        chant_2.manuscript_full_text = ""
        chant_2.save()

        search_term = "s is a ch"

        response_ascending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "has_fulltext",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "has_fulltext",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_volpiano(self):
        source = make_fake_source()
        chant_1 = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling="this is a chant with volpiano",
            volpiano="1---d---d---a--a---a---e--f--e---d---4",
        )
        chant_2 = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling="this is a chant about parsley",
        )
        chant_2.volpiano = ""
        chant_2.save()

        search_term = "s is a ch"

        response_ascending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "has_melody",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "has_melody",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_by_image_link(self):
        source = make_fake_source()
        chant_1 = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling="this is a chant with a link",
            image_link="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        )
        chant_2 = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling="this is a chant without",
        )
        chant_2.image_link = ""
        chant_2.save()

        search_term = "a chant with"

        response_ascending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "has_image",
                "sort": "asc",
            },
        )
        ascending_results = response_ascending.context["chants"]
        first_result_incipit = ascending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_1.incipit)
        last_result_incipit = ascending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_2.incipit)

        response_descending = self.client.get(
            reverse("chant-search"),
            {
                "keyword": search_term,
                "op": "contains",
                "order": "has_image",
                "sort": "desc",
            },
        )
        descending_results = response_descending.context["chants"]
        first_result_incipit = descending_results[0].incipit
        self.assertEqual(first_result_incipit, chant_2.incipit)
        last_result_incipit = descending_results[1].incipit
        self.assertEqual(last_result_incipit, chant_1.incipit)

    def test_order_nulls_last(self):
        source = make_fake_source(published=True)
        feast = make_fake_feast(name="A")

        chant_with_feast = make_fake_chant(source=source, feast=feast)
        chant_without_feast = make_fake_chant(source=source, feast=None)

        # Ascending sort — null should be last
        response_asc = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "order": "feast",
                "sort": "asc",
            },
        )
        ascending_results = response_asc.context["chants"]
        self.assertIn(chant_with_feast, ascending_results)
        self.assertIn(chant_without_feast, ascending_results)

        self.assertEqual(ascending_results[0].feast, feast)
        self.assertIsNone(ascending_results[1].feast)

        # Descending sort — null should still be last
        response_desc = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "order": "feast",
                "sort": "desc",
            },
        )
        descending_results = response_desc.context["chants"]
        self.assertEqual(descending_results[0].feast, feast)
        self.assertIsNone(descending_results[1].feast)

    def test_column_header_links(self):
        # these are the 9 column headers users can order by:
        shelfmark = "glum-01"
        full_text = "this is a full text that begins with the search term"
        search_term = "this is a fu"
        service = make_fake_service()
        genre = make_fake_genre()
        cantus_id = make_random_string(6, "0123456789")
        mode = make_random_string(1, "0123456789*?")
        mel = make_fake_volpiano()
        image = faker.image_url()

        source = make_fake_source(shelfmark=shelfmark, published=True)

        # additional properties for which there are search fields
        feast = make_fake_feast()
        position = make_random_string(1)
        indexing_notes = "edited & revised"
        make_fake_chant(
            service=service,
            genre=genre,
            cantus_id=cantus_id,
            mode=mode,
            manuscript_full_text_std_spelling=full_text,
            volpiano=mel,
            image_link=image,
            source=source,
            feast=feast,
            position=position,
            indexing_notes=indexing_notes,
        )
        response_1 = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {
                "keyword": search_term,
            },
        )
        html_1 = str(response_1.content)
        # if no ordering specified, all 9 links should include "&sort=asc"
        self.assertEqual(html_1.count("&sort=asc"), 9)

        # test that all query parameters are present in all 9 links
        query_keys_and_values = {
            "op": "contains",
            "keyword": search_term,
            "service": service.id,
            "genre": genre.id,
            "cantus_id": cantus_id,
            "mode": mode,
            "feast": feast.id,
            "position": position,
            "melodies": "true",
            "indexing_notes": indexing_notes,
            "indexing_notes_op": "starts_with",
        }
        response_2 = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            query_keys_and_values,
        )
        html_2 = str(response_2.content)

        for k, v in query_keys_and_values.items():
            # Generate URL-encoded parameter with + for spaces (how Django's urlencode works)
            v_str = str(v)
            encoded_param = urllib.parse.quote_plus(v_str)
            expected_query_param = f"{k}={encoded_param}"

            # Assert that it appears 10 times
            self.assertEqual(html_2.count(expected_query_param), 9)
            self.assertEqual(html_2.count("sort=asc"), 9)

        # for each orderable column, check that 'asc' flips to 'desc', and vice versa
        orderings = (
            "incipit",
            "service",
            "genre",
            "cantus_id",
            "mode",
            "has_fulltext",
            "has_melody",
            "has_image",
        )
        for ordering in orderings:
            response_asc = self.client.get(
                reverse("chant-search-ms", args=[source.id]),
                {
                    "search_bar": search_term,
                    "order": ordering,
                    "sort": "asc",
                },
            )
            html_asc = str(response_asc.content)
            # the expected substring should be found in the `href` attribute of the `a` tag
            # in the column header in question. Since the results are currently being ordered
            # by that column, sorted ascending, this link should switch the results to being
            # sorted descending.
            expected_substring = f"&order={ordering}&sort=desc"
            self.assertIn(expected_substring, html_asc)
            # when no `sort=` is specified, all 7 columns should contain a `sort=asc` in
            # their column header link. Since an ascending sorting _is_ specified for one
            # of the columns, that column should have switched from `sort=asc` to `sort=desc`
            self.assertEqual(html_asc.count("sort=asc"), 8)
            response_desc = self.client.get(
                reverse("chant-search-ms", args=[source.id]),
                {
                    "search_bar": search_term,
                    "order": ordering,
                    "sort": "desc",
                },
            )
            response_desc = self.client.get(
                reverse("chant-search-ms", args=[source.id]),
                {
                    "search_bar": search_term,
                    "order": ordering,
                    "sort": "desc",
                },
            )
            html_desc = str(response_desc.content)
            # the expected substring should be found in the `href` attribute of the `a` tag
            # in the column header in question. Since the results are currently being ordered
            # by that column, sorted descending, this link should switch the results to being
            # sorted ascending.
            expected_substring = f"&order={ordering}&sort=asc"
            self.assertIn(expected_substring, html_desc)

    def test_source_link_column(self):
        shelfmark = "Sigl-01"
        source = make_fake_source(published=True, shelfmark=shelfmark)
        source_shelfmark = source.shelfmark
        url = source.get_absolute_url()
        fulltext = "manuscript full text"
        search_term = "full"
        make_fake_chant(source=source, manuscript_full_text_std_spelling=fulltext)
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        html = str(response.content)
        self.assertIn(shelfmark, html)
        self.assertIn(source_shelfmark, html)
        self.assertIn(url, html)
        self.assertIn(
            f'<a href="{url}" target="_blank">{source.short_heading}</a>', html
        )

    def test_folio_column(self):
        source = make_fake_source(published=True)
        fulltext = "manuscript full text"
        search_term = "full"
        chant = make_fake_chant(
            source=source, manuscript_full_text_std_spelling=fulltext
        )
        folio = chant.folio
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        html = str(response.content)
        self.assertIn(folio, html)

    def test_feast_column(self):
        source = make_fake_source(published=True)
        feast = make_fake_feast()
        feast_name = feast.name
        feast_description = feast.description
        url = feast.get_absolute_url()
        fulltext = "manuscript full text"
        search_term = "full"
        make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
            feast=feast,
        )
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        self.assertContains(
            response,
            f'<a href="{url}" title="{feast_description}">{feast_name}</a>',
            html=True,
        )

    def test_service_column(self):
        source = make_fake_source(published=True)
        service = make_fake_service()
        service_name = service.name
        service_description = service.description
        url = service.get_absolute_url()
        fulltext = "manuscript full text"
        search_term = "full"
        make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
            service=service,
        )
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        self.assertContains(
            response,
            f'<a href="{url}" title="{service_description}">{service_name}</a>',
            html=True,
        )

    def test_genre_column(self):
        source = make_fake_source(published=True)
        genre = make_fake_genre()
        genre_name = genre.name
        genre_description = genre.description
        url = genre.get_absolute_url()
        fulltext = "manuscript full text"
        search_term = "full"
        make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
            genre=genre,
        )
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        self.assertContains(
            response,
            f'<a href="{url}" title="{genre_description}">{genre_name}</a>',
            html=True,
        )

    def test_position_column(self):
        source = make_fake_source(published=True)
        fulltext = "manuscript full text"
        search_term = "full"
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
        )
        position = chant.position
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        html = str(response.content)
        self.assertIn(position, html)

    def test_cantus_id_column(self):
        source = make_fake_source(published=True)
        fulltext = "manuscript full text"
        search_term = "full"
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
        )
        cantus_id = chant.cantus_id
        url = chant.get_ci_url()
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        self.assertContains(
            response, f'<a href="{url}" target="_blank">{cantus_id}</a>', html=True
        )

    def test_mode_column(self):
        source = make_fake_source(published=True)
        fulltext = "manuscript full text"
        search_term = "full"
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
        )
        mode = "this is the mode"  # not a representative value, but
        # single numerals are found elsewhere in the template
        chant.mode = mode
        chant.save()
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        html = str(response.content)
        self.assertIn(mode, html)

    def test_manuscript_full_text_column(self):
        source = make_fake_source(published=True)
        std_fulltext = "standard full text"
        ms_fulltext = "manuscript full text"
        search_term = "full"
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=std_fulltext,
            manuscript_full_text=ms_fulltext,
        )
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        html = str(response.content)
        self.assertIn(
            "\\xe2\\x9c\\x94",  # checkmark character
            html,
        )
        self.assertIn(
            '<span title="Chant record includes Manuscript Full Text">\\xe2\\x9c\\x94</span>',
            html,
        )

        chant.manuscript_full_text = None
        chant.save()
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        html = str(response.content)
        self.assertNotIn(
            "\\xe2\\x9c\\x94",  # checkmark character
            html,
        )

    def test_volpiano_column(self):
        source = make_fake_source(published=True)
        full_text = "standard full text"
        search_term = "full"
        volpiano = "1---defg-e-cd"
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=full_text,
            volpiano=volpiano,
        )
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        html = str(response.content)
        self.assertIn(
            "\\xe2\\x99\\xab",  # beamed eighth notes character
            html,
        )
        self.assertIn(
            '<span title="Chant record has Volpiano melody">\\xe2\\x99\\xab</span>',
            html,
        )
        chant.volpiano = None
        chant.save()
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        html = str(response.content)
        self.assertNotIn(
            "\\xe2\\x99\\xab",  # beamed eighth notes character
            html,
        )

    def test_image_link_column(self):
        source = make_fake_source(published=True)
        fulltext = "standard full text"
        search_term = "full"
        chant = make_fake_chant(
            source=source,
            manuscript_full_text_std_spelling=fulltext,
        )
        image_link = "http://www.example.com/image_link"
        chant.image_link = image_link
        chant.save()
        response = self.client.get(
            reverse("chant-search-ms", args=[source.id]),
            {"keyword": search_term, "op": "contains"},
        )
        html = str(response.content)
        self.assertIn(image_link, html)
        self.assertIn(f'<a href="{image_link}" target="_blank">Image</a>', html)

    def test_pagination(self):
        paginate_by = ChantSearchMSView.paginate_by
        full_pages = 2
        source = make_fake_source(published=True)
        for _ in range(paginate_by * full_pages):
            make_fake_chant(source=source)

        url = reverse("chant-search-ms", args=[source.id])
        for page_num in range(1, full_pages + 1):
            response = self.client.get(url, {"page": page_num})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["is_paginated"])
            self.assertEqual(len(response.context["chants"]), paginate_by)

        random.seed(0)
        overflow = random.randint(1, paginate_by - 1)
        for _ in range(overflow):
            make_fake_chant(source=source)

        response = self.client.get(url, {"page": full_pages + 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["chants"]), overflow)

        response = self.client.get(url, {"page": "last"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["chants"]), overflow)

        for invalid_page in [-1, 0, "lst", full_pages + 2]:
            response = self.client.get(url, {"page": invalid_page})
            self.assertEqual(response.status_code, 404)


@patch("requests.get", mock_requests_get)
class ChantCreateViewTest(CustomAccessTestMixin, TestCase):
    source: ClassVar[Source]
    default_user = "user"

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.source = make_fake_source()
        cls.source.current_editors.add(cls.users["user"])
        cls.source.save()

    def test_permissions(self) -> None:
        self.run_request_permissions_test(
            url=reverse("chant-create", args=[self.source.id]),
            get_allowed_users=["user", "superuser"],
            post_allowed_users=["user", "superuser"],
            test_name="User assigned source",
        )
        editor_assigned_source = make_fake_source()
        editor_assigned_source.current_editors.add(self.users["editor"])
        editor_assigned_source.save()
        self.run_request_permissions_test(
            url=reverse("chant-create", args=[editor_assigned_source.id]),
            get_allowed_users=["editor", "superuser"],
            post_allowed_users=["editor", "superuser"],
            test_name="Editor assigned source",
        )

    def test_url_and_templates(self) -> None:
        source = self.source
        response_1 = self.client.get(reverse("chant-create", args=[source.id]))

        self.assertEqual(response_1.status_code, 200)
        self.assertTemplateUsed(response_1, "chant_create.html")
        self.assertTemplateUsed(response_1, "base.html")

    def test_create_chant(self) -> None:
        source = self.source
        response = self.client.post(
            reverse("chant-create", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "initial",
                "folio": "001r",
                "c_sequence": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, reverse("chant-create", args=[source.id]))
        chant = Chant.objects.get(source=source)
        self.assertEqual(chant.manuscript_full_text_std_spelling, "initial")

    def test_view_url_path(self) -> None:
        source = self.source
        response = self.client.get(f"/chant-create/{source.id}")
        self.assertEqual(response.status_code, 200)

    def test_gabc_entry_follows_source_segment(self) -> None:
        segment = make_fake_segment(id=settings.CHINESE_CATHOLIC_PLAINCHANT_SEGMENT_ID)
        url = reverse("chant-create", args=[self.source.pk])
        gabc = "name: 聖歌;\n%%\n(c4) Ky(f)ri(g)e(h) (::)\n"
        data = {
            "folio": "001r",
            "c_sequence": "1",
            "manuscript_full_text_std_spelling": "Kyrie",
            "gabc": gabc,
        }
        self.assertNotContains(self.client.get(url), 'name="gabc"')
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertIsNone(self.source.chant_set.get().gabc)

        self.source.segment_m2m.add(segment)
        self.assertContains(self.client.get(url), 'name="gabc"')
        data["c_sequence"] = "2"
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(self.source.chant_set.get(c_sequence=2).gabc, gabc)

    def test_context(self) -> None:
        """Test that correct source is in context"""
        source = self.source
        url = reverse("chant-create", args=[source.id])
        response = self.client.get(url)
        self.assertEqual(response.context["source"].id, source.id)

    def test_empty_fulltext(self) -> None:
        """post with correct source and empty full-text"""
        source = self.source
        url = reverse("chant-create", args=[source.id])
        response = self.client.post(
            url,
            data={
                "manuscript_full_text_std_spelling": "",
                "folio": "010r",
                "c_sequence": "1",
            },
        )

        self.assertFormError(
            response.context["form"],
            "manuscript_full_text_std_spelling",
            "This field is required.",
        )

    def test_nonexistent_source(self) -> None:
        """
        users should not be able to access Chant Create page for a source that doesn't exist
        """
        nonexistent_source_id = faker.numerify(
            "#####"
        )  # there's not supposed to be 5-digits source id
        with patch("requests.get", mock_requests_get):
            response = self.client.get(
                reverse("chant-create", args=[nonexistent_source_id])
            )
        self.assertEqual(response.status_code, 404)

    def test_repeated_seq(self) -> None:
        """post with a folio and seq that already exists in the source"""
        test_folio = "001r"
        # create some chants in the test source
        source = self.source
        for i in range(1, 5):
            make_fake_chant(
                source=source,
                manuscript_full_text=" ".join(faker.words(faker.random_int(3, 10))),
                folio=test_folio,
                c_sequence=i,
            )
        # post a chant with the same folio and seq
        url = reverse("chant-create", args=[source.id])
        fake_text = "this is also a fake but valid text"
        random.seed(0)
        response = self.client.post(
            url,
            data={
                "manuscript_full_text_std_spelling": fake_text,
                "folio": test_folio,
                "c_sequence": random.randint(1, 4),
            },
            follow=True,
        )
        form = response.context["form"]
        self.assertEqual(len(form.non_field_errors()), 1)
        self.assertRegex(
            form.non_field_errors()[0],
            r"^Folio 001r, sequence [1-4] is already used by chant \d+",
        )

    def test_volpiano_signal(self) -> None:
        source = self.source
        self.client.post(
            reverse("chant-create", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "ut queant lactose",
                "folio": "001r",
                "c_sequence": "1",
                # liquescents, to be converted to lowercase
                #                    vv v v v v v v
                "volpiano": "9abcdefg)A-B1C2D3E4F5G67?. yiz",
                #                      ^ ^ ^ ^ ^ ^ ^^^^^^^^
                # clefs, accidentals, etc., to be deleted
            },
        )
        chant_1 = Chant.objects.get(
            manuscript_full_text_std_spelling="ut queant lactose"
        )
        self.assertEqual(chant_1.volpiano, "9abcdefg)A-B1C2D3E4F5G67?. yiz")
        self.assertEqual(chant_1.volpiano_notes, "9abcdefg9abcdefg")
        self.client.post(
            reverse("chant-create", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "resonare foobaz",
                "folio": "001r",
                "c_sequence": "2",
                "volpiano": "abacadaeafagahaja",
            },
        )
        chant_2 = Chant.objects.get(manuscript_full_text_std_spelling="resonare foobaz")
        self.assertEqual(chant_2.volpiano, "abacadaeafagahaja")
        self.assertEqual(chant_2.volpiano_intervals, "1-12-23-34-45-56-67-78-8")

    def test_initial_values(self) -> None:
        # create a chant with a known folio, feast, service, c_sequence and image_link
        source: Source = self.source
        folio: str = "001r"
        sequence: int = 1
        feast: Feast = make_fake_feast()
        service: Service = make_fake_service()
        image_link: str = "https://www.youtube.com/watch?v=9bZkp7q19f0"
        self.client.post(
            reverse("chant-create", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "this is a bog standard manuscript textful spelling",
                "folio": folio,
                "c_sequence": str(sequence),
                "feast": feast.id,
                "service": service.id,
                "image_link": image_link,
            },
        )
        # when we request the Chant Create page, the same folio, feast, service and image_link should
        # be preselected, and c_sequence should be incremented by 1.
        response = self.client.get(
            reverse("chant-create", args=[source.id]),
        )

        observed_initial_folio: int = response.context["form"].initial["folio"]
        with self.subTest(subtest="test initial value of folio field"):
            self.assertEqual(observed_initial_folio, folio)

        observed_initial_feast: int = response.context["form"].initial["feast"]
        with self.subTest(subtest="test initial value of feast feild"):
            self.assertEqual(observed_initial_feast, feast.id)

        observed_initial_service: int = response.context["form"].initial["service"]
        with self.subTest(subtest="test initial value of service field"):
            self.assertEqual(observed_initial_service, service.id)

        observed_initial_sequence: int = response.context["form"].initial["c_sequence"]
        with self.subTest(subtest="test initial value of c_sequence field"):
            self.assertEqual(observed_initial_sequence, sequence + 1)

        observed_initial_image: int = response.context["form"].initial["image_link"]
        with self.subTest(subtest="test initial value of image_link field"):
            self.assertEqual(observed_initial_image, image_link)

    def test_initial_sequence_after_renumbering(self) -> None:
        # see https://github.com/DDMAL/CantusDB/issues/2272: after chants on a
        # folio are renumbered, the most recently edited chant's sequence + 1
        # may already be taken
        source: Source = self.source
        chants = [
            make_fake_chant(source=source, folio="001v", c_sequence=seq)
            for seq in range(1, 11)
        ]
        # renumber chant 8 -> 9, 9 -> 10, 10 -> 11, editing chant 8 last
        for chant in reversed(chants[7:]):
            chant.c_sequence += 1
            chant.save()
        response = self.client.get(reverse("chant-create", args=[source.id]))
        self.assertEqual(response.context["form"].initial["folio"], "001v")
        self.assertEqual(response.context["form"].initial["c_sequence"], 12)

        # if latest_seq + 1 is free, it is still suggested
        # (make chant 7 the most recently updated; 8 is now free)
        Chant.objects.filter(pk=chants[6].pk).update(
            date_updated=timezone.now() + timedelta(minutes=1)
        )
        response = self.client.get(reverse("chant-create", args=[source.id]))
        self.assertEqual(response.context["form"].initial["c_sequence"], 8)

    def test_initial_sequence_without_folio(self) -> None:
        # a latest chant without a folio pre-fills "001r", so collisions
        # should be checked against chants on "001r"
        source: Source = self.source
        make_fake_chant(source=source, folio="001r", c_sequence=1)
        make_fake_chant(source=source, folio="001r", c_sequence=2)
        chant_without_folio = make_fake_chant(source=source, c_sequence=1)
        # make_fake_chant fills in a random folio when none is given
        Chant.objects.filter(pk=chant_without_folio.pk).update(
            folio=None, date_updated=timezone.now() + timedelta(minutes=1)
        )
        response = self.client.get(reverse("chant-create", args=[source.id]))
        self.assertEqual(response.context["form"].initial["folio"], "001r")
        self.assertEqual(response.context["form"].initial["c_sequence"], 3)

    def test_suggested_chant_buttons(self) -> None:
        source: Source = self.source
        response_empty_source = self.client.get(
            reverse("chant-create", args=[source.id]),
        )
        with self.subTest(
            test="Ensure no suggestions displayed when there is no previous chant"
        ):
            self.assertNotContains(
                response_empty_source, "Suggestions based on previous chant:"
            )

        # Make a chant to serve as the previous chant
        make_fake_chant(cantus_id="001010", source=source)
        response_after_previous_chant = self.client.get(
            reverse("chant-create", args=[source.id]),
        )
        suggested_chants = response_after_previous_chant.context["suggested_chants"]
        with self.subTest(
            test="Ensure suggested chant suggestions present when previous chant exists"
        ):
            self.assertContains(
                response_after_previous_chant, "Suggestions based on previous chant:"
            )
            self.assertIsNotNone(suggested_chants)
            self.assertEqual(len(suggested_chants), 5)

        # Make a chant with a rare cantus_id to serve as the previous chant
        make_fake_chant(cantus_id="a07763", source=source)
        response_after_rare_chant = self.client.get(
            reverse("chant-create", args=[source.id]),
        )
        with self.subTest(
            test="When previous chant has no suggested chants, ensure no suggestions are displayed"
        ):
            self.assertContains(
                response_after_rare_chant, "Suggestions based on previous chant:"
            )
            self.assertContains(
                response_after_rare_chant, "Sorry! No suggestions found."
            )
            self.assertIsNone(response_after_rare_chant.context["suggested_chants"])

    def test_invalid_text_warns_but_saves(self) -> None:
        """
        Creating a chant with invalid text (either invalid characters or
        unmatched brackets) should not be blocked. The chant is created and the
        user is shown a non-blocking warning message rather than a form error
        (see #1681).
        """
        invalid_texts = [
            ("invalid characters", "this is a ch@nt t%xt with inv&lid ch!ra+ers"),
            ("unmatched brackets", "this is a chant with [ unmatched brackets"),
            ("line break", "this is a chant\nsplit over two lines"),
        ]
        for c_sequence, (description, invalid_text) in enumerate(
            invalid_texts, start=1
        ):
            with self.subTest(description):
                source = self.source
                response = self.client.post(
                    reverse("chant-create", args=[source.id]),
                    {
                        "manuscript_full_text_std_spelling": invalid_text,
                        "folio": "001r",
                        "c_sequence": c_sequence,
                    },
                )
                # The chant is created (redirect) rather than the form being
                # re-rendered with an error.
                self.assertEqual(response.status_code, 302)
                self.assertTrue(
                    Chant.objects.filter(
                        source=source,
                        manuscript_full_text_std_spelling=invalid_text,
                    ).exists()
                )
                # ...and a non-blocking warning was shown.
                message_levels = [m.level for m in get_messages(response.wsgi_request)]
                self.assertIn(message_constants.WARNING, message_levels)

    def test_conforming_text_saves_without_warning(self) -> None:
        """
        The counterpart to ``test_invalid_text_warns_but_saves``: text that
        follows the entry protocols must not warn, or the warning is noise.
        This includes the asterisk that ends an incipit, which is allowed even
        though the syllabifier itself treats it as a disallowed character (see
        DDMAL/volpiano-display-utilities#17 and #1674).
        """
        valid_texts = [
            ("plain text", "Plena sum"),
            ("incipit asterisk", "Plena sum* ecce"),
            ("matched brackets", "Plena sum [ecce] iam"),
        ]
        for c_sequence, (description, valid_text) in enumerate(valid_texts, start=1):
            with self.subTest(description):
                response = self.client.post(
                    reverse("chant-create", args=[self.source.id]),
                    {
                        "manuscript_full_text_std_spelling": valid_text,
                        "folio": "002r",
                        "c_sequence": c_sequence,
                    },
                )
                self.assertEqual(response.status_code, 302)
                self.assertTrue(
                    Chant.objects.filter(
                        source=self.source,
                        manuscript_full_text_std_spelling=valid_text,
                    ).exists()
                )
                message_levels = [m.level for m in get_messages(response.wsgi_request)]
                self.assertNotIn(message_constants.WARNING, message_levels)

    def test_spelling_warning_rules_do_not_block_saving(self) -> None:
        source = self.source
        cases = (
            ("Plena {sum}", "Plena [sum]", False, 2),
            ("Plena [sum]", "Plena {sum}. ecce*", False, 0),
            ("Ora pro nobis. Ut digni.", "", False, 0),
            ("Plena {sum}", "Plena [sum]", True, 0),
        )
        for sequence, (standard, source_text, confirmed, warning_count) in enumerate(
            cases, start=1
        ):
            with self.subTest(
                standard=standard, source_text=source_text, confirmed=confirmed
            ):
                data = {
                    "manuscript_full_text_std_spelling": standard,
                    "manuscript_full_text": source_text,
                    "folio": "010r",
                    "c_sequence": sequence,
                }
                if confirmed:
                    data["confirm_invalid_text"] = "1"
                response = self.client.post(
                    reverse("chant-create", args=[source.id]), data, follow=True
                )
                chant = Chant.objects.get(
                    source=source, folio="010r", c_sequence=sequence
                )
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.redirect_chain)
                self.assertEqual(chant.manuscript_full_text_std_spelling, standard)
                self.assertEqual(chant.manuscript_full_text, source_text)
                warnings = [
                    str(m)
                    for m in get_messages(response.wsgi_request)
                    if m.level == message_constants.WARNING
                ]
                self.assertEqual(len(warnings), warning_count)
                if warning_count:
                    self.assertTrue(
                        any("standardized spelling" in message for message in warnings)
                    )
                    self.assertTrue(
                        any("source spelling" in message for message in warnings)
                    )

    def test_invalid_text_confirmed_suppresses_warning(self) -> None:
        """
        The create page has the same "Save anyway" flow as the edit pages: once
        the user has acknowledged the warning (which posts
        ``confirm_invalid_text=1``), the chant is created without repeating the
        warning as a message (see #1681).
        """
        invalid_text = "this is a ch@nt"
        response = self.client.post(
            reverse("chant-create", args=[self.source.id]),
            {
                "manuscript_full_text_std_spelling": invalid_text,
                "folio": "003r",
                "c_sequence": 1,
                "confirm_invalid_text": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Chant.objects.filter(
                source=self.source,
                manuscript_full_text_std_spelling=invalid_text,
            ).exists()
        )
        message_levels = [m.level for m in get_messages(response.wsgi_request)]
        self.assertNotIn(message_constants.WARNING, message_levels)


class ValidateChantTextViewTest(TestCase):
    """
    Tests for the `validate-chant-text` JSON endpoint that backs the
    "Save anyway?" confirmation dialog (see #1681).
    """

    def setUp(self) -> None:
        self.user = make_fake_user()
        self.client.force_login(self.user)

    def test_requires_login(self) -> None:
        self.client.logout()
        response = self.client.post(
            reverse("validate-chant-text"),
            {"manuscript_full_text_std_spelling": "Plena sum"},
        )
        self.assertEqual(response.status_code, 302)

    def test_valid_text_reports_no_problems(self) -> None:
        response = self.client.post(
            reverse("validate-chant-text"),
            {"manuscript_full_text_std_spelling": "Plena sum"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["problems"], [])

    def test_invalid_characters_are_marked(self) -> None:
        response = self.client.post(
            reverse("validate-chant-text"),
            {"manuscript_full_text_std_spelling": "this is a ch@nt"},
        )
        problems = response.json()["problems"]
        self.assertEqual(len(problems), 1)
        problem = problems[0]
        self.assertEqual(problem["field"], "manuscript_full_text_std_spelling")
        self.assertEqual(problem["kind"], "invalid_characters")
        # The offending character is wrapped in <mark> so the UI can show
        # exactly where the problem is.
        self.assertIn("<mark>@</mark>", problem["marked_html"])

    def test_spelling_brackets_are_marked(self) -> None:
        for field, text, marked in (
            (
                "manuscript_full_text",
                "Plena [sum]",
                "Plena <mark>[</mark>sum<mark>]</mark>",
            ),
            (
                "manuscript_full_text_std_spelling",
                "Plena {sum}",
                "Plena <mark>{</mark>sum<mark>}</mark>",
            ),
        ):
            with self.subTest(field=field):
                response = self.client.post(
                    reverse("validate-chant-text"), {field: text}
                )
                problems = response.json()["problems"]
                self.assertEqual(len(problems), 1)
                self.assertEqual(problems[0]["field"], field)
                self.assertEqual(problems[0]["kind"], "invalid_characters")
                self.assertEqual(problems[0]["marked_html"], marked)
                for char in text:
                    if char in "[]{}":
                        self.assertIn(f'"{char}"', problems[0]["message"])

    def test_spelling_protocol_characters_are_allowed(self) -> None:
        for field, text in (
            ("manuscript_full_text", "Plena {sum}. ecce*"),
            ("manuscript_full_text_std_spelling", "Plena [sum]. ecce*"),
            ("manuscript_full_text", ""),
            ("manuscript_full_text_std_spelling", ""),
            ("manuscript_syllabized_full_text", "Ple-na [sum] {ec-ce}"),
        ):
            with self.subTest(field=field, text=text):
                response = self.client.post(
                    reverse("validate-chant-text"), {field: text}
                )
                self.assertEqual(response.json()["problems"], [])

    def test_period_is_allowed_in_standard_spelling(self) -> None:
        response = self.client.post(
            reverse("validate-chant-text"),
            {"manuscript_full_text_std_spelling": "Plena sum."},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["problems"], [])

    def test_period_does_not_hide_other_problems(self) -> None:
        for field, opening, closing in (
            ("manuscript_full_text", "[", "]"),
            ("manuscript_full_text_std_spelling", "{", "}"),
        ):
            with self.subTest(field=field):
                response = self.client.post(
                    reverse("validate-chant-text"),
                    {field: f"Plena. {opening}sum{closing} @ <script>"},
                )
                problems = response.json()["problems"]
                self.assertEqual(len(problems), 1)
                problem = problems[0]
                self.assertEqual(problem["kind"], "invalid_characters")
                self.assertEqual(
                    problem["marked_html"],
                    f"Plena. <mark>{opening}</mark>sum<mark>{closing}</mark> "
                    "<mark>@</mark> <mark>&lt;</mark>script<mark>&gt;</mark>",
                )
                self.assertNotIn("<script>", problem["marked_html"])
                self.assertNotIn('"."', problem["message"])

    def test_spelling_rules_keep_structural_warnings(self) -> None:
        for field, text, marked in (
            ("manuscript_full_text", "Plena. [ sum", "<mark>[</mark>"),
            (
                "manuscript_full_text_std_spelling",
                "Plena. [ ecce {sum}",
                "<mark>{</mark>",
            ),
        ):
            with self.subTest(field=field):
                response = self.client.post(
                    reverse("validate-chant-text"), {field: text}
                )
                problems = response.json()["problems"]
                self.assertEqual(
                    [p["kind"] for p in problems], ["invalid_characters", "structural"]
                )
                self.assertIn(marked, problems[0]["marked_html"])
                self.assertIn('"["', problems[1]["message"])

    def test_marked_html_escapes_input(self) -> None:
        response = self.client.post(
            reverse("validate-chant-text"),
            {"manuscript_full_text_std_spelling": "ch@nt <script>"},
        )
        marked_html = response.json()["problems"][0]["marked_html"]
        # Angle brackets are themselves invalid characters, so they are escaped
        # (and marked) rather than passed through as raw HTML.
        self.assertNotIn("<script>", marked_html)
        self.assertIn("&lt;", marked_html)
        self.assertIn("&gt;", marked_html)

    def test_unmatched_bracket_is_structural(self) -> None:
        response = self.client.post(
            reverse("validate-chant-text"),
            {"manuscript_full_text_std_spelling": "chant with [ unmatched"},
        )
        problems = response.json()["problems"]
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0]["kind"], "structural")
        # The offending word is quoted so its boundaries are clear.
        self.assertIn('"["', problems[0]["message"])

    def test_incipit_asterisk_is_allowed(self) -> None:
        """
        The syllabifier's own character set rejects the asterisk, but CantusDB
        allows it to mark the end of an incipit -- it governs neither
        syllabification nor alignment, and the aligner strips it. Warning about
        it would put a warning on a large share of existing chants (see
        DDMAL/volpiano-display-utilities#17 and #1674).
        """
        response = self.client.post(
            reverse("validate-chant-text"),
            {"manuscript_full_text_std_spelling": "Plena sum* ecce"},
        )
        self.assertEqual(response.json()["problems"], [])

    def test_line_break_is_named_and_marked(self) -> None:
        """
        A line break has no glyph, so listing it verbatim would name nothing
        and marking it would highlight nothing. It is named in the message and
        given a stand-in glyph in the marked echo instead.
        """
        response = self.client.post(
            reverse("validate-chant-text"),
            {"manuscript_full_text_std_spelling": "Plena\nsum"},
        )
        problems = response.json()["problems"]
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0]["kind"], "invalid_characters")
        self.assertIn("line break", problems[0]["message"])
        self.assertIn("<mark>", problems[0]["marked_html"])

    def test_both_problems_are_reported_for_one_field(self) -> None:
        """
        Disallowed characters used to short-circuit the check, hiding any
        structural problem behind them. Both are reported now.
        """
        response = self.client.post(
            reverse("validate-chant-text"),
            {"manuscript_full_text_std_spelling": "a ch@nt with [ unmatched"},
        )
        problems = response.json()["problems"]
        self.assertEqual(
            [p["kind"] for p in problems], ["invalid_characters", "structural"]
        )
        self.assertTrue(
            all(p["field"] == "manuscript_full_text_std_spelling" for p in problems)
        )

    def test_syllabized_field_is_checked_as_presyllabified(self) -> None:
        """
        The syllabified field holds text whose hyphens are already syllable
        boundaries, so it is checked differently from the unsyllabified fields:
        the same text can be a problem in one and not the other.
        """
        text = "lore-m [ i-psum"
        response = self.client.post(
            reverse("validate-chant-text"),
            {
                "manuscript_full_text_std_spelling": text,
                "manuscript_syllabized_full_text": text,
            },
        )
        problems = response.json()["problems"]
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0]["field"], "manuscript_full_text_std_spelling")
        self.assertEqual(problems[0]["kind"], "structural")

    def test_text_past_the_length_cap_is_not_checked(self) -> None:
        """
        Only the first ``MAX_CHECKED_TEXT_LENGTH`` characters are checked, to
        bound the work per request. The save path shares the cap (both go
        through ``find_chant_text_problems``), so the two can't disagree about
        whether an over-long text has a problem.
        """
        text = "Plena sum " * (MAX_CHECKED_TEXT_LENGTH // 10) + "ch@nt"
        self.assertGreater(len(text), MAX_CHECKED_TEXT_LENGTH)
        response = self.client.post(
            reverse("validate-chant-text"),
            {"manuscript_full_text_std_spelling": text},
        )
        self.assertEqual(response.json()["problems"], [])
        self.assertEqual(find_chant_text_problems(text), [])

    def test_only_fields_present_are_checked(self) -> None:
        response = self.client.post(
            reverse("validate-chant-text"),
            {
                "manuscript_full_text_std_spelling": "this is a ch@nt",
                "manuscript_full_text": "Plena sum",
                "manuscript_syllabized_full_text": "Ple-na sum",
            },
        )
        problems = response.json()["problems"]
        reported_fields = {p["field"] for p in problems}
        self.assertEqual(reported_fields, {"manuscript_full_text_std_spelling"})


class CISearchViewTest(TestCase):

    def test_valid_search_term(self):
        with patch("requests.get", mock_requests_get):
            response = self.client.get(reverse("ci-search", args=["qui est"]))

        self.assertEqual(response.status_code, 200)
        context = response.context
        self.assertIn("results", context)
        self.assertFalse(context["ci_error"])

        results_zip = context["results"]

        self.assertEqual(len(results_zip), 50)
        first_result = results_zip[0]
        self.assertEqual(first_result[0], "001774")
        self.assertEqual(
            first_result[2],
            "Caro et sanguis non revelavit tibi sed pater meus qui est in caelis",
        )

        second_result = results_zip[1]
        self.assertEqual(second_result[0], "002191")
        self.assertEqual(
            second_result[2],
            "Dicebat Jesus turbis Judaeorum et principibus sacerdotum qui est ex deo verba dei audit responderunt Judaei et dixerunt ei nonne bene dicimus nos quia Samaritanus es tu et daemonium habes respondit Jesus ego daemonium non habeo sed honorifico patrem meum et vos inhonorastis me",
        )

    def test_invalid_search_term(self):
        with patch("requests.get", mock_requests_get):
            response = self.client.get(reverse("ci-search", args=["123xyz"]))

        self.assertEqual(response.status_code, 200)
        context = response.context
        self.assertTrue(context["ci_error"])
        self.assertEqual(list(context["results"]), [])

    def test_server_error(self):
        with patch("requests.get", mock_requests_get):
            response = self.client.get(reverse("ci-search", args=["server_error"]))

        self.assertEqual(response.status_code, 200)
        context = response.context
        self.assertTrue(context["ci_error"])
        self.assertEqual(list(context["results"]), [])

    def test_valid_search_term_no_matches(self):
        # CI returns [] for a valid term with no matches
        with patch("requests.get", mock_requests_get):
            response = self.client.get(reverse("ci-search", args=["no_match"]))

        self.assertEqual(response.status_code, 200)
        context = response.context
        self.assertFalse(context["ci_error"])
        self.assertEqual(list(context["results"]), [])


class ChantDeleteViewTest(ChantPermissionsTestCase):
    default_user = "superuser"

    def test_context(self):
        chant = make_fake_chant()
        response = self.client.get(reverse("chant-delete", args=[chant.id]))
        self.assertEqual(chant, response.context["object"])

    def test_url_and_templates(self):
        chant = make_fake_chant()

        response = self.client.get(reverse("chant-delete", args=[chant.id]))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "chant_delete.html")

        response = self.client.get(reverse("chant-delete", args=[chant.id + 100]))
        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, "404.html")

    def test_existing_chant(self):
        chant = make_fake_chant()
        response = self.client.post(reverse("chant-delete", args=[chant.id]))
        self.assertEqual(response.status_code, 302)

    def test_non_existing_chant(self):
        chant = make_fake_chant()
        response = self.client.post(reverse("chant-delete", args=[chant.id + 100]))
        self.assertEqual(response.status_code, 404)

    def test_permissions(self) -> None:
        self.run_request_permissions_test(
            url=reverse("chant-delete", args=[self.chants["unassigned_chant"].id]),
            get_allowed_users=["superuser"],
            post_allowed_users=["superuser"],
            test_name="Chant in unassigned source",
        )
        self.run_request_permissions_test(
            url=reverse("chant-delete", args=[self.chants["user_assigned_chant"].id]),
            get_allowed_users=["user", "superuser"],
            post_allowed_users=["user", "superuser"],
            test_name="Chant in user assigned source",
        )
        self.run_request_permissions_test(
            url=reverse("chant-delete", args=[self.chants["editor_assigned_chant"].id]),
            get_allowed_users=["editor", "superuser"],
            post_allowed_users=["editor", "superuser"],
            test_name="Chant in editor assigned source",
        )

    def test_returns_to_the_folio_after_deleting(self):
        # #1974
        source = make_fake_source()
        chant = make_fake_chant(source=source, folio="003v")
        make_fake_chant(source=source, folio="003v")
        response = self.client.post(reverse("chant-delete", args=[chant.id]))
        self.assertRedirects(
            response,
            reverse("browse-chants", args=[source.id]) + "?folio=003v",
            fetch_redirect_response=False,
        )

    def test_goes_to_browse_chants_when_the_folio_is_now_empty(self):
        source = make_fake_source()
        chant = make_fake_chant(source=source, folio="003v")
        make_fake_chant(source=source, folio="004r")
        response = self.client.post(reverse("chant-delete", args=[chant.id]))
        self.assertRedirects(
            response,
            reverse("browse-chants", args=[source.id]),
            fetch_redirect_response=False,
        )

    def test_goes_to_the_source_after_deleting_its_last_chant(self):
        source = make_fake_source()
        chant = make_fake_chant(source=source)
        response = self.client.post(reverse("chant-delete", args=[chant.id]))
        self.assertRedirects(
            response,
            reverse("source-detail", args=[source.id]),
            fetch_redirect_response=False,
        )


class ChantViewHelpersTest(TestCase):
    """
    Tests for the helper functions defined in views.chant
    """

    @classmethod
    def setUpTestData(cls):
        cls.feasts = [make_fake_feast() for _ in range(4)]

    def test_get_feast_selector_options(self) -> None:
        with self.subTest("r/v foliation"):
            source = make_fake_source()
            feasts = self.feasts
            # Create chants for feasts[0] for range 001v, A001v
            for folio in ["A001v", "001v"]:
                make_fake_chant(source=source, folio=folio, feast=feasts[0])
            # Create chants for feasts[1] for range 001r, 002r
            for folio in ["001r", "002r"]:
                make_fake_chant(source=source, folio=folio, feast=feasts[1])
            # Create chants for feasts[2] for range 002r-002v, 003v
            for folio in ["002r", "002v", "003v"]:
                make_fake_chant(source=source, folio=folio, feast=feasts[2])
            # Create a chant on 003r with no feast that should show up in no ranges
            make_fake_chant(source=source, folio="003r", feast=None)
            feast_selector_options = get_feast_selector_options(source)
            expected_result = [
                (feasts[1].id, feasts[1].name, "001r, 002r"),
                (feasts[0].id, feasts[0].name, "001v, A001v"),
                (feasts[2].id, feasts[2].name, "002r-002v, 003v"),
            ]
            self.assertEqual(feast_selector_options, expected_result)
        with self.subTest("Foliation with numbers only"):
            source = make_fake_source()
            feasts = self.feasts
            # Create chants for feasts[0] for range 002-004
            for folio in ["002", "003", "004"]:
                make_fake_chant(source=source, folio=folio, feast=feasts[0])
            # Create chants for feasts[1] for range 001, 003
            for folio in ["001", "003"]:
                make_fake_chant(source=source, folio=folio, feast=feasts[1])
            feast_selector_options = get_feast_selector_options(source)
            expected_result = [
                (feasts[1].id, feasts[1].name, "001, 003"),
                (feasts[0].id, feasts[0].name, "002-004"),
            ]
            self.assertEqual(feast_selector_options, expected_result)
        with self.subTest("Unnumbered folios"):
            source = make_fake_source()
            feasts = self.feasts
            # Create chants for feasts[0] for folios 003v-003w, 004v
            for folio in ["003v", "003w", "004v"]:
                make_fake_chant(source=source, folio=folio, feast=feasts[0])
            # Create chants for feasts[1] for folios 002r-002x
            for folio in ["002r", "002x"]:
                make_fake_chant(source=source, folio=folio, feast=feasts[1])
            # Create chants for feasts[2] for folios 003w-004r
            for folio in ["003w", "004r"]:
                make_fake_chant(source=source, folio=folio, feast=feasts[2])
            # Create chants for feasts[3] for folios 003w-003x
            for folio in ["003x", "003w"]:
                make_fake_chant(source=source, folio=folio, feast=feasts[3])
            feast_selector_options = get_feast_selector_options(source)
            expected_result = [
                (feasts[1].id, feasts[1].name, "002r-002x"),
                (feasts[0].id, feasts[0].name, "003v-003w, 004v"),
                (feasts[3].id, feasts[3].name, "003w-003x"),
                (feasts[2].id, feasts[2].name, "003w-004r"),
            ]
            self.assertEqual(feast_selector_options, expected_result)
        with self.subTest("Unexpected folio numbers"):
            # This subTest ensures that unexpected folio numbers (say,
            # a something like "00q1r") are added correctly to ranges.
            source = make_fake_source()
            feasts = self.feasts
            # Create chants for feasts[0] with a normal range (001r-002r)
            for folio in ["001r", "001v", "002r"]:
                make_fake_chant(source=source, folio=folio, feast=feasts[0])
            # Create chants for feasts[1] with an unexpected folio number (00q1r)
            # and expected folio numbers
            for folio in ["00q1r", "002v", "003r"]:
                make_fake_chant(source=source, folio=folio, feast=feasts[1])
            # Create chants for feasts[2] with only unexpected folio numbers
            for folio in ["00q2r", "00q3", "X00q3"]:
                make_fake_chant(source=source, folio=folio, feast=feasts[2])
            feast_selector_options = get_feast_selector_options(source)
            expected_result = [
                (feasts[0].id, feasts[0].name, "001r-002r"),
                (feasts[1].id, feasts[1].name, "002v-003r, 00q1r"),
                (feasts[2].id, feasts[2].name, "00q2r, 00q3, X00q3"),
            ]
            self.assertEqual(feast_selector_options, expected_result)

    def test_get_feast_selector_options_skips_null_and_empty_folios(self) -> None:
        # Regression test for #2227: a chant with a feast assigned but a null or
        # empty folio must not crash the feast selector. create_folio_ranges
        # indexes into each folio string, so None/"" would previously raise.
        source = make_fake_source()
        feasts = self.feasts
        # feasts[0]: valid folios alongside an empty-folio and a null-folio chant.
        for folio in ["001r", "002r"]:
            make_fake_chant(source=source, folio=folio, feast=feasts[0])
        make_fake_chant(source=source, folio="", feast=feasts[0])
        # make_fake_chant substitutes a random folio for None, so set it directly.
        null_folio_chant = make_fake_chant(source=source, feast=feasts[0])
        Chant.objects.filter(pk=null_folio_chant.pk).update(folio=None)
        # feasts[1]: only a null-folio chant, so it should be omitted entirely.
        feast_without_folios_chant = make_fake_chant(source=source, feast=feasts[1])
        Chant.objects.filter(pk=feast_without_folios_chant.pk).update(folio=None)

        feast_selector_options = get_feast_selector_options(source)

        self.assertEqual(
            feast_selector_options,
            [(feasts[0].id, feasts[0].name, "001r, 002r")],
        )
