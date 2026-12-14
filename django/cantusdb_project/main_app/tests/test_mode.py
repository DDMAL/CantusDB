"""
Mode as a fixed list (#2023, #649, #1118, #2232): the Mode list, the
migrations that link chants to it, the dropdown, the hover text, the exports
that must keep giving the mode as text, and the clean_up_modes command.
"""

import csv
import importlib
import io
import json
import re
import tempfile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.exceptions import ValidationError
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import ProtectedError
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from reversion.models import Version  # type: ignore[import-untyped]

from main_app.forms import ChantCreateForm, ChantEditForm, offered_modes
from main_app.models import Chant, Mode
from users.models import Group
from main_app.tests.make_fakes import (
    make_fake_chant,
    make_fake_mode,
    make_fake_segment,
    make_groups,
    make_fake_sequence,
    make_fake_source,
    make_fake_user,
)

User = get_user_model()

seed_migration = importlib.import_module("main_app.migrations.0049_mode_list")


class SeedRulesTest(TestCase):
    """Which values the seeding migration offers for new chants."""

    def test_offered_values(self) -> None:
        for value in ("8", "6T", "1S", "4?", "1TS", "*8", "*6T", "*7?"):
            with self.subTest(value=value):
                self.assertNotEqual(seed_migration.sort_group(value), 9)
        for value in ("*", "?", "r", "?T", "?S", "?*", "7/8", "3T/4T"):
            with self.subTest(value=value):
                self.assertNotEqual(seed_migration.sort_group(value), 9)

    def test_legacy_values(self) -> None:
        for value in ("8*", "Gd", "M", "todo", "VIII", "7,8", "01", "4t", "2 - 1"):
            with self.subTest(value=value):
                self.assertEqual(seed_migration.sort_group(value), 9)

    def test_plain_numbers_come_first(self) -> None:
        self.assertLess(seed_migration.sort_group("8"), seed_migration.sort_group("8T"))
        self.assertLess(seed_migration.sort_group("8T"), seed_migration.sort_group("?"))


class ModeMigrationTest(TransactionTestCase):
    """
    The four migrations keep every chant's mode: text in, the same text out
    through the link, and back again when reversed.
    """

    before = [("main_app", "0048_gabc_melody")]
    after = [("main_app", "0049_mode_list")]

    def migrate(self, target):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(target)
        return executor.loader.project_state(target).apps

    def tearDown(self) -> None:
        # Leave the database at the latest migration for the other tests.
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_forward_and_back_keeps_every_mode(self) -> None:
        apps = self.migrate(self.before)
        OldChant = apps.get_model("main_app", "Chant")
        OldSource = apps.get_model("main_app", "Source")
        source = OldSource.objects.create(published=True, shelfmark="test")
        texts = {
            "8": "8",
            "8*": "8*",
            "Gd": "Gd",
            "?": "?",
            "r": "r",
            "R": "R",  # case matters: a different value
            " 5": " 5",  # spaces are kept exactly
            "? ": "? ",
            "": None,
            None: None,
        }
        ids = {
            text: OldChant.objects.create(source=source, mode=text).id for text in texts
        }
        OldSequence = apps.get_model("main_app", "Sequence")
        sequence_id = OldSequence.objects.create(source=source, mode="1*").id

        apps = self.migrate(self.after)
        NewChant = apps.get_model("main_app", "Chant")
        NewMode = apps.get_model("main_app", "Mode")
        for text, expected in texts.items():
            chant = NewChant.objects.get(id=ids[text])
            with self.subTest(mode=text):
                self.assertEqual(chant.mode.value if chant.mode else None, expected)
        NewSequence = apps.get_model("main_app", "Sequence")
        self.assertEqual(NewSequence.objects.get(id=sequence_id).mode.value, "1*")
        self.assertTrue(NewMode.objects.get(value="Gd").legacy)
        self.assertTrue(NewMode.objects.get(value="8*").legacy)
        self.assertFalse(NewMode.objects.get(value="8").legacy)
        # Always on the list, even if no chant uses them yet.
        self.assertTrue(NewMode.objects.filter(value="5").exists())
        # 1-8 keep ids 1-8 and everything else starts at 1001, so history saved
        # before the migration ("8" read as id 8) restores the right mode and
        # other number-like values are refused.
        for n in range(1, 9):
            self.assertEqual(NewMode.objects.get(value=str(n)).id, n)
        others = NewMode.objects.exclude(value__in=[str(n) for n in range(1, 9)])
        self.assertGreaterEqual(min(others.values_list("id", flat=True)), 1001)
        # The id counter moved on: a new mode gets a fresh id.
        new = NewMode.objects.create(value="new-mode-test", order=999)
        self.assertGreater(
            new.id, max(others.exclude(id=new.id).values_list("id", flat=True))
        )
        self.assertIn(
            "could not be determined", NewMode.objects.get(value="?").description
        )

        apps = self.migrate(self.before)
        OldChant = apps.get_model("main_app", "Chant")
        for text, expected in texts.items():
            with self.subTest(back=text):
                self.assertEqual(OldChant.objects.get(id=ids[text]).mode, expected)
        OldSequence = apps.get_model("main_app", "Sequence")
        self.assertEqual(OldSequence.objects.get(id=sequence_id).mode, "1*")


