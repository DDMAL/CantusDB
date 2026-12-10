"""The Canadian Chant Database's chant search covers only its own sources (#2359)."""

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from main_app.models import Chant
from main_app.tests.make_fakes import (
    make_fake_chant,
    make_fake_segment,
    make_fake_source,
)


class CcdbChantSearchTest(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        ccdb = make_fake_segment(
            id=settings.CCDB_SEGMENT_ID, name="Canadian Chant Database"
        )
        cantus = make_fake_segment(
            id=settings.CANTUS_SEGMENT_ID, name="Cantus Database"
        )
        for segment, incipit in ((ccdb, "Canadian chant"), (cantus, "Cantus chant")):
            chant = make_fake_chant(
                source=make_fake_source(published=True, segment=[segment])
            )
            Chant.objects.filter(pk=chant.pk).update(incipit=incipit)
        cls.cantus = cantus

    def incipits(self, params: dict) -> set[str]:
        response = self.client.get(reverse("ccdb-chant-search"), params)
        self.assertEqual(response.status_code, 200)
        return {row.incipit for row in response.context["chants"]}

    def test_searches_only_the_canadian_chant_database(self) -> None:
        self.assertEqual(self.incipits({"op": "contains"}), {"Canadian chant"})

    def test_ignores_the_database_choice_of_older_links(self) -> None:
        self.assertEqual(
            self.incipits({"op": "contains", "db": self.cantus.pk}), {"Canadian chant"}
        )

    def test_offers_no_database_selector(self) -> None:
        response = self.client.get(reverse("ccdb-chant-search"))
        self.assertNotContains(response, 'name="db"')

    def test_searches_the_indexing_notes(self) -> None:
        # #2180: the view supported it, but the page had no box for it.
        Chant.objects.filter(incipit="Canadian chant").update(
            indexing_notes="Added in a later hand"
        )
        Chant.objects.filter(incipit="Cantus chant").update(
            indexing_notes="Added in a later hand"
        )
        other = make_fake_chant(
            source=Chant.objects.get(incipit="Canadian chant").source
        )
        Chant.objects.filter(pk=other.pk).update(
            incipit="Other Canadian chant", indexing_notes="Rubric only"
        )

        self.assertEqual(
            self.incipits(
                {"indexing_notes": "later hand", "indexing_notes_op": "contains"}
            ),
            {"Canadian chant"},
        )
        self.assertEqual(
            self.incipits(
                {"indexing_notes": "later hand", "indexing_notes_op": "starts_with"}
            ),
            set(),
        )
        self.assertEqual(
            self.incipits(
                {"indexing_notes": "Rubric", "indexing_notes_op": "starts_with"}
            ),
            {"Other Canadian chant"},
        )

    def test_offers_the_indexing_notes_box_and_keeps_the_search(self) -> None:
        response = self.client.get(
            reverse("ccdb-chant-search"),
            {"indexing_notes": "later hand", "indexing_notes_op": "starts_with"},
        )
        self.assertContains(
            response, '<label for="indexingNotesSearch" class="small">', count=1
        )
        self.assertContains(
            response,
            '<input type="text" class="form-control form-control-sm ccdb-search-input"'
            ' name="indexing_notes" id="indexingNotesSearch" value="later hand">',
            html=True,
        )
        self.assertContains(
            response,
            '<option selected value="starts_with">Starts with</option>',
            html=True,
        )
        self.assertContains(
            response, '<option value="contains">Contains</option>', html=True
        )

    def selected_notes_op(self, params: dict) -> str:
        response = self.client.get(reverse("ccdb-chant-search"), params)
        html = response.content.decode()
        start = html.index('id="indexingNotesOp"')
        select = html[start : html.index("</select>", start)]
        return [
            value
            for value in ("contains", "starts_with")
            if f'<option selected value="{value}">' in select
        ][0]

    def test_shows_the_notes_operator_the_search_used(self) -> None:
        # Without an operator the search matches the start of the notes.
        self.assertEqual(self.selected_notes_op({"indexing_notes": "x"}), "starts_with")
        self.assertEqual(
            self.selected_notes_op(
                {"indexing_notes": "x", "indexing_notes_op": "contains"}
            ),
            "contains",
        )
        self.assertEqual(self.selected_notes_op({}), "contains")
        self.assertEqual(self.selected_notes_op({"op": "contains"}), "contains")

    def test_a_page_past_the_last_goes_to_page_one(self) -> None:
        url = reverse("ccdb-chant-search")
        response = self.client.get(
            url, {"op": "contains", "db": self.cantus.pk, "page": 2}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, f"{url}?op=contains&db={self.cantus.pk}")
        self.assertEqual(
            self.incipits({"op": "contains", "page": 1}), {"Canadian chant"}
        )

    def test_a_page_alone_past_the_last_keeps_the_chants(self) -> None:
        # An empty query shows no chants, so page 1 stays in the link.
        url = reverse("ccdb-chant-search")
        response = self.client.get(url, {"page": 2})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, f"{url}?page=1")
        self.assertEqual(self.incipits({"page": 1}), {"Canadian chant"})
