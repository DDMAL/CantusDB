"""Lists that must come out in a set order (#2423).

PostgreSQL returns rows in no particular order unless asked; moving the database
to PostgreSQL 17 changed the order of these lists. Each test builds rows whose
creation order, id order and name order disagree, so only the intended order passes.
"""

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from main_app.credits import credited_ids_in_order, credited_in_order
from main_app.forms import SourceEditForm
from main_app.models import Chant, Sequence
from main_app.views.chant import ChantCreateView
from main_app.tests.make_fakes import (
    make_fake_chant,
    make_fake_feast,
    make_fake_segment,
    make_fake_sequence,
    make_fake_source,
    make_fake_user,
)


def positions(content: str, *needles: str) -> list[int]:
    found = [content.find(n) for n in needles]
    assert all(p >= 0 for p in found), (needles, found)
    return found


class CreditedPeopleOrderTest(TestCase):
    def setUp(self) -> None:
        self.source = make_fake_source(published=True)
        # aaron has the smaller id and comes first alphabetically, but is added second.
        self.aaron = make_fake_user()
        self.aaron.full_name = "Aaron Firstname"
        self.aaron.save()
        self.zed = make_fake_user()
        self.zed.full_name = "Zed Lastname"
        self.zed.save()
        for field in ("inventoried_by", "proofreaders", "other_editors"):
            getattr(
                self.source, field
            ).clear()  # make_fake_source credits someone already
            getattr(self.source, field).add(self.zed)
            getattr(self.source, field).add(self.aaron)

    def test_credited_in_order_is_the_order_added(self) -> None:
        self.assertEqual(
            credited_in_order(self.source, "proofreaders"), [self.zed, self.aaron]
        )
        self.assertEqual(
            credited_ids_in_order(self.source, "inventoried_by"),
            [self.zed.id, self.aaron.id],
        )

    def test_unknown_field_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            credited_in_order(self.source, "century")

    def test_source_page_lists_people_in_the_order_added(self) -> None:
        response = self.client.get(reverse("source-detail", args=[self.source.id]))
        content = response.content.decode()
        for label in ("Inventoried by:", "Proofreader", "Additional editor"):
            start = content.find(label)
            zed, aaron = positions(content[start:], "Zed Lastname", "Aaron Firstname")
            self.assertLess(zed, aaron, label)

    def test_chant_page_lists_people_in_the_order_added(self) -> None:
        chant = make_fake_chant(source=self.source)
        response = self.client.get(reverse("chant-detail", args=[chant.id]))
        content = response.content.decode()
        start = content.find("Proofreader")
        zed, aaron = positions(content[start:], "Zed Lastname", "Aaron Firstname")
        self.assertLess(zed, aaron)

    def test_edit_source_boxes_keep_the_order_added(self) -> None:
        form = SourceEditForm(instance=self.source)
        self.assertEqual(form.initial["proofreaders"], [self.zed.id, self.aaron.id])
        html = str(form["proofreaders"])
        zed, aaron = positions(
            html, f'value="{self.zed.id}"', f'value="{self.aaron.id}"'
        )
        self.assertLess(zed, aaron)

    def test_removing_and_adding_keeps_the_others_in_place(self) -> None:
        newcomer = make_fake_user()
        self.source.proofreaders.add(newcomer)
        self.source.proofreaders.remove(self.zed)
        self.assertEqual(
            credited_in_order(self.source, "proofreaders"), [self.aaron, newcomer]
        )