class ModeDropdownTest(TestCase):
    def setUp(self) -> None:
        self.eight = make_fake_mode("8")
        # "?" is on the list from the start (0049); give it a known description.
        self.question = make_fake_mode("?")
        self.question.description = "Not known"
        self.question.save()
        self.legacy = Mode.objects.create(value="Gd", legacy=True)

    def test_new_chant_is_not_offered_legacy_modes(self) -> None:
        offered = list(ChantCreateForm().fields["mode"].queryset)
        self.assertIn(self.eight, offered)
        self.assertNotIn(self.legacy, offered)

    def test_chant_with_a_legacy_mode_keeps_it(self) -> None:
        chant = make_fake_chant(mode=self.legacy)
        form = ChantEditForm(instance=chant)
        self.assertIn(self.legacy, form.fields["mode"].queryset)

    def test_legacy_mode_refused_for_another_chant(self) -> None:
        chant = make_fake_chant(mode=self.eight)
        field = ChantEditForm(instance=chant).fields["mode"]
        with self.assertRaises(ValidationError):
            field.clean(str(self.legacy.id))
        self.assertEqual(field.clean(str(self.eight.id)), self.eight)

    def test_dropdown_shows_only_the_mode(self) -> None:
        # The description is only the hover text on the chant page.
        field = ChantCreateForm().fields["mode"]
        self.assertEqual(field.label_from_instance(self.question), "?")
        self.assertEqual(field.label_from_instance(self.eight), "8")

    def test_bulk_edit_row_choices(self) -> None:
        modes = Mode.objects.in_bulk()
        values = [label for _, label in offered_modes(modes, None)]
        self.assertNotIn("Gd", values)
        values = [label for _, label in offered_modes(modes, self.legacy.id)]
        self.assertIn("Gd", values)


class ModeOnPagesTest(TestCase):
    def test_hover_text_on_the_chant_page(self) -> None:
        mode = make_fake_mode("?")
        mode.description = "Not known"
        mode.save()
        chant = make_fake_chant(mode=mode)
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        # The Bootstrap tooltip used elsewhere on the site (static/js/tooltips.js).
        self.assertContains(
            response,
            '<span tabindex="0" data-bs-toggle="tooltip" data-bs-title="Not known"'
            ' aria-label="?: Not known">?</span>',
            html=True,
        )

    def test_no_hover_text_without_a_description(self) -> None:
        chant = make_fake_chant(mode="8")
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        self.assertNotContains(response, 'title=""')

    def test_chant_page_json_gives_the_text(self) -> None:
        chant = make_fake_chant(mode="8")
        response = self.client.get(
            reverse("chant-detail", args=[chant.id]), HTTP_ACCEPT="application/json"
        )
        self.assertEqual(response.json()["chant"]["mode"], "8")

    def test_json_node_gives_mode_as_text(self) -> None:
        for record in (make_fake_chant(mode="*8"), make_fake_sequence()):
            with self.subTest(record=record.__class__.__name__):
                response = self.client.get(
                    reverse("json-node-export", args=[record.id])
                )
                node = json.loads(response.content)
                self.assertNotIn("mode_id", node)
                self.assertEqual(
                    node["mode"], record.mode.value if record.mode else None
                )

    def test_csv_export_gives_mode_as_text(self) -> None:
        source = make_fake_source(published=True)
        make_fake_chant(source=source, mode="*8")
        response = self.client.get(reverse("csv-export", args=[source.id]))
        rows = list(csv.DictReader(io.StringIO(response.content.decode())))
        self.assertEqual(rows[0]["mode"], "*8")

    def test_search_by_mode_text(self) -> None:
        source = make_fake_source(published=True)
        chant = make_fake_chant(source=source, mode="*8")
        make_fake_chant(source=source, mode="8")
        response = self.client.get(reverse("chant-search"), {"mode": "*8"})
        self.assertEqual([c.id for c in response.context["chants"]], [chant.id])

    def test_sort_by_mode(self) -> None:
        source = make_fake_source(published=True)
        for value in ("3", "1", "2"):
            make_fake_chant(
                source=source,
                mode=value,
                manuscript_full_text_std_spelling="zzmodesorttest",
            )
        response = self.client.get(
            reverse("chant-search"),
            {
                "keyword": "zzmodesorttest",
                "op": "contains",
                "order": "mode",
                "sort": "asc",
            },
        )
        self.assertEqual(
            [c.mode_value for c in response.context["chants"]][:3], ["1", "2", "3"]
        )


