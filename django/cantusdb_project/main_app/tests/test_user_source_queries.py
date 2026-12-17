import json
from datetime import timedelta

from django.db import connection
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

import reversion
from reversion.models import Revision

from main_app.models import Chant, Sequence, Source
from main_app.templatetags.helper_tags import (
    get_user_created_source_pagination,
    get_user_source_pagination,
)
from users.models import User
from main_app.tests.make_fakes import (
    make_fake_institution,
    make_fake_source,
    make_fake_user,
    make_groups,
)


class UserSourceQueriesTest(TestCase):
    def test_homepage_and_my_sources_have_constant_query_counts(self):
        user = make_fake_user()
        self.client.force_login(user)
        request = RequestFactory().get("/")
        request.user = user

        def render_homepage():
            return render_to_string(
                "flatpages/default.html", {"user": user}, request=request
            )

        def render_my_sources():
            response = self.client.get(reverse("my-sources"))
            self.assertEqual(response.status_code, 200)
            return response.content.decode()

        source = make_fake_source(created_by=user, name="Named manuscript")
        Chant.objects.create(source=source)
        render_homepage()  # Initialize the singleton banner.
        query_counts = {}
        for render in (render_homepage, render_my_sources):
            with CaptureQueriesContext(connection) as baseline:
                html = render()
            self.assertIn("Named manuscript", html)
            self.assertIn(reverse("source-edit-chants", args=[source.pk]), html)
            query_counts[render] = len(baseline)

        # Include a sequence-only source: cached total count is not chant existence.
        empty = make_fake_source(created_by=user, name="Empty manuscript")
        sequence_only = make_fake_source(created_by=user, name="Sequence manuscript")
        Sequence.objects.create(source=sequence_only)
        for render in (render_homepage, render_my_sources):
            with CaptureQueriesContext(connection) as expanded:
                html = render()
            self.assertEqual(len(expanded), query_counts[render])
            self.assertNotIn(reverse("source-edit-chants", args=[empty.pk]), html)
            self.assertNotIn(
                reverse("source-edit-chants", args=[sequence_only.pk]), html
            )
            self.assertIn(reverse("source-edit-chants", args=[source.pk]), html)
            self.assertIn("Sequence manuscript", html)

    def test_template_tags_load_heading_and_chant_existence_with_the_page(self):
        user = make_fake_user()
        sources = [
            make_fake_source(created_by=user, name=f"Named {i}") for i in range(8)
        ]
        Chant.objects.create(source=sources[-1])
        Sequence.objects.create(source=sources[-2])
        request = RequestFactory().get("/", {"page": 2, "page2": 1})
        context = {"user": user, "request": request}
        for tag, page_number in (
            (get_user_source_pagination, 2),
            (get_user_created_source_pagination, 1),
        ):
            with self.subTest(tag=tag.__name__):
                with self.assertNumQueries(2):
                    page = tag(context)
                    rows = [
                        (source.pk, source.heading, source.has_chants)
                        for source in page
                    ]
                self.assertEqual(page.number, page_number)
                self.assertTrue(rows)
                for pk, heading, has_chants in rows:
                    self.assertIn("Named", heading)
                    self.assertEqual(has_chants, pk == sources[-1].pk)