class ChantListOrderTest(TestCase):
    def setUp(self) -> None:
        self.superuser = make_fake_user(is_superuser=True)
        self.first = make_fake_source(published=True)
        self.second = make_fake_source(published=True)
        # Created in an order unlike source/folio/sequence order.
        spec = [
            (self.second, "002r", 1),
            (self.first, "010v", 2),
            (self.second, "001r", 5),
            (self.first, "010v", 1),
            (self.first, "002r", 3),
        ]
        self.chants = [
            make_fake_chant(
                source=s,
                folio=f,
                c_sequence=n,
                cantus_id="order-test",
                volpiano="1---g---h",
            )
            for s, f, n in spec
        ]

    def expected_ids(self) -> list[int]:
        return [
            c.id
            for c in sorted(
                self.chants, key=lambda c: (c.source_id, c.folio, c.c_sequence, c.id)
            )
        ]

    def test_json_cid_order(self) -> None:
        response = self.client.get(reverse("json-cid-export", args=["order-test"]))
        links = [row["chant"]["chantlink"] for row in response.json()["chants"]]
        ids = [int(link.rstrip("/").rsplit("/", 1)[1]) for link in links]
        self.assertEqual(ids, self.expected_ids())

    def test_json_melody_order(self) -> None:
        response = self.client.get(reverse("json-melody-export", args=["order-test"]))
        self.assertEqual([row["nid"] for row in response.json()], self.expected_ids())

    def test_delete_page_lists_chants_by_folio_and_sequence(self) -> None:
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("source-delete", args=[self.first.id]))
        self.assertEqual(response.status_code, 200)
        listed = [c.id for c in response.context["chants"]]
        expected = [
            c.id
            for c in sorted(
                (c for c in self.chants if c.source_id == self.first.id),
                key=lambda c: (c.folio, c.c_sequence, c.id),
            )
        ]
        self.assertEqual(listed, expected)

    def test_inventory_breaks_ties_by_id(self) -> None:
        source = make_fake_source(published=True)
        later = make_fake_chant(source=source, folio="005r", c_sequence=1)
        earlier_ids = sorted(
            [later.id, make_fake_chant(source=source, folio="005r", c_sequence=1).id]
        )
        response = self.client.get(reverse("source-inventory", args=[source.id]))
        tied = [
            c.id
            for c in response.context["chants"]
            if c.folio == "005r" and c.c_sequence == 1
        ]
        self.assertEqual(tied, earlier_ids)

    def test_cantus_id_page_breaks_ties_within_a_siglum(self) -> None:
        # Both sources share a library siglum and shelfmark, and two chants share
        # a folio and sequence, so only the full order puts them in one place.
        self.second.holding_institution = self.first.holding_institution
        self.second.shelfmark = self.first.shelfmark
        self.second.save()
        self.chants.append(
            make_fake_chant(
                source=self.first, folio="010v", c_sequence=1, cantus_id="order-test"
            )
        )
        response = self.client.get(reverse("chant-by-cantus-id", args=["order-test"]))
        self.assertEqual(
            [c.id for c in response.context["chants"]], self.expected_ids()
        )


class SequenceListOrderTest(TestCase):
    def test_sequences_that_tie_are_listed_by_id(self) -> None:
        source = make_fake_source(
            published=True, segment_name="Bower Sequence Database"
        )
        made = [
            make_fake_sequence(source=source, folio="001r", cantus_id="seq-order")
            for _ in range(3)
        ]
        for seq in made:
            seq.s_sequence = "1"
            seq.save()
        response = self.client.get(reverse("sequence-list"))
        listed = [
            s.id for s in response.context["sequences"] if s.source_id == source.id
        ]
        self.assertEqual(listed, sorted(s.id for s in made))
        detail = self.client.get(reverse("sequence-detail", args=[made[1].id]))
        concordances = [s.id for s in detail.context["concordances"]]
        self.assertEqual(concordances, sorted(s.id for s in made))


