"""Admin filters for chants and sources missing full text or melodies (#1761)."""

from django.test import TestCase
from django.urls import reverse

from main_app.tests.make_fakes import make_fake_chant, make_fake_source, make_fake_user


class ChantAdminMissingContentFilterTest(TestCase):
    def setUp(self) -> None:
        self.client.force_login(make_fake_user(is_superuser=True))
        self.source = make_fake_source()
        self.full = make_fake_chant(
            source=self.source,
            manuscript_full_text_std_spelling="Ecce dominus",
            manuscript_full_text="Ecce dominus",
            volpiano="1---f---g",
        )
        # empty string and NULL both count as missing
        self.empty = make_fake_chant(
            source=self.source,
            manuscript_full_text_std_spelling="",
            manuscript_full_text="",
            volpiano="",
        )
        self.null = make_fake_chant(
            source=self.source,
            manuscript_full_text_std_spelling=None,
            manuscript_full_text=None,
            volpiano=None,
        )

    def listed(self, params: dict) -> set[int]:
        params = {"source_id": self.source.pk, **params}
        response = self.client.get(reverse("admin:main_app_chant_changelist"), params)
        self.assertEqual(response.status_code, 200)
        return {chant.pk for chant in response.context["cl"].queryset}

    def test_filters(self) -> None:
        for parameter in ("std_full_text", "ms_full_text", "volpiano"):
            with self.subTest(parameter=parameter):
                self.assertEqual(
                    self.listed({parameter: "missing"}),
                    {self.empty.pk, self.null.pk},
                )
                self.assertEqual(self.listed({parameter: "present"}), {self.full.pk})

    def test_filters_combine(self) -> None:
        make_fake_chant(
            source=self.source,
            manuscript_full_text_std_spelling="Ecce",
            manuscript_full_text="Ecce",
            volpiano="",
        )
        self.assertEqual(
            len(self.listed({"ms_full_text": "present", "volpiano": "missing"})), 1
        )


class SourceAdminMissingContentFilterTest(TestCase):
    def setUp(self) -> None:
        self.client.force_login(make_fake_user(is_superuser=True))
        self.none = make_fake_source(shelfmark="none")
        self.some = make_fake_source(shelfmark="some")
        self.all = make_fake_source(shelfmark="all")
        self.no_chants = make_fake_source(shelfmark="no chants")
        for source, melodies in ((self.none, [""]), (self.some, ["1-f", None])):
            for volpiano in melodies:
                make_fake_chant(source=source, volpiano=volpiano)
        make_fake_chant(source=self.all, volpiano="1-f")
        make_fake_chant(source=self.all, volpiano="1-g")

    def listed(self, value: str) -> set[int]:
        response = self.client.get(
            reverse("admin:main_app_source_changelist"), {"volpiano": value}
        )
        self.assertEqual(response.status_code, 200)
        return {source.pk for source in response.context["cl"].queryset}

    def test_none_some_all(self) -> None:
        self.assertEqual(self.listed("none"), {self.none.pk})
        self.assertEqual(self.listed("some"), {self.some.pk})
        self.assertEqual(self.listed("all"), {self.all.pk})

    def test_full_text_filters_load(self) -> None:
        url = reverse("admin:main_app_source_changelist")
        for parameter in ("std_full_text", "ms_full_text"):
            with self.subTest(parameter=parameter):
                response = self.client.get(url, {parameter: "some"})
                self.assertEqual(response.status_code, 200)


class AdminShowCountsTest(TestCase):
    """The admin's "Show counts" (?_facets) works with these filters."""

    def test_show_counts(self) -> None:
        self.client.force_login(make_fake_user(is_superuser=True))
        source = make_fake_source()
        make_fake_chant(source=source, volpiano="1-f")
        make_fake_chant(source=source, volpiano="")
        for name in ("source", "chant"):
            with self.subTest(changelist=name):
                url = reverse(f"admin:main_app_{name}_changelist")
                response = self.client.get(url, {"_facets": "True"})
                self.assertEqual(response.status_code, 200)
        response = self.client.get(
            reverse("admin:main_app_chant_changelist"),
            {"_facets": "True", "source_id": source.pk},
        )
        self.assertContains(response, "Missing (1)")
        self.assertContains(response, "Present (1)")