class HomepageProofreadingLockTest(TestCase):
    """
    The homepage's "My sources" cards offer chant-editing links, which a
    source submitted for proofreading refuses to anyone but an editor
    (issue #1962).
    """

    def render_homepage(self, user) -> str:
        request = RequestFactory().get("/")
        request.user = user
        return render_to_string(
            "flatpages/default.html", {"user": user}, request=request
        )

    def make_submitted_source(self, user):
        source = make_fake_source(created_by=user, current_editors=[user])
        Chant.objects.create(source=source)
        source.submit_for_proofreading(user)
        return source

    def test_submitter_is_not_offered_links_that_403(self) -> None:
        user = make_fake_user()
        source = self.make_submitted_source(user)
        html = self.render_homepage(user)
        self.assertIn("Submitted for proofreading", html)
        self.assertNotIn(reverse("chant-create", args=[source.pk]), html)
        self.assertNotIn(reverse("source-edit-chants", args=[source.pk]), html)

    def test_editor_keeps_links_and_sees_the_submission(self) -> None:
        editor = make_fake_user(groups=[(make_groups()["editor"], None)])
        source = self.make_submitted_source(editor)
        html = self.render_homepage(editor)
        self.assertIn("Submitted for proofreading", html)
        self.assertIn(reverse("chant-create", args=[source.pk]), html)
        self.assertIn(reverse("source-edit-chants", args=[source.pk]), html)

    def test_unlocked_source_keeps_its_links(self) -> None:
        user = make_fake_user()
        source = make_fake_source(created_by=user, current_editors=[user])
        Chant.objects.create(source=source)
        Source.objects.filter(pk=source.pk).update(
            source_status="Unpublished / Indexing process"
        )
        html = self.render_homepage(user)
        self.assertNotIn("Submitted for proofreading", html)
        self.assertIn(reverse("chant-create", args=[source.pk]), html)


