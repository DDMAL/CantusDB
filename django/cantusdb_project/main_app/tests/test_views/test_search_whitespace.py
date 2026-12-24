"""Leading spaces and tabs don't change search results (#2005); a trailing space in the
free-text searches still means "whole word", as it always has."""

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from main_app.models import Chant

CREDIT_FIELDS = (
    "inventoried_by",
    "full_text_entered_by",
    "melodies_entered_by",
    "description_entered_by",
    "proofreaders",
    "other_editors",
    "source_data_contributed_by",
)
from main_app.tests.make_fakes import (
    make_fake_chant,
    make_fake_segment,
    make_fake_source,
    make_fake_user,
)


class SearchWhitespaceTest(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cantus = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        make_fake_segment(id=settings.CCDB_SEGMENT_ID)
        cls.source = make_fake_source(published=True, segment=[cantus])
        chant = make_fake_chant(source=cls.source)
        Chant.objects.filter(pk=chant.pk).update(
            incipit="Alleluia laudate",
            manuscript_full_text_std_spelling="Alleluia laudate pueri",
            cantus_id="003456",
        )
        cls.chant = Chant.objects.get(pk=chant.pk)

    def found(self, url: str, params: dict) -> bool:
        response = self.client.get(url, params)
        self.assertEqual(response.status_code, 200)
        return self.chant in response.context["chants"]

    def test_leading_whitespace_is_ignored(self) -> None:
        pages = (
            reverse("chant-search"),
            reverse("chant-search-ms", args=[self.source.id]),
        )
        for url in pages:
            for value in (" Alleluia", "\tAlleluia", " \tAlleluia", "  Alleluia "):
                with self.subTest(url=url, value=repr(value)):
                    self.assertTrue(
                        self.found(url, {"keyword": value, "op": "starts_with"})
                    )
            with self.subTest(url=url, param="cantus_id"):
                self.assertTrue(self.found(url, {"cantus_id": " 003456 "}))

    def test_global_search_bar_ignores_whitespace(self) -> None:
        self.assertTrue(
            self.found(reverse("chant-search"), {"search_bar": "  Alleluia  "})
        )

    def test_search_form_shows_the_keyword_without_leading_spaces(self) -> None:
        response = self.client.get(
            reverse("chant-search"), {"keyword": "  Alleluia ", "op": "starts_with"}
        )
        self.assertEqual(response.context["keyword"], "Alleluia ")

    def test_a_trailing_space_still_finds_whole_words(self) -> None:
        source = make_fake_source(
            published=True, segment=list(self.source.segment_m2m.all())
        )
        ids = {}
        for incipit in ("Ave Maria gratia", "Avete omnes"):
            chant = make_fake_chant(source=source)
            Chant.objects.filter(pk=chant.pk).update(
                incipit=incipit, manuscript_full_text_std_spelling=incipit
            )
            ids[incipit] = chant.pk
        pages = (reverse("chant-search"), reverse("chant-search-ms", args=[source.id]))
        for url in pages:
            for keyword, expected in (
                ("Ave", {"Ave Maria gratia", "Avete omnes"}),
                ("Ave ", {"Ave Maria gratia"}),
                (" Ave ", {"Ave Maria gratia"}),
            ):
                with self.subTest(url=url, keyword=repr(keyword)):
                    response = self.client.get(
                        url, {"keyword": keyword, "op": "starts_with"}
                    )
                    found = {c.pk for c in response.context["chants"]}
                    self.assertEqual(
                        {name for name, pk in ids.items() if pk in found}, expected
                    )


class SourceIndexingSearchSpacesTest(TestCase):
    """Extra spaces in Browse Sources' indexing search no longer match every source (#2179)."""

    @classmethod
    def setUpTestData(cls) -> None:
        cls.metzinger = make_fake_source(
            published=True, indexing_notes="Inventory by Metzinger"
        )
        cls.nelson = make_fake_source(
            published=True, indexing_notes="Checked by Nelson"
        )
        cls.other = make_fake_source(
            published=True, indexing_notes="Entered by someone else"
        )
        cls.ours = {cls.metzinger.pk, cls.nelson.pk, cls.other.pk}
        # make_fake_source credits random people, whose names could match a term.
        for source in (cls.metzinger, cls.nelson, cls.other):
            for field in CREDIT_FIELDS:
                getattr(source, field).clear()

    def found(self, indexing: str) -> set[int]:
        response = self.client.get(reverse("source-list"), {"indexing": indexing})
        self.assertEqual(response.status_code, 200)
        return {s.pk for s in response.context["sources"]} & self.ours

    def test_extra_spaces_between_words_change_nothing(self) -> None:
        both = {self.metzinger.pk, self.nelson.pk}
        self.assertEqual(self.found("Metzinger Nelson"), both)
        for value in ("Metzinger  Nelson", "Metzinger   Nelson", " Metzinger  Nelson "):
            with self.subTest(value=value):
                self.assertEqual(self.found(value), both)

    def test_one_word_searches_are_unchanged(self) -> None:
        self.assertEqual(self.found("Metzinger"), {self.metzinger.pk})
        self.assertEqual(self.found(" Metzinger "), {self.metzinger.pk})
        self.assertEqual(self.found("nobody-has-this"), set())

    def test_only_spaces_is_like_an_empty_box(self) -> None:
        self.assertEqual(self.found("   "), self.found(""))


class SourceIndexingSearchTextTest(TestCase):
    """Browse Sources' indexing search ignores accents and treats quoted text as a phrase,
    like the general search (#2179)."""

    @classmethod
    def setUpTestData(cls) -> None:
        cls.umlaut = make_fake_source(published=True, indexing_notes="Universität Wien")
        cls.plain = make_fake_source(published=True, indexing_notes="Universitat Graz")
        cls.phrase = make_fake_source(
            published=True, indexing_notes="Ellen Nelson checked"
        )
        cls.reversed = make_fake_source(
            published=True, indexing_notes="Nelson and Ellen"
        )
        cls.credited = make_fake_source(published=True, indexing_notes="")
        cls.ours = {
            s.pk
            for s in (cls.umlaut, cls.plain, cls.phrase, cls.reversed, cls.credited)
        }
        for source in (cls.umlaut, cls.plain, cls.phrase, cls.reversed, cls.credited):
            for field in CREDIT_FIELDS:
                getattr(source, field).clear()
        indexer = make_fake_user()
        indexer.full_name = "José Pérez"
        indexer.save()
        cls.credited.inventoried_by.add(indexer)

    def found(self, indexing: str) -> set[int]:
        response = self.client.get(reverse("source-list"), {"indexing": indexing})
        self.assertEqual(response.status_code, 200)
        return {s.pk for s in response.context["sources"]} & self.ours

    def test_accents_are_ignored_both_ways(self) -> None:
        both = {self.umlaut.pk, self.plain.pk}
        self.assertEqual(self.found("Universitat"), both)
        self.assertEqual(self.found("Universität"), both)

    def test_accents_are_ignored_in_credited_names(self) -> None:
        self.assertEqual(self.found("Jose Perez"), {self.credited.pk})
        self.assertEqual(self.found("Pérez"), {self.credited.pk})

    def test_quoted_text_is_one_phrase(self) -> None:
        self.assertEqual(self.found('"Ellen Nelson"'), {self.phrase.pk})
        self.assertEqual(self.found("Ellen Nelson"), {self.phrase.pk, self.reversed.pk})
        self.assertEqual(
            self.found('"Ellen Nelson" Graz'), {self.phrase.pk, self.plain.pk}
        )
