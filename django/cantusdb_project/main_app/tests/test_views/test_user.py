import random

from django.test import TestCase
from django.urls import reverse

from main_app.tests.mixins import CustomAccessTestMixin
from articles.models import Article
from main_app.models import Source
from main_app.tests.make_fakes import (
    get_random_search_term,
    make_fake_user,
    make_fake_source,
    make_fake_chant,
    make_groups,
)
from main_app.source_credits import SOURCE_CREDIT_FIELDS
from main_app.views.user import IndexerListView, UserSourceListView
from users.models import User as UserType


def make_credited_source(published: bool, **credits: list[UserType]) -> Source:
    """
    A source crediting only the users given, by credit field
    (make_fake_source credits a new fake user in every field).
    """
    source = make_fake_source(published=published)
    for field in SOURCE_CREDIT_FIELDS:
        getattr(source, field).set(credits.get(field, []))
    return source


class UserDetailViewTestCase(CustomAccessTestMixin, TestCase):
    contributor: UserType
    user: UserType

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.contributor = make_fake_user()
        make_credited_source(published=True, inventoried_by=[cls.contributor])
        cls.user = make_fake_user()

    def test_permissions(self) -> None:
        self.run_request_permissions_test(
            reverse("user-detail", kwargs={"pk": self.user.pk}),
            get_allowed_users=["superuser"],
            post_allowed_users=[],
            test_name="Regular user",
        )
        # Check that the user themself can access their own detail view
        self.client.force_login(self.user)
        response = self.client.get(reverse("user-detail", kwargs={"pk": self.user.pk}))
        self.assertEqual(response.status_code, 200)
        self.client.logout()
        self.run_request_permissions_test(
            reverse("user-detail", kwargs={"pk": self.contributor.pk}),
            get_allowed_users=[
                "anonymous user",
                "user",
                "editor",
                "superuser",
                "global viewer",
            ],
            post_allowed_users=[],
            test_name="Contributor",
        )

    def test_any_credit_on_a_published_source_makes_the_page_public(self) -> None:
        proofreader = make_fake_user()
        make_credited_source(published=True, proofreaders=[proofreader])
        self.run_request_permissions_test(
            reverse("user-detail", kwargs={"pk": proofreader.pk}),
            get_allowed_users=[
                "anonymous user",
                "user",
                "editor",
                "superuser",
                "global viewer",
            ],
            post_allowed_users=[],
            test_name="Proofreader",
        )

    def test_contributor_to_unpublished_sources_only_is_not_public(self) -> None:
        # Only those who can see the unpublished source see their name on it
        proofreader = make_fake_user()
        make_credited_source(published=False, proofreaders=[proofreader])
        self.run_request_permissions_test(
            reverse("user-detail", kwargs={"pk": proofreader.pk}),
            get_allowed_users=["superuser", "global viewer"],
            post_allowed_users=[],
            test_name="Unpublished contributor",
        )

    def test_someone_assigned_to_an_unpublished_source_sees_its_people(self) -> None:
        assigned, outsider = make_fake_user(), make_fake_user()
        proofreader, creator = make_fake_user(), make_fake_user()
        source = make_credited_source(published=False, proofreaders=[proofreader])
        source.current_editors.add(assigned)
        source.created_by = creator
        source.save()
        for viewer, expected in ((assigned, 200), (outsider, 403)):
            self.client.force_login(viewer)
            for user in (proofreader, creator):
                response = self.client.get(reverse("user-detail", args=[user.pk]))
                self.assertEqual(response.status_code, expected, (viewer, user))

    def test_creator_of_a_published_source_alone_is_not_public(self) -> None:
        # Published source pages don't name their creator
        creator = make_fake_user()
        source = make_credited_source(published=True)
        source.created_by = creator
        source.save()
        response = self.client.get(reverse("user-detail", args=[creator.pk]))
        self.assertNotEqual(response.status_code, 200)

    def test_chant_footer_credit_on_a_published_source_makes_the_page_public(
        self,
    ) -> None:
        # The chant page footer links to whoever created or last modified it
        creator, last_editor = make_fake_user(), make_fake_user()
        make_fake_chant(
            source=make_credited_source(published=True),
            created_by=creator,
            last_updated_by=last_editor,
        )
        for user in (creator, last_editor):
            response = self.client.get(reverse("user-detail", args=[user.pk]))
            self.assertEqual(response.status_code, 200)

    def test_generic_admin_on_published_chants_is_not_public(self) -> None:
        # Migrated chants are attributed to this account, but the chant
        # footer doesn't name it, so its page stays private
        generic = make_fake_user()
        generic.full_name = " Cantus Database Administrator "
        generic.save()
        make_fake_chant(
            source=make_credited_source(published=True),
            created_by=generic,
            last_updated_by=generic,
        )
        response = self.client.get(reverse("user-detail", args=[generic.pk]))
        self.assertNotEqual(response.status_code, 200)

    def test_chant_credit_on_an_unpublished_source_only_is_not_public(self) -> None:
        creator = make_fake_user()
        make_fake_chant(
            source=make_credited_source(published=False), created_by=creator
        )
        response = self.client.get(reverse("user-detail", args=[creator.pk]))
        self.assertNotEqual(response.status_code, 200)

    def test_article_author_is_public(self) -> None:
        author = make_fake_user()
        Article.objects.create(title="News", author=author)
        response = self.client.get(reverse("user-detail", args=[author.pk]))
        self.assertEqual(response.status_code, 200)

    def test_url_and_templates(self) -> None:
        response = self.client.get(reverse("user-detail", args=[self.contributor.id]))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "user_detail.html")
        self.assertEqual(response.context["user"], self.contributor)