class MySourcesOrderTest(TestCase):
    """
    "My sources" puts first the sources the user edited most recently,
    counting edits to their chants and sequences, credited to whoever made
    them, as the revision history records them (issue #2304).
    """

    def setUp(self) -> None:
        self.anna = make_fake_user()
        self.alessandra = make_fake_user()
        team = [self.anna, self.alessandra]
        self.st_gall = make_fake_source(name="St. Gall", current_editors=team)
        self.trier = make_fake_source(name="Trier", current_editors=team)
        self.bower = make_fake_source(name="Bower", current_editors=team)
        self.chant = Chant.objects.create(source=self.st_gall)
        self.sequence = Sequence.objects.create(source=self.bower)
        # Anna last edited St. Gall itself long ago, and Trier more recently.
        self.edited(self.st_gall, by=self.anna, days_ago=30)
        self.edited(self.bower, by=self.alessandra, days_ago=20)
        self.edited(self.trier, by=self.anna, days_ago=5)

    def edited(self, record, by, days_ago) -> None:
        """Save the record in a revision credited to `by`, `days_ago` days ago."""
        with reversion.create_revision():
            if by:
                reversion.set_user(by)
            record.save()
        Revision.objects.filter(pk=Revision.objects.latest("pk").pk).update(
            date_created=timezone.now() - timedelta(days=days_ago)
        )

    def my_sources(self, user) -> list[str]:
        self.client.force_login(user)
        page = self.client.get(reverse("my-sources")).context["sources"]
        request = RequestFactory().get("/")
        sidebar = get_user_source_pagination({"user": user, "request": request})
        names = [source.name for source in page]
        self.assertEqual([source.name for source in sidebar], names)
        return names

    def test_someone_elses_chant_edit_doesnt_move_the_source_up(self) -> None:
        self.edited(self.chant, by=self.alessandra, days_ago=0)
        self.assertEqual(self.my_sources(self.anna), ["Trier", "St. Gall", "Bower"])

    def test_your_chant_edit_moves_the_source_up_for_you(self) -> None:
        self.edited(self.chant, by=self.alessandra, days_ago=0)
        self.assertEqual(
            self.my_sources(self.alessandra), ["St. Gall", "Bower", "Trier"]
        )

    def test_your_edit_still_counts_after_someone_else_saves_the_chant(self) -> None:
        self.edited(self.chant, by=self.anna, days_ago=1)
        self.edited(self.chant, by=self.alessandra, days_ago=0)
        self.assertEqual(self.my_sources(self.anna), ["St. Gall", "Trier", "Bower"])

    def test_sequence_edits_count_too(self) -> None:
        self.edited(self.sequence, by=self.anna, days_ago=1)
        self.assertEqual(self.my_sources(self.anna), ["Bower", "Trier", "St. Gall"])

    def test_saves_without_a_user_dont_count(self) -> None:
        # e.g. a management command such as map_cantus_ids
        self.edited(self.chant, by=None, days_ago=0)
        self.assertEqual(self.my_sources(self.anna), ["Trier", "St. Gall", "Bower"])

    def test_a_date_written_before_the_fix_isnt_credited_to_the_last_editor(
        self,
    ) -> None:
        # Before #2304 was fixed, Alessandra's chant save moved St. Gall's
        # date to today while Anna stayed its last editor.
        self.edited(self.chant, by=self.alessandra, days_ago=0)
        Source.objects.filter(pk=self.st_gall.pk).update(
            last_updated_by=self.anna, date_updated=timezone.now()
        )
        self.assertEqual(self.my_sources(self.anna), ["Trier", "St. Gall", "Bower"])

    def test_adding_a_sequence_in_the_admin_counts(self) -> None:
        # The admin add form fills in created_by but not last_updated_by.
        User.objects.filter(pk=self.anna.pk).update(is_staff=True, is_superuser=True)
        self.client.force_login(self.anna)
        response = self.client.post(
            reverse("admin:main_app_sequence_add"), {"source": self.bower.pk}
        )
        self.assertRedirects(response, reverse("admin:main_app_sequence_changelist"))
        sequence = Sequence.objects.latest("pk")
        self.assertEqual(
            (sequence.source, sequence.created_by), (self.bower, self.anna)
        )
        self.assertIsNone(sequence.last_updated_by)
        self.assertEqual(self.my_sources(self.anna), ["Bower", "Trier", "St. Gall"])

    def test_editing_an_institution_doesnt_count_for_its_sources(self) -> None:
        # The institution admin lists its sources inline, so its revision
        # holds a snapshot of each one, unchanged.
        institution = make_fake_institution()
        with reversion.create_revision():
            reversion.set_user(self.anna)
            institution.save()
            reversion.add_to_revision(self.bower)
        self.assertEqual(self.my_sources(self.anna), ["Trier", "St. Gall", "Bower"])

    def test_overlapping_edits_follow_recorded_date_over_revision_id(self) -> None:
        # django-reversion stamps date_created when a request starts and
        # assigns revision_id on commit, so an earlier-started request that
        # finishes late gets a higher revision_id with an older date_created.
        self.edited(self.trier, by=self.anna, days_ago=1)
        self.edited(self.st_gall, by=self.anna, days_ago=0)
        self.edited(self.st_gall, by=self.anna, days_ago=2)
        self.assertEqual(self.my_sources(self.anna), ["St. Gall", "Trier", "Bower"])

    def test_deleting_a_chant_counts(self) -> None:
        with reversion.create_revision():
            reversion.set_user(self.anna)
            self.chant.delete()
        self.assertEqual(self.my_sources(self.anna), ["St. Gall", "Trier", "Bower"])

    def test_importing_changed_image_links_counts_but_unchanged_doesnt(self) -> None:
        User.objects.filter(pk=self.anna.pk).update(is_staff=True, is_superuser=True)
        self.chant.folio = "001r"
        self.chant.image_link = "https://example.com/same"
        self.chant.save()
        self.client.force_login(self.anna)
        url = reverse("source-add-image-links", args=[self.st_gall.pk])

        # Re-importing the link already stored changes nothing, so order stays.
        self.client.post(
            url, {"image_links": json.dumps([["001r", "https://example.com/same"]])}
        )
        self.assertEqual(self.my_sources(self.anna), ["Trier", "St. Gall", "Bower"])

        # Importing a new link moves St. Gall to the top for Anna only.
        self.client.post(
            url, {"image_links": json.dumps([["001r", "https://example.com/new"]])}
        )
        self.assertEqual(self.my_sources(self.anna), ["St. Gall", "Trier", "Bower"])
        self.assertEqual(
            self.my_sources(self.alessandra), ["Bower", "Trier", "St. Gall"]
        )

    def test_sources_you_havent_edited_follow_by_date(self) -> None:
        # Alessandra edited only Bower; the others follow by their own date.
        Source.objects.filter(pk=self.trier.pk).update(
            date_updated=timezone.now() - timedelta(days=2)
        )
        Source.objects.filter(pk=self.st_gall.pk).update(
            date_updated=timezone.now() - timedelta(days=9)
        )
        self.assertEqual(
            self.my_sources(self.alessandra), ["Bower", "Trier", "St. Gall"]
        )
