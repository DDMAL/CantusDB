from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from main_app.tests.make_fakes import make_fake_chant

HINT = "If the melody isn't in Cantus Index, email Debra Lacoste"


class MelodyIdTest(TestCase):
    """The chant page links the Melody ID to Cantus Index (#2392)."""

    def test_chant_page_links_to_cantus_index(self):
        chant = make_fake_chant(melody_id="mBAR032")
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        self.assertContains(response, "<dt>Melody ID</dt>", html=False)
        self.assertContains(
            response, 'href="https://cantusindex.org/melody/mBAR032"', html=False
        )

    def test_melody_id_is_encoded_in_the_link(self):
        chant = make_fake_chant(melody_id="m 1/2?x")
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        self.assertContains(
            response, "https://cantusindex.org/melody/m%201%2F2%3Fx", html=False
        )

    def test_no_melody_id_shows_nothing(self):
        chant = make_fake_chant(melody_id=None)
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        self.assertNotContains(response, "<dt>Melody ID</dt>", html=False)

    def test_create_and_edit_forms_explain_the_field(self):
        user = get_user_model().objects.create_superuser(
            email="melody@example.com", password="x"
        )
        self.client.force_login(user)
        chant = make_fake_chant()
        for url in (
            reverse("chant-create", args=[chant.source.id]),
            reverse("source-edit-chants", args=[chant.source.id]) + f"?pk={chant.id}",
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, HINT, html=False)