class ModeAdminTest(TestCase):
    def setUp(self) -> None:
        self.client.force_login(make_fake_user(is_superuser=True))

    def test_list_shows_counts(self) -> None:
        make_fake_chant(mode="8")
        response = self.client.get(reverse("admin:main_app_mode_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Chants")

    def test_mode_in_use_cannot_be_deleted(self) -> None:
        chant = make_fake_chant(mode="8")
        with self.assertRaises(ProtectedError):
            chant.mode.delete()
        # The admin doesn't offer it either, rather than listing every chant.
        response = self.client.get(
            reverse("admin:main_app_mode_delete", args=[chant.mode.id])
        )
        self.assertEqual(response.status_code, 403)

    def test_unused_mode_can_be_deleted_in_the_admin(self) -> None:
        mode = make_fake_mode("unused")
        response = self.client.post(
            reverse("admin:main_app_mode_delete", args=[mode.id]), {"post": "yes"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Mode.objects.filter(id=mode.id).exists())


class CleanUpModesTest(TestCase):
    def run_command(self, dry_run: bool = False) -> str:
        out = io.StringIO()
        call_command("clean_up_modes", dry_run=dry_run, stdout=out)
        return out.getvalue()

    def setUp(self) -> None:
        Mode.objects.create(value="8*", legacy=True)
        Mode.objects.create(value="Gd", legacy=True)
        Mode.objects.create(value="M", legacy=True)
        Mode.objects.create(value="VIII", legacy=True)
        Mode.objects.create(value="5/7?", legacy=True)  # Anna: leave as it is
        self.star = make_fake_chant(mode="8*")
        self.letter = make_fake_chant(mode="Gd")
        self.polyphony = make_fake_chant(mode="M")
        self.undecided = make_fake_chant(mode="VIII")
        self.unanswered = make_fake_chant(mode="5/7?")
        self.plain = make_fake_chant(mode="8")

    def modes(self) -> list:
        return [
            Chant.objects.get(pk=chant.pk).mode
            for chant in (self.star, self.letter, self.polyphony, self.undecided)
        ]

    def test_dry_run_changes_nothing(self) -> None:
        before = self.modes()
        out = self.run_command(dry_run=True)
        self.assertEqual(self.modes(), before)
        self.assertIn('"8*" -> "*8": 1 chant(s)', out)
        self.assertIn("Would change 4 chant(s)", out)
        self.assertIn('"VIII" -> "8": 1 chant(s)', out)
        self.assertIn('"5/7?" (1)', out)

    def test_run_maps_each_value(self) -> None:
        self.run_command()
        star, letter, polyphony, undecided = self.modes()
        self.assertEqual(star.value, "*8")
        self.assertEqual(letter.value, "[Gd]")
        self.assertTrue(letter.legacy)
        self.assertIsNone(polyphony)
        self.assertEqual(undecided.value, "8")  # Anna: VIII is 8
        self.assertEqual(Chant.objects.get(pk=self.unanswered.pk).mode.value, "5/7?")
        self.assertEqual(Chant.objects.get(pk=self.plain.pk).mode.value, "8")
        # Modes no chant uses any more stay on the list, as legacy, so the
        # "mode before" revisions can still be restored.
        kept = Mode.objects.filter(value__in=["8*", "Gd", "M"])
        self.assertEqual(kept.count(), 3)
        self.assertTrue(all(kept.values_list("legacy", flat=True)))

    def test_each_chant_gets_its_own_before_and_after_revisions(self) -> None:
        self.run_command()
        versions = Version.objects.get_for_object(self.star)
        self.assertEqual(versions.count(), 2)
        self.assertIn("clean_up_modes", versions[0].revision.comment)

    def test_second_run_changes_nothing(self) -> None:
        self.run_command()
        out = self.run_command()
        self.assertIn("Changed 0 chant(s)", out)


class ImportUnknownModeTest(TestCase):
    def setUp(self) -> None:
        User.objects.create(id=1)
        self.source = make_fake_source()
        make_fake_mode("8")

    def run_import(self, mode: str) -> None:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", delete=False, encoding="utf-8"
        ) as f:
            f.write(f"source_id,folio,sequence,mode\n{self.source.id},001r,1,{mode}\n")
        call_command("import_chants_from_csv", f.name, stdout=io.StringIO())

    def test_known_mode_is_linked(self) -> None:
        self.run_import("8")
        self.assertEqual(Chant.objects.get(source=self.source).mode.value, "8")

    def test_unknown_mode_is_refused(self) -> None:
        with self.assertRaises(CommandError):
            self.run_import("Mode 8")
        self.assertFalse(Chant.objects.filter(source=self.source).exists())


class ModeEdgeCasesTest(TestCase):
    """Edge cases found while testing the Mode list more widely."""

    def setUp(self) -> None:
        self.admin = make_fake_user(is_superuser=True)
        self.client.force_login(self.admin)

    def test_description_is_escaped_on_the_chant_page(self) -> None:
        mode = make_fake_mode("?")
        mode.description = '"><script>alert(1)</script>'
        mode.save()
        chant = make_fake_chant(mode=mode)
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;")

    def test_create_chant_without_a_mode(self) -> None:
        source = make_fake_source()
        response = self.client.post(
            reverse("chant-create", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "Amen",
                "folio": "001r",
                "c_sequence": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(Chant.objects.get(source=source).mode)

    def test_create_chant_with_a_mode(self) -> None:
        source = make_fake_source()
        star_eight = make_fake_mode("*8")
        self.client.post(
            reverse("chant-create", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "Amen",
                "folio": "001r",
                "c_sequence": "1",
                "mode": star_eight.id,
            },
        )
        self.assertEqual(Chant.objects.get(source=source).mode, star_eight)

    def test_create_refuses_a_legacy_mode(self) -> None:
        indexer = make_fake_user()
        source = make_fake_source()
        source.current_editors.add(indexer)
        self.client.force_login(indexer)
        legacy = Mode.objects.create(value="Gd", legacy=True)
        response = self.client.post(
            reverse("chant-create", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "Amen",
                "folio": "001r",
                "c_sequence": "1",
                "mode": legacy.id,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("mode", response.context["form"].errors)
        self.assertFalse(Chant.objects.filter(source=source).exists())

    def test_moving_off_a_legacy_mode_stops_offering_it(self) -> None:
        legacy = Mode.objects.create(value="Gd", legacy=True)
        chant = make_fake_chant(mode=legacy)
        chant.mode = make_fake_mode("8")
        chant.save()
        offered = ChantEditForm(instance=chant).fields["mode"].queryset
        self.assertNotIn(legacy, offered)

    def test_renaming_a_mode_changes_every_chant_using_it(self) -> None:
        mode = make_fake_mode("VIII")
        chant = make_fake_chant(mode=mode)
        mode.value = "8T"
        mode.save()
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        self.assertContains(response, "8T")
        self.assertEqual(Chant.objects.get(pk=chant.pk).mode.value, "8T")

    def test_reverting_a_version_saved_after_the_change(self) -> None:
        import reversion  # type: ignore[import-untyped]

        chant = make_fake_chant(mode="8")
        with reversion.create_revision():
            chant.save()
        with reversion.create_revision():
            chant.mode = make_fake_mode("7")
            chant.save()
        Version.objects.get_for_object(chant).last().revision.revert()
        self.assertEqual(Chant.objects.get(pk=chant.pk).mode.value, "8")


class BulkEditLegacyModeTest(TestCase):
    """A crafted bulk-edit POST can't give a row a legacy mode it didn't have."""

    def test_legacy_mode_refused_for_a_row_without_it(self) -> None:
        from main_app.forms import BrowseChantsBulkEditFormset

        source = make_fake_source()
        chant = make_fake_chant(source=source, mode="8")
        legacy = Mode.objects.create(value="Gd", legacy=True)
        formset = BrowseChantsBulkEditFormset(
            queryset=Chant.objects.filter(pk=chant.pk)
        )
        data = {
            f"chant_set-{key}": str(value)
            for key, value in formset.management_form.initial.items()
        }
        data.update(
            {
                f"chant_set-0-{key}": "" if value is None else str(value)
                for key, value in formset.forms[0].initial.items()
            }
        )
        data["chant_set-0-mode"] = str(legacy.id)
        posted = BrowseChantsBulkEditFormset(
            data, queryset=Chant.objects.filter(pk=chant.pk)
        )
        self.assertFalse(posted.is_valid())
        self.assertIn("mode", posted.forms[0].errors)


class QueryCountTest(TestCase):
    """Listing more chants doesn't add a query per chant for its mode."""

    def count_queries(self, url: str, params: dict) -> int:
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as ctx:
            self.assertEqual(self.client.get(url, params).status_code, 200)
        return len(ctx.captured_queries)

    def test_chant_search_and_source_pages(self) -> None:
        make_fake_segment(id=settings.CANTUS_SEGMENT_ID, name="CANTUS Database")
        source = make_fake_source(published=True)
        for _ in range(3):
            make_fake_chant(source=source, manuscript_full_text_std_spelling="zzq amen")
        pages = [
            (reverse("chant-search"), {"keyword": "zzq", "op": "contains"}),
            (reverse("browse-chants", args=[source.id]), {}),
            (reverse("source-inventory", args=[source.id]), {}),
            (reverse("csv-export", args=[source.id]), {}),
        ]
        few = [self.count_queries(url, params) for url, params in pages]
        for i in range(12):
            make_fake_chant(
                source=source,
                manuscript_full_text_std_spelling="zzq amen",
                mode=str(i % 8 + 1),
            )
        many = [self.count_queries(url, params) for url, params in pages]
        for (url, _), a, b in zip(pages, few, many):
            with self.subTest(url=url):
                self.assertLessEqual(
                    b - a, 2, f"{url}: {a} queries for 3 chants, {b} for 15"
                )


class ImportLegacyAndEmptyModeTest(TestCase):
    def setUp(self) -> None:
        User.objects.create(id=1)
        self.source = make_fake_source()
        Mode.objects.create(value="Gd", legacy=True)

    def run_import(self, mode: str) -> Chant:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", delete=False, encoding="utf-8"
        ) as f:
            f.write(f"source_id,folio,sequence,mode\n{self.source.id},001r,1,{mode}\n")
        call_command("import_chants_from_csv", f.name, stdout=io.StringIO())
        return Chant.objects.get(source=self.source)

    def test_legacy_mode_is_accepted_on_import(self) -> None:
        self.assertEqual(self.run_import("Gd").mode.value, "Gd")

    def test_empty_mode_is_no_mode(self) -> None:
        self.assertIsNone(self.run_import("").mode)


class SearchModeDropdownTest(TestCase):
    """Every search page uses the same searchable Mode box (#649)."""

    def setUp(self) -> None:
        make_fake_mode("8")
        Mode.objects.create(value="[Gd]", legacy=True)

    def assert_mode_box(self, response, element_id: str) -> None:
        content = response.content.decode()
        self.assertIn('data-autocomplete-light-url="/mode-autocomplete/"', content)
        self.assertRegex(
            content, rf'<select[^>]*id="{element_id}"|id="{element_id}"[^>]*>'
        )

    def test_chant_search(self) -> None:
        response = self.client.get(reverse("chant-search"), {"mode": "8"})
        self.assert_mode_box(response, "id_mode")
        self.assertContains(
            response, '<option value="8" selected>8</option>', html=True
        )

    def test_search_in_a_source(self) -> None:
        source = make_fake_source(published=True)
        response = self.client.get(reverse("chant-search-ms", args=[source.id]))
        self.assert_mode_box(response, "id_mode")

    def test_canadian_chant_db_search(self) -> None:
        response = self.client.get(reverse("ccdb-chant-search"), {"mode": "8"})
        self.assert_mode_box(response, "id_mode")

    def test_melody_search(self) -> None:
        # Its script looks for id="mode".
        response = self.client.get(reverse("melody-search"), {"mode": "8"})
        self.assert_mode_box(response, "mode")
        self.assertRegex(
            response.content.decode(), r'<option value="8" selected>8</option>'
        )

    def test_autocomplete_sends_the_value_and_lists_legacy_modes_last(self) -> None:
        # Results come 10 at a time, loaded as you scroll (like Feast).
        first = self.client.get(reverse("mode-autocomplete")).json()
        self.assertTrue(first["pagination"]["more"])
        self.assertEqual(first["results"][0]["id"], "1")
        last = self.client.get(reverse("mode-autocomplete"), {"page": 2}).json()
        # Plain value, no label.
        self.assertEqual(last["results"][-1]["id"], "[Gd]")
        self.assertEqual(last["results"][-1]["text"], "[Gd]")
        typed = self.client.get(reverse("mode-autocomplete"), {"q": "[g"}).json()
        self.assertEqual([r["id"] for r in typed["results"]], ["[Gd]"])

    def test_melody_search_still_matches_contains(self) -> None:
        source = make_fake_source(published=True)
        for value in ("8", "8T", "*8", "7"):
            make_fake_chant(source=source, mode=value, volpiano="1---g--h--j---3")
        response = self.client.get(
            reverse("ajax-melody-search"),
            {"notes": "ghj", "anywhere": "true", "mode": "8"},
        )
        modes = {result["mode"] for result in response.json()["results"]}
        self.assertEqual(modes, {"8", "8T", "*8"})


class EditorsPickLegacyModesTest(TestCase):
    """Anna (#2023): editors may pick legacy modes, e.g. for Benedicamus Domino."""

    def setUp(self) -> None:
        self.legacy = Mode.objects.create(value="[8C]", legacy=True)
        self.editor = make_fake_user(groups=[(make_groups()["editor"], None)])
        self.indexer = make_fake_user()

    def test_dropdown_by_user(self) -> None:
        for user, sees in (
            (self.editor, True),
            (make_fake_user(is_superuser=True), True),
            (self.indexer, False),
            (None, False),
        ):
            with self.subTest(user=user):
                offered = ChantCreateForm(user=user).fields["mode"].queryset
                self.assertEqual(self.legacy in offered, sees)

    def test_expired_editor_membership_does_not_count(self) -> None:
        from datetime import date, timedelta

        expired = make_fake_user(
            groups=[
                (Group.objects.get(name="editor"), date.today() - timedelta(days=1))
            ]
        )
        offered = ChantCreateForm(user=expired).fields["mode"].queryset
        self.assertNotIn(self.legacy, offered)

    def test_legacy_modes_come_last(self) -> None:
        values = [
            m.value for m in ChantCreateForm(user=self.editor).fields["mode"].queryset
        ]
        self.assertEqual(values[-1], "[8C]")

    def test_editor_can_create_a_chant_with_a_legacy_mode(self) -> None:
        source = make_fake_source()
        source.current_editors.add(self.editor)
        self.client.force_login(self.editor)
        self.client.post(
            reverse("chant-create", args=[source.id]),
            {
                "manuscript_full_text_std_spelling": "Benedicamus domino",
                "folio": "001r",
                "c_sequence": "1",
                "mode": self.legacy.id,
            },
        )
        self.assertEqual(Chant.objects.get(source=source).mode, self.legacy)

    def test_bulk_edit_rows_for_editors(self) -> None:
        from main_app.forms import BrowseChantsBulkEditFormset

        chant = make_fake_chant(mode="8")
        queryset = Chant.objects.filter(pk=chant.pk)
        editor_row = BrowseChantsBulkEditFormset(
            queryset=queryset, user=self.editor
        ).forms[0]
        indexer_row = BrowseChantsBulkEditFormset(
            queryset=queryset, user=self.indexer
        ).forms[0]
        self.assertIn("[8C]", [label for _, label in editor_row.fields["mode"].choices])
        self.assertNotIn(
            "[8C]", [label for _, label in indexer_row.fields["mode"].choices]
        )


class CleanUpPositionsTest(TestCase):
    """Anna (#2023): 01, 02, 3.2 and 10 were positions typed into Mode."""

    def test_mode_cleared_and_value_moved_to_an_empty_position(self) -> None:
        for value in ("01", "02", "?4"):
            Mode.objects.get_or_create(value=value, defaults={"legacy": True})
        same = make_fake_chant(mode="01", position="01")
        empty = make_fake_chant(mode="02", position="")
        other = make_fake_chant(mode="02", position="?")
        question = make_fake_chant(mode="?4")
        call_command("clean_up_modes", stdout=io.StringIO())
        for chant, position in ((same, "01"), (empty, "02"), (other, "?")):
            chant = Chant.objects.get(pk=chant.pk)
            with self.subTest(chant=chant.pk):
                self.assertIsNone(chant.mode)
                self.assertEqual(chant.position, position)
        self.assertEqual(Chant.objects.get(pk=question.pk).mode.value, "4?")


class EditorsSeeOnlyBracketedLegacyModesTest(TestCase):
    """Editors get the bracketed modes, not every older value (#2023)."""

    def test_only_bracketed_legacy_modes_for_editors(self) -> None:
        Mode.objects.create(value="[Gd]", legacy=True)
        Mode.objects.create(value="todo", legacy=True)
        editor = make_fake_user(is_superuser=True)
        offered = [
            m.value for m in ChantCreateForm(user=editor).fields["mode"].queryset
        ]
        self.assertIn("[Gd]", offered)
        self.assertNotIn("todo", offered)
        # A chant that has one keeps it.
        chant = make_fake_chant(mode="todo")
        offered = ChantEditForm(instance=chant, user=editor).fields["mode"].queryset
        self.assertIn(chant.mode, offered)


class RestoreBeforeCleanUpTest(TestCase):
    """CodeRabbit on #2417: the "mode before" revision must restore the old mode."""

    def restore_before(self, record) -> None:
        before = Version.objects.get_for_object(record).get(
            revision__comment__contains="mode before"
        )
        before.revision.revert()

    def test_chant(self) -> None:
        Mode.objects.create(value="8*", legacy=True)
        chant = make_fake_chant(mode="8*")
        call_command("clean_up_modes", stdout=io.StringIO())
        self.assertEqual(Chant.objects.get(pk=chant.pk).mode.value, "*8")
        self.restore_before(chant)
        self.assertEqual(Chant.objects.get(pk=chant.pk).mode.value, "8*")

    def test_sequence(self) -> None:
        from main_app.models import Sequence

        sequence = make_fake_sequence()
        sequence.mode = Mode.objects.create(value="Gd", legacy=True)
        sequence.save()
        call_command("clean_up_modes", stdout=io.StringIO())
        self.assertEqual(Sequence.objects.get(pk=sequence.pk).mode.value, "[Gd]")
        self.restore_before(sequence)
        self.assertEqual(Sequence.objects.get(pk=sequence.pk).mode.value, "Gd")

    def test_kept_modes_are_not_offered(self) -> None:
        Mode.objects.create(value="8*", legacy=True)
        make_fake_chant(mode="8*")
        call_command("clean_up_modes", stdout=io.StringIO())
        offered = (
            ChantCreateForm(user=make_fake_user(is_superuser=True))
            .fields["mode"]
            .queryset
        )
        self.assertFalse(offered.filter(value="8*").exists())


class DataCheckReportQueriesTest(TestCase):
    """CodeRabbit on #2417: the reports' Mode column doesn't cost a query per row."""

    def count(self, check, key: str) -> int:
        from django.test.utils import CaptureQueriesContext

        from main_app.tasks import _format_check_csv

        with CaptureQueriesContext(connection) as ctx:
            _format_check_csv(check(), key)
        return len(ctx.captured_queries)

    def test_blank_cantus_id_report(self) -> None:
        from main_app.tasks import check_blank_cantus_id

        source = make_fake_source(published=True)
        for i in range(3):
            make_fake_chant(source=source, cantus_id="", mode=str(i + 1))
        few = self.count(check_blank_cantus_id, "blank_cantus_id")
        for i in range(12):
            make_fake_chant(source=source, cantus_id="", mode=str(i % 8 + 1))
        many = self.count(check_blank_cantus_id, "blank_cantus_id")
        self.assertEqual(few, many)
