"""
Tests for suggesting a source's proofreaders and other editors from the work
recorded on its chants (issue #2149).
"""

import reversion  # type: ignore[import-untyped]
from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from main_app.models import Segment
from main_app.source_contributors import _count_people, suggest_source_contributors
from main_app.tests.make_fakes import (
    make_fake_chant,
    make_fake_sequence,
    make_fake_source,
    make_fake_user,
)


class SuggestSourceContributorsTest(TestCase):
    def setUp(self) -> None:
        self.source = make_fake_source()
        self.anna = make_fake_user()
        self.ben = make_fake_user()
        self.cleo = make_fake_user()

    def test_proofreaders_are_counted_per_chant(self) -> None:
        for _ in range(3):
            make_fake_chant(source=self.source).proofread_by.add(self.anna)
        make_fake_chant(source=self.source).proofread_by.add(self.ben, self.anna)
        # Proofreading a chant in another source doesn't count here.
        make_fake_chant().proofread_by.add(self.cleo)

        suggestions = suggest_source_contributors(self.source)
        self.assertEqual(suggestions["proofreaders"], [(self.anna, 4), (self.ben, 1)])

    def test_editors_come_from_creation_last_save_and_history(self) -> None:
        created = make_fake_chant(source=self.source, created_by=self.anna)
        make_fake_chant(source=self.source, last_updated_by=self.ben)
        with reversion.create_revision():
            reversion.set_user(self.cleo)
            created.save()
        # Anna created the chant and is also in its history: one chant.
        with reversion.create_revision():
            reversion.set_user(self.anna)
            created.save()

        suggestions = suggest_source_contributors(self.source)
        self.assertCountEqual(
            suggestions["other_editors"],
            [(self.anna, 1), (self.ben, 1), (self.cleo, 1)],
        )

    def test_a_user_deleted_after_the_ids_are_read_is_skipped(self) -> None:
        gone_id = self.ben.id
        self.ben.delete()
        people = _count_people([(self.anna.id, 1), (gone_id, 2)], already_listed=set())
        self.assertEqual(people, [(self.anna, 1)])

    def test_people_already_in_the_field_are_not_suggested(self) -> None:
        chant = make_fake_chant(source=self.source, created_by=self.anna)
        chant.proofread_by.add(self.anna, self.ben)
        self.source.proofreaders.add(self.anna)
        self.source.other_editors.add(self.anna)

        suggestions = suggest_source_contributors(self.source)
        self.assertEqual(suggestions["proofreaders"], [(self.ben, 1)])
        self.assertEqual(suggestions["other_editors"], [])

    def test_the_generic_admin_account_is_not_suggested(self) -> None:
        self.cleo.full_name = "CANTUS Database Administrator"
        self.cleo.save()
        make_fake_chant(source=self.source, created_by=self.cleo)
        make_fake_chant(source=self.source, created_by=self.anna)

        suggestions = suggest_source_contributors(self.source)
        self.assertEqual(suggestions["other_editors"], [(self.anna, 1)])

    def test_sequence_sources_use_their_sequences(self) -> None:
        bower, _ = Segment.objects.get_or_create(
            pk=settings.BOWER_SEGMENT_ID, defaults={"name": "Bower"}
        )
        source = make_fake_source()
        source.segment_m2m.set([bower])
        sequence = make_fake_sequence(source=source)
        sequence.proofread_by.add(self.anna)
        sequence.created_by = self.ben
        sequence.save()

        suggestions = suggest_source_contributors(source)
        self.assertEqual(suggestions["proofreaders"], [(self.anna, 1)])
        self.assertEqual(suggestions["other_editors"], [(self.ben, 1)])


class SourceEditSuggestionsTest(TestCase):
    def setUp(self) -> None:
        self.superuser = make_fake_user(is_superuser=True)
        self.client.force_login(self.superuser)
        self.source = make_fake_source()
        self.proofreader = make_fake_user()
        make_fake_chant(source=self.source).proofread_by.add(self.proofreader)

    def test_edit_page_offers_suggestions_without_filling_the_field(self) -> None:
        response = self.client.get(reverse("source-edit", args=[self.source.id]))
        self.assertContains(response, "Suggested from this source's chants")
        self.assertContains(response, f'data-user-id="{self.proofreader.id}"')
        self.assertNotIn(
            self.proofreader.id, response.context["form"]["proofreaders"].value()
        )
        self.assertFalse(
            self.source.proofreaders.filter(id=self.proofreader.id).exists()
        )

    def test_no_suggestions_once_everyone_is_listed(self) -> None:
        self.source.proofreaders.add(self.proofreader)
        response = self.client.get(reverse("source-edit", args=[self.source.id]))
        self.assertNotContains(response, f'data-user-id="{self.proofreader.id}"')
