"""
Test cases for views in views/autocomplete.py
"""

from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse

from main_app.models import Differentia
from main_app.tests.make_fakes import make_fake_century, make_fake_feast


class AutocompleteViewsTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create(email="test@test.com")
        self.user.set_password("pass")
        self.user.save()
        self.client = Client()
        self.client.login(email="test@test.com", password="pass")

    @classmethod
    def setUpTestData(cls):
        Group.objects.create(name="editor")
        u1 = get_user_model().objects.create(email="hello@test.com")
        u2 = get_user_model().objects.create(full_name="Lucas")
        editor = Group.objects.get(name="editor")
        editor.user_set.add(u1)
        inactive_user = get_user_model().objects.create(email="inactive@test.com")
        inactive_user.is_active = False
        inactive_user.save()

        for i in range(10):
            make_fake_century()

        make_fake_feast(
            name="Adalberti", description="Adalbert of Prague, Bishop and Martyr"
        )
        make_fake_feast(
            name="Ad Mandatum", description="At the Mandatum (Foot-Washing)"
        )
        make_fake_feast(
            name="Dom. Pentecostes",
            description='Pentecost Sunday (also "Whitsunday")',
        )

        Differentia.objects.create(differentia_id="118a")
        Differentia.objects.create(differentia_id="118b")
        Differentia.objects.create(differentia_id="201a")

    def test_active_users_autocomplete(self):
        response = self.client.get(reverse("active-users-autocomplete"))
        self.assertEqual(response.status_code, 200)

        data = response.json()
        self.assertEqual(len(data["results"]), 3)

    def test_all_users_autocomplete(self):
        response = self.client.get(reverse("all-users-autocomplete"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["results"]), 4)

        response2 = self.client.get(reverse("all-users-autocomplete"), {"q": "L"})
        self.assertEqual(response2.status_code, 200)
        data = response2.json()
        self.assertEqual(len(data["results"]), 1)

    def test_century_autocomplete(self):
        response = self.client.get(reverse("century-autocomplete"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["results"]), 10)

    def test_feast_autocomplete(self):
        response = self.client.get(reverse("feast-autocomplete"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["results"]), 3)

        # Searches match feast name
        response = self.client.get(reverse("feast-autocomplete"), {"q": "Adalberti"})
        data = response.json()
        self.assertEqual(len(data["results"]), 1)

        # Searches also match feast description (keyword only in description)
        response = self.client.get(reverse("feast-autocomplete"), {"q": "Prague"})
        data = response.json()
        self.assertEqual(len(data["results"]), 1)

        response = self.client.get(reverse("feast-autocomplete"), {"q": "Whitsunday"})
        data = response.json()
        self.assertEqual(len(data["results"]), 1)

    def test_differentia_autocomplete(self):
        response = self.client.get(reverse("differentia-autocomplete"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["results"]), 3)

        response = self.client.get(reverse("differentia-autocomplete"), {"q": "118"})
        data = response.json()
        self.assertEqual(len(data["results"]), 2)

    def test_non_authenticated_user(self):
        self.client.logout()
        response = self.client.get(reverse("active-users-autocomplete"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["results"]), 0)

        response = self.client.get(reverse("all-users-autocomplete"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["results"]), 0)

        response = self.client.get(reverse("century-autocomplete"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["results"]), 0)

        # FeastAutocomplete is intentionally public: the chant search page is
        # reachable anonymously and uses this endpoint to populate its Select2
        # feast widget.
        response = self.client.get(reverse("feast-autocomplete"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["results"]), 3)

        # DifferentiaAutocomplete is intentionally public for the same reason:
        # it populates the Chant Search "Differentia ID" widget.
        response = self.client.get(reverse("differentia-autocomplete"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["results"]), 3)


class UserAutocompleteEmailTest(TestCase):
    """User lookups don't reveal email addresses to non-superusers (#2401)."""

    @classmethod
    def setUpTestData(cls):
        Group.objects.create(name="editor")
        cls.no_name = get_user_model().objects.create(email="secret@example.com")
        cls.named = get_user_model().objects.create(
            email="lucas@example.com", full_name="Lucas"
        )
        cls.contributor = get_user_model().objects.create(email="me@example.com")
        cls.superuser = get_user_model().objects.create(
            email="admin@example.com", is_superuser=True, is_staff=True
        )

    def results(self, name, q=""):
        response = self.client.get(reverse(name), {"q": q} if q else {})
        return [result["text"] for result in response.json()["results"]]

    def test_contributors_see_no_emails(self):
        self.client.force_login(self.contributor)
        for name in ("active-users-autocomplete", "all-users-autocomplete"):
            with self.subTest(autocomplete=name):
                labels = self.results(name)
                self.assertIn(f"User {self.no_name.id}", labels)
                self.assertIn("Lucas", labels)
                self.assertFalse(any("@" in label for label in labels), labels)

    def test_contributors_cannot_search_by_email(self):
        self.client.force_login(self.contributor)
        self.assertEqual(self.results("all-users-autocomplete", "secr"), [])
        self.assertEqual(self.results("all-users-autocomplete", "Luc"), ["Lucas"])

    def test_superusers_can_search_and_see_emails(self):
        self.client.force_login(self.superuser)
        self.assertEqual(
            self.results("all-users-autocomplete", "secr"), ["secret@example.com"]
        )
