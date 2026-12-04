from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from main_app.models import Notation, Segment
from main_app.tests.make_fakes import make_fake_source, make_fake_user
from main_app.tests.mixins import CustomAccessTestMixin


class NotationLabelsTest(TestCase):
    """The notation list belongs to the Clavis Sequentiarum (#2330)."""

    def setUp(self) -> None:
        self.client.force_login(make_fake_user(is_superuser=True))

    def test_taxonomy_manager_lists_it_next_to_sequences(self) -> None:
        response = self.client.get(reverse("admin:index"))
        names = [
            model["name"]
            for app in response.context["app_list"]
            for model in app["models"]
        ]
        label = "Sequence notations (Clavis Sequentiarum)"
        self.assertIn(label, names)
        self.assertNotIn("Notations", names)
        self.assertEqual(names[names.index(label) + 1], "Sequences")

    def test_source_admin_labels_the_field(self) -> None:
        source = make_fake_source()
        source.notation.add(Notation.objects.create(name="German neumes"))
        url = reverse("admin:main_app_source_change", args=[source.pk])
        self.assertContains(self.client.get(url), "Notation (Clavis Sequentiarum)")

    def test_its_own_pages_use_the_new_name(self) -> None:
        response = self.client.get(reverse("admin:main_app_notation_changelist"))
        self.assertContains(response, "Select sequence notation to change")

    def test_content_overview_link_selects_the_list(self) -> None:
        Notation.objects.create(name="German neumes")
        response = self.client.get(reverse("content-overview"))
        self.assertContains(
            response,
            '<a href="?model=sequence%20notations%20%28Clavis%20Sequentiarum%29">',
        )
        response = self.client.get(
            reverse("content-overview"),
            {"model": "sequence notations (Clavis Sequentiarum)"},
        )
        self.assertContains(response, "German neumes")


class NotationSourcesTest(CustomAccessTestMixin, TestCase):
    """Which sources use a notation (#2214)."""

    def setUp(self) -> None:
        super().setUp()
        bower = Segment.objects.get_or_create(
            id=settings.BOWER_SEGMENT_ID, defaults={"name": "Bower Sequence Database"}
        )[0]
        self.notation = Notation.objects.create(name="dtrns (???)")
        self.bower_source = make_fake_source(published=True, segment=[bower])
        self.other_source = make_fake_source(published=True)
        for source in (self.bower_source, self.other_source):
            source.notation.add(self.notation)

    def test_notation_page_is_for_the_team_only(self) -> None:
        # The terms aren't cleaned up, so they stay off public pages (#1995,
        # #2307). The page used to be a 500 for everyone.
        self.run_request_permissions_test(
            url=reverse("notation-detail", args=[self.notation.pk]),
            get_allowed_users=["superuser", "editor", "global viewer"],
            post_allowed_users=[],
            test_name="Notation page",
        )

    def test_notation_page_lists_the_sources(self) -> None:
        self.client.force_login(self.users["editor"])
        response = self.client.get(reverse("notation-detail", args=[self.notation.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.bower_source.heading)

    def test_notation_json_is_for_the_team_only(self) -> None:
        url = reverse("notation-json-export", args=[self.notation.pk])
        for user, status in (
            ("anonymous user", 403),
            ("user", 403),
            ("editor", 200),
            ("global viewer", 200),
            ("superuser", 200),
        ):
            with self.subTest(user=user):
                self.client.logout()
                if user != "anonymous user":
                    self.client.force_login(self.users[user])
                response = self.client.get(url)
                self.assertEqual(response.status_code, status)
        self.assertEqual(response.json()["name"], "dtrns (???)")

    def test_logged_out_visitors_are_sent_to_log_in(self) -> None:
        response = self.client.get(reverse("notation-detail", args=[self.notation.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    def test_admin_lists_the_sources_and_flags_non_bower_ones(self) -> None:
        self.client.force_login(make_fake_user(is_superuser=True))
        url = reverse("admin:main_app_notation_change", args=[self.notation.pk])
        response = self.client.get(url)
        for source in (self.bower_source, self.other_source):
            self.assertContains(
                response, reverse("admin:main_app_source_change", args=[source.pk])
            )
        self.assertContains(response, "(not a Clavis Sequentiarum source)", count=1)

    def test_admin_list_counts_the_sources(self) -> None:
        self.client.force_login(make_fake_user(is_superuser=True))
        unused = Notation.objects.create(name="Notation")
        response = self.client.get(reverse("admin:main_app_notation_changelist"))
        counts = {obj.pk: obj.num_sources for obj in response.context["cl"].result_list}
        self.assertEqual(counts[self.notation.pk], 2)
        self.assertEqual(counts[unused.pk], 0)
