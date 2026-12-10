"""The user admin's "credited on sources" filter (#879, #1796)."""

from django.test import TestCase
from django.urls import reverse

from main_app.tests.make_fakes import make_fake_user
from main_app.tests.test_views.test_user import make_credited_source


class SourceCreditFilterTest(TestCase):
    def setUp(self) -> None:
        self.admin = make_fake_user(is_superuser=True)
        self.client.force_login(self.admin)
        self.published = make_fake_user()
        self.both = make_fake_user()
        self.unpublished = make_fake_user()
        self.uncredited = make_fake_user()
        make_credited_source(
            published=True,
            proofreaders=[self.published],
            inventoried_by=[self.both],
        )
        make_credited_source(
            published=False,
            inventoried_by=[self.unpublished],
            other_editors=[self.both],
        )

    def users(self, credited: str) -> set:
        response = self.client.get(
            reverse("admin:users_user_changelist"), {"credited": credited}
        )
        self.assertEqual(response.status_code, 200)
        return set(response.context["cl"].result_list)

    def test_on_a_published_source(self) -> None:
        self.assertEqual(self.users("published"), {self.published, self.both})

    def test_on_unpublished_sources_only(self) -> None:
        self.assertEqual(self.users("unpublished"), {self.unpublished})

    def test_on_no_source(self) -> None:
        users = self.users("none")
        self.assertIn(self.uncredited, users)
        self.assertIn(self.admin, users)
        self.assertFalse(users & {self.published, self.both, self.unpublished})

    def test_edit_form_has_no_indexer_checkbox(self) -> None:
        response = self.client.get(
            reverse("admin:users_user_change", args=[self.published.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "is_indexer")