class SuggestedFeastsOrderTest(TestCase):
    def test_feasts_with_the_same_count_go_by_name(self) -> None:
        source = make_fake_source()
        current = make_fake_feast(name="Current feast")
        # Created so that neither creation nor id order matches name order.
        zeta = make_fake_feast(name="Zeta feast")
        alpha = make_fake_feast(name="Alpha feast")
        often = make_fake_feast(name="Often feast")
        folio = 1
        for following in (zeta, often, alpha, often):
            last = make_fake_chant(
                source=source, feast=current, folio=f"{folio:03d}r", c_sequence=1
            )
            nxt = make_fake_chant(
                source=source, feast=following, folio=f"{folio:03d}r", c_sequence=2
            )
            Chant.objects.filter(pk=last.pk).update(
                is_last_chant_in_feast=True, next_chant=nxt
            )
            folio += 1
        suggested = ChantCreateView().get_suggested_feasts(last)
        self.assertEqual(
            [(feast.name, count) for feast, count in suggested.items()],
            [("Often feast", 2), ("Alpha feast", 1), ("Zeta feast", 1)],
        )


class TiedChantsOrderTest(TestCase):
    """Chants sharing a folio and sequence (#2253) are listed by id everywhere."""

    def setUp(self) -> None:
        self.superuser = make_fake_user(is_superuser=True)
        cantus = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        self.bower = make_fake_segment(id=settings.BOWER_SEGMENT_ID)
        self.source = make_fake_source(published=True, segment=[cantus])
        self.chants = [
            make_fake_chant(source=self.source, folio="003r", c_sequence=n)
            for n in (1, 2, 3)
        ]
        # Put all three on the same folio and sequence, newest first, so the
        # table rows are stored in the opposite of id order.
        for chant in sorted(self.chants, key=lambda c: -c.id):
            Chant.objects.filter(pk=chant.pk).update(c_sequence=1)
        self.ids = sorted(c.id for c in self.chants)

    def test_browse_chants_lists_ties_by_id(self) -> None:
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("browse-chants", args=[self.source.id]))
        self.assertEqual([c.id for c in response.context["chants"]], self.ids)

    def test_source_page_lists_tied_sequences_by_id(self) -> None:
        source = make_fake_source(published=True, segment=[self.bower])
        made = [make_fake_sequence(source=source) for _ in range(3)]
        for seq in sorted(made, key=lambda s: -s.id):
            Sequence.objects.filter(pk=seq.pk).update(s_sequence="1")
        response = self.client.get(reverse("source-detail", args=[source.id]))
        self.assertEqual(
            [s.id for s in response.context["sequences"]], sorted(s.id for s in made)
        )


class PageListsOrderTest(TestCase):
    """Lists on pages that used to tie, or had no order at all."""

    def test_institution_page_lists_sources_by_shelfmark_then_id(self) -> None:
        cantus = make_fake_segment(id=settings.CANTUS_SEGMENT_ID)
        make_fake_segment(id=settings.BOWER_SEGMENT_ID)
        b = make_fake_source(published=True, segment=[cantus], shelfmark="B")
        institution = b.holding_institution
        a = make_fake_source(published=True, segment=[cantus], shelfmark="A")
        a2 = make_fake_source(published=True, segment=[cantus], shelfmark="A")
        for source in (a, a2):
            source.holding_institution = institution
            source.save()
        response = self.client.get(reverse("institution-detail", args=[institution.id]))
        self.assertEqual(
            [s.id for s in response.context["cantus_sources"]], [a.id, a2.id, b.id]
        )

    def test_feast_list_by_code_breaks_ties_by_name(self) -> None:
        zed = make_fake_feast(name="Zed", feast_code="1")
        abe = make_fake_feast(name="Abe", feast_code="1")
        response = self.client.get(reverse("feast-list"), {"sort_by": "feast_code"})
        listed = [f.id for f in response.context["feasts"] if f.feast_code == "1"]
        self.assertEqual(listed, [abe.id, zed.id])

    def test_centuries_are_joined_in_id_order(self) -> None:
        from main_app.models import Century
        from main_app.templatetags.helper_tags import join_absolute_url_links

        first = Century.objects.create(name="12th century")
        second = Century.objects.create(name="13th century")
        html = join_absolute_url_links([second, first], "name", " / ")
        self.assertLess(html.find("12th century"), html.find("13th century"))