class IndexerListViewTestCase(CustomAccessTestMixin, TestCase):
    """The list of contributors at /indexers/ (#1807, #485)"""

    inventory_maker: UserType
    proofreader: UserType
    unpublished_inventory_maker: UserType
    no_credits: UserType

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.inventory_maker = make_fake_user()
        cls.proofreader = make_fake_user()
        cls.unpublished_inventory_maker = make_fake_user()
        cls.no_credits = make_fake_user()
        make_credited_source(
            published=True,
            inventoried_by=[cls.inventory_maker],
            proofreaders=[cls.proofreader, cls.inventory_maker],
        )
        make_credited_source(published=True, other_editors=[cls.inventory_maker])
        make_credited_source(
            published=False,
            inventoried_by=[cls.unpublished_inventory_maker, cls.inventory_maker],
        )

    def contributors(self, **params) -> list[UserType]:
        response = self.client.get(reverse("indexer-list"), params)
        self.assertEqual(response.status_code, 200)
        return list(response.context["contributors"])

    def test_view_url_path(self) -> None:
        response = self.client.get("/indexers/")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "base.html")
        self.assertTemplateUsed(response, "indexer_list.html")
        self.assertContains(response, "List of Contributors")
        self.assertContains(response, "Click a name to see contribution details")

    def test_lists_everyone_credited_on_a_published_source(self) -> None:
        self.assertCountEqual(
            self.contributors(), [self.inventory_maker, self.proofreader]
        )

    def test_counts_published_sources_once_each(self) -> None:
        counts = {
            user: (user.inventoried_count, user.source_count)
            for user in self.contributors()
        }
        # The unpublished source isn't counted, and the source credited
        # twice counts once
        self.assertEqual(counts[self.inventory_maker], (1, 2))
        self.assertEqual(counts[self.proofreader], (0, 1))

    def test_no_inventoried_count_is_left_blank(self) -> None:
        response = self.client.get(reverse("indexer-list"))
        self.assertContains(response, '<th scope="col">Inventoried sources</th>')
        self.assertContains(response, '<th scope="col">All sources</th>')
        self.assertContains(response, "1 source</a>", count=2)

    def test_search_full_name(self) -> None:
        search_term = get_random_search_term(self.proofreader.full_name)
        self.assertIn(self.proofreader, self.contributors(q=search_term))

    def test_search_country(self) -> None:
        search_term = get_random_search_term(self.proofreader.country)
        self.assertIn(self.proofreader, self.contributors(q=search_term))

    def test_search_city(self) -> None:
        search_term = get_random_search_term(self.proofreader.city)
        self.assertIn(self.proofreader, self.contributors(q=search_term))

    def test_search_institution(self) -> None:
        search_term = get_random_search_term(self.proofreader.institution)
        self.assertIn(self.proofreader, self.contributors(q=search_term))

    def test_pagination(self) -> None:
        paginate_by = IndexerListView.paginate_by
        full_pages = 2
        source = make_credited_source(published=True)
        # setUpTestData already credits 2 contributors on published sources
        source.proofreaders.add(
            *[make_fake_user() for _ in range(paginate_by * full_pages - 2)]
        )

        for page_num in range(1, full_pages + 1):
            response = self.client.get(reverse("indexer-list"), {"page": page_num})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["is_paginated"])
            self.assertEqual(len(response.context["contributors"]), paginate_by)

        random.seed(0)
        overflow = random.randint(1, paginate_by - 1)
        source.proofreaders.add(*[make_fake_user() for _ in range(overflow)])

        response = self.client.get(reverse("indexer-list"), {"page": full_pages + 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["contributors"]), overflow)

        response = self.client.get(reverse("indexer-list"), {"page": "last"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["contributors"]), overflow)

        for invalid_page in [-1, 0, "lst", full_pages + 2]:
            response = self.client.get(reverse("indexer-list"), {"page": invalid_page})
            self.assertEqual(response.status_code, 404)


