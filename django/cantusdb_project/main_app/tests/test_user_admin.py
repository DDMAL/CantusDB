"""The user admin's "credited on sources" filter (#879, #1796) and its
last login / last change columns (#1129)."""

from datetime import timedelta

import reversion  # type: ignore[import-untyped]
from django.test import TestCase
from django.utils import timezone
from reversion.models import Revision  # type: ignore[import-untyped]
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


class LastActivityColumnsTest(TestCase):
    def setUp(self) -> None:
        self.admin = make_fake_user(is_superuser=True)
        self.client.force_login(self.admin)
        self.recent = make_fake_user()
        self.older = make_fake_user()
        self.never = make_fake_user()
        source = make_credited_source(published=True)
        for user, days_ago in ((self.recent, 1), (self.older, 30)):
            with reversion.create_revision():
                reversion.set_user(user)
                source.save()
            Revision.objects.filter(user=user).update(
                date_created=timezone.now() - timedelta(days=days_ago)
            )

    def users_sorted_by(self, column: str) -> list:
        response = self.client.get(
            reverse("admin:users_user_changelist"), {"o": column}
        )
        self.assertEqual(response.status_code, 200)
        return list(response.context["cl"].result_list)

    def test_columns_are_listed(self) -> None:
        response = self.client.get(reverse("admin:users_user_changelist"))
        self.assertContains(response, "Last login")
        self.assertContains(response, "Last change")

    def test_sort_by_last_change_newest_first(self) -> None:
        # "-7": descending on the 7th column (Last change).
        users = [u for u in self.users_sorted_by("-7") if u != self.admin]
        self.assertEqual(users[:2], [self.recent, self.older])
        self.assertIn(self.never, users[2:])

    def test_sort_by_last_login_newest_first(self) -> None:
        self.older.last_login = timezone.now() - timedelta(days=30)
        self.older.save()
        self.recent.last_login = timezone.now() - timedelta(days=1)
        self.recent.save()
        users = [u for u in self.users_sorted_by("-6") if u != self.admin]
        self.assertEqual(users[:2], [self.recent, self.older])