class UserSourceListViewTest(TestCase):
    # No setUpTestData: data is user-specific and created per test.
    def test_unauthenticated_access(self) -> None:
        response = self.client.get(reverse("my-sources"))
        self.assertRedirects(response, f"/login/?next={reverse('my-sources')}")

    def test_pagination(self) -> None:
        paginate_by = UserSourceListView.paginate_by
        full_pages = 2
        user = make_fake_user()
        self.client.force_login(user)
        for _ in range(paginate_by * full_pages):
            make_fake_source(published=True, current_editors=[user])

        for page_num in range(1, full_pages + 1):
            response = self.client.get(reverse("my-sources"), {"page": page_num})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["is_paginated"])
            self.assertEqual(len(response.context["sources"]), paginate_by)

        random.seed(0)
        overflow = random.randint(1, paginate_by - 1)
        for _ in range(overflow):
            make_fake_source(published=True, current_editors=[user])

        response = self.client.get(reverse("my-sources"), {"page": full_pages + 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["sources"]), overflow)

        response = self.client.get(reverse("my-sources"), {"page": "last"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["sources"]), overflow)

        for invalid_page in [-1, 0, "lst", full_pages + 2]:
            response = self.client.get(reverse("my-sources"), {"page": invalid_page})
            self.assertEqual(response.status_code, 404)

    def test_submitted_source_offers_no_chant_editing_links(self) -> None:
        # Submitting locks the source's chants (issue #1962) and bumps
        # `date_updated`, which floats it to the top of this page — so the
        # links it offers must not be ones that now 403.
        user = make_fake_user()
        source = make_fake_source(published=False, current_editors=[user])
        source.created_by = user
        source.save()
        make_fake_chant(source=source)
        self.client.force_login(user)

        edit_chants_url = reverse("source-edit-chants", args=[source.pk])
        before = self.client.get(reverse("my-sources"))
        self.assertContains(before, edit_chants_url)

        source.submit_for_proofreading(user)

        after = self.client.get(reverse("my-sources"))
        self.assertNotContains(after, edit_chants_url)
        self.assertNotContains(after, reverse("chant-create", args=[source.pk]))
        self.assertContains(after, "Submitted for proofreading")
        # The links are hidden because they would be refused.
        self.assertEqual(self.client.get(edit_chants_url).status_code, 403)

    def test_editor_keeps_chant_editing_links_on_submitted_source(self) -> None:
        # An editor is the one who proofreads a submitted source, so the lock
        # must not take their links away, and they need to see it was submitted.
        groups = make_groups()
        editor = make_fake_user(groups=[(groups["editor"], None)])
        source = make_fake_source(published=False, current_editors=[editor])
        source.created_by = editor
        source.save()
        make_fake_chant(source=source)
        source.submit_for_proofreading(editor)

        self.client.force_login(editor)
        response = self.client.get(reverse("my-sources"))
        self.assertContains(response, reverse("source-edit-chants", args=[source.pk]))
        self.assertContains(response, reverse("chant-create", args=[source.pk]))
        # The source is in both lists (assigned and created), and each list
        # flags it.
        self.assertContains(response, "Submitted for proofreading", count=2)
