from datetime import timedelta

import reversion
from reversion.models import Version

from django.contrib.postgres.search import SearchQuery
from django.forms import ValidationError
from django.test import TestCase
from django.urls import reverse
from main_app.models import (
    Century,
    Chant,
    Feast,
    Genre,
    Service,
    Sequence,
    Source,
    SourceURL,
)
from .make_fakes import (
    make_fake_century,
    make_fake_chant,
    make_fake_feast,
    make_fake_genre,
    make_fake_institution,
    make_fake_service,
    make_fake_sequence,
    make_fake_source,
    make_fake_user,
)

# run with `python -Wa manage.py test main_app.tests.test_models`
# the -Wa flag tells Python to display deprecation warnings


class CenturyModelTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        # Set up non-modified objects used by all test methods
        make_fake_century()

    def test_name_label(self):
        # Using first() is better than hardcoding the pk like Century.objects.get(pk=1)
        # because the pk sequence is not reset between test cases,
        # even though objects created by other tests are removed from db
        century = Century.objects.first()
        field_label = century._meta.get_field("name").verbose_name
        self.assertEqual(field_label, "name")

    def test_name_max_length(self):
        century = Century.objects.first()
        max_length = century._meta.get_field("name").max_length
        self.assertEqual(max_length, 255)

    def test_display_name(self):
        century = Century.objects.first()
        display_name = century.display_name
        name_str = century.__str__()
        self.assertEqual(display_name, name_str)


class ChantModelTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        source = make_fake_source()
        make_fake_chant(source=source)

    def test_get_ci_url(self):
        chant = Chant.objects.first()
        ci_url = chant.get_ci_url()
        ci_url_correct = "https://cantusindex.org/id/{}".format(chant.cantus_id)
        self.assertEqual(ci_url, ci_url_correct)

    def test_index_components(self):
        chant = Chant.objects.first()
        weight_search_term_dict = chant.index_components()
        expected_dict = {
            "A": (
                " ".join(
                    filter(
                        None,
                        [
                            chant.incipit,
                            chant.manuscript_full_text,
                            chant.manuscript_full_text_std_spelling,
                            chant.source.title,
                        ],
                    )
                )
            ),
            "B": (
                " ".join(
                    filter(
                        None, [chant.genre.name, chant.feast.name, chant.service.name]
                    )
                )
            ),
        }
        self.assertEqual(weight_search_term_dict, expected_dict)

    def test_get_concordances(self):
        chant = Chant.objects.first()
        chant_with_same_cantus_id = make_fake_chant(
            cantus_id=chant.cantus_id, source=chant.source
        )
        concordances = chant.related_chants_by_cantus_id()
        self.assertIn(chant_with_same_cantus_id, concordances)

    def test_display_name(self):
        chant = Chant.objects.first()
        display_name = chant.display_name
        name_str = chant.__str__()
        self.assertEqual(display_name, name_str)

    def test_absolute_url(self):
        chant = Chant.objects.first()
        absolute_url = reverse("chant-detail", args=[str(chant.id)])
        self.assertEqual(chant.get_absolute_url(), absolute_url)

    def test_chant_and_sequence_have_same_fields(self):
        chant_fields = Chant.get_fields_and_properties()
        seq_fields = Sequence.get_fields_and_properties()
        self.assertEqual(chant_fields, seq_fields)

    def test_get_next_chant__same_folio_next_sequence_number(self):
        source = make_fake_source()
        current_folio = "001"
        chant1 = make_fake_chant(
            source=source,
            folio=current_folio,
            c_sequence=1,
        )
        chant2 = make_fake_chant(
            source=source,
            folio=current_folio,
            c_sequence=2,
        )
        self.assertEqual(chant1.get_next_chant(), chant2)

    def test_get_next_chant__recto_to_verso(self):
        source = make_fake_source()
        current_folio = "001r"
        next_folio = "001v"
        chant1 = make_fake_chant(
            source=source,
            folio=current_folio,
            c_sequence=1,
        )
        chant2 = make_fake_chant(
            source=source,
            folio=next_folio,
            c_sequence=1,
        )
        self.assertEqual(chant1.get_next_chant(), chant2)

    def test_get_next_chant__verso_to_recto(self):
        source2 = make_fake_source()
        current_folio = "555v"
        next_folio = "556r"
        chant1 = make_fake_chant(
            source=source2,
            folio=current_folio,
            c_sequence=1,
        )
        chant2 = make_fake_chant(
            source=source2,
            folio=next_folio,
            c_sequence=1,
        )
        self.assertEqual(chant1.get_next_chant(), chant2)

    def test_get_next_chant__one_numbered_page_to_the_next(self):
        source = make_fake_source()
        current_folio = "004"
        next_folio = "005"
        end_of_page_chant = make_fake_chant(
            source=source,
            folio=current_folio,
            c_sequence=2,
        )
        beginning_of_next_page_chant = make_fake_chant(
            source=source,
            folio=next_folio,
            c_sequence=1,
        )
        self.assertEqual(
            end_of_page_chant.get_next_chant(), beginning_of_next_page_chant
        )

    def test_get_next_chant__last_chant_in_manuscript(self):
        source = make_fake_source()
        last_folio_in_ms = "999r"
        last_chant_in_ms = make_fake_chant(
            source=source,
            folio=last_folio_in_ms,
            c_sequence=98,
        )
        self.assertIsNone(last_chant_in_ms.get_next_chant())

    def test_get_next_chant__collision(self):
        # if there are multiple chants with the same source, folio and c_sequence,
        # someone has messed up their data entry, and we should set next_chant to None
        source = make_fake_source()
        current_folio = "444"
        chant1 = make_fake_chant(
            source=source,
            folio=current_folio,
            c_sequence=1,
        )
        chant2a = make_fake_chant(
            source=source,
            folio=current_folio,
            c_sequence=2,
        )
        chant2b = make_fake_chant(
            source=source,
            folio=current_folio,
            c_sequence=2,
        )
        self.assertIsNone(chant1.get_next_chant())

    def test_get_next_chant__lacuna(self):
        # if pages from a manuscript have been lost, the lacuna (gap) is often
        # assigned to the previous folio and given a c_sequence of 99.
        source = make_fake_source()
        first_folio = "500v"
        second_folio = "501r"
        chant1 = make_fake_chant(
            source=source,
            folio=first_folio,
            c_sequence=51,
        )
        lacuna = make_fake_chant(
            source=source,
            folio=first_folio,
            c_sequence=99,
            manuscript_full_text_std_spelling="LACUNA",
        )
        chant3 = make_fake_chant(source=source, folio=second_folio, c_sequence=1)
        self.assertEqual(chant1.get_next_chant(), lacuna)
        self.assertEqual(lacuna.get_next_chant(), chant3)

    def test_incipit_generated_from_fulltext(self):
        """A chant with no existing incipit has one generated from its
        standardized-spelling fulltext upon save."""
        chant: Chant = make_fake_chant(
            manuscript_full_text_std_spelling="Incipit should be five words sheep headphones bongoes"
        )
        self.assertEqual(chant.incipit, "Incipit should be five words")

    def test_incipit_protected_when_not_proofread(self):
        """A hand-curated incipit that differs from its standardized-spelling
        fulltext is not overwritten while the fulltext is unproofread, even when
        the fulltext changes (issue #1803)."""
        chant: Chant = make_fake_chant(
            incipit="Hand-curated incipit",
            manuscript_full_text_std_spelling="Automatic incipit would read quite differently",
            manuscript_full_text_std_proofread=False,
        )
        chant.manuscript_full_text_std_spelling = (
            "Completely different replacement fulltext now"
        )
        chant.save()
        chant.refresh_from_db()
        self.assertEqual(chant.incipit, "Hand-curated incipit")

    def test_incipit_protected_when_proofread_flag_is_null(self):
        """A NULL proofread flag counts as unproofread, so it protects a
        curated incipit exactly as a False flag does (issue #1803)."""
        chant: Chant = make_fake_chant(
            incipit="Hand-curated incipit",
            manuscript_full_text_std_spelling="Automatic incipit would read quite differently",
            manuscript_full_text_std_proofread=None,
        )
        chant.manuscript_full_text_std_spelling = (
            "Completely different replacement fulltext now"
        )
        chant.save()
        chant.refresh_from_db()
        self.assertEqual(chant.incipit, "Hand-curated incipit")

    def test_incipit_resynced_when_fulltext_marked_proofread(self):
        """When the standardized-spelling fulltext is marked proofread, the
        incipit re-syncs to it (issue #1803)."""
        chant: Chant = make_fake_chant(
            incipit="Hand-curated incipit",
            manuscript_full_text_std_spelling="Corrected fulltext after proofreading is complete",
            manuscript_full_text_std_proofread=False,
        )
        chant.manuscript_full_text_std_proofread = True
        chant.save()
        chant.refresh_from_db()
        self.assertEqual(chant.incipit, "Corrected fulltext after proofreading is")

    def test_incipit_tracks_fulltext_once_proofread(self):
        """The incipit keeps tracking a proofread fulltext on later saves.
        `incipit` is read-only in the admin and absent from both chant forms,
        so re-deriving it from the proofread fulltext is the only way a wrong
        incipit can be corrected (issue #1803)."""
        chant: Chant = make_fake_chant(
            manuscript_full_text_std_spelling="Original fulltext before the correction was made",
            manuscript_full_text_std_proofread=True,
        )
        chant.manuscript_full_text_std_spelling = (
            "Corrected fulltext after proofreading is complete"
        )
        chant.save()
        chant.refresh_from_db()
        self.assertEqual(chant.incipit, "Corrected fulltext after proofreading is")

        # A wrong incipit already stored in the database is repaired by an
        # ordinary save, which is what `touch_all_chants` relies on.
        Chant.objects.filter(id=chant.id).update(incipit="Wrong stored incipit")
        Chant.objects.get(id=chant.id).save()
        chant.refresh_from_db()
        self.assertEqual(chant.incipit, "Corrected fulltext after proofreading is")

    def test_search_vector_indexes_regenerated_incipit(self):
        """The search vector is rebuilt after the incipit is regenerated, so it
        indexes the incipit the row actually holds rather than the one it held
        before the save (issue #1803)."""
        chant: Chant = make_fake_chant(
            incipit="Hand-curated zamzummim incipit",
            manuscript_full_text_std_spelling="Automatic incipit would read quite differently",
            manuscript_full_text_std_proofread=False,
        )
        stale_incipit_indexed = Chant.objects.filter(
            id=chant.id, search_vector=SearchQuery("zamzummim")
        )
        self.assertTrue(
            stale_incipit_indexed.exists(),
            "expected the protected incipit to be indexed while unproofread",
        )

        chant.manuscript_full_text_std_proofread = True
        chant.save()
        chant.refresh_from_db()
        self.assertEqual(chant.incipit, "Automatic incipit would read quite")
        self.assertFalse(
            stale_incipit_indexed.exists(),
            "search vector still indexes the incipit the row no longer holds",
        )

    def test_generated_incipit_recorded_in_active_revision(self):
        """When a save regenerates the incipit, the value stored in the active
        django-reversion revision matches the regenerated incipit rather than
        the pre-sync value (issue #1803)."""
        chant: Chant = make_fake_chant(
            incipit="Hand-curated incipit",
            manuscript_full_text_std_spelling="Corrected fulltext after proofreading is complete",
            manuscript_full_text_std_proofread=False,
        )
        chant.manuscript_full_text_std_proofread = True
        with reversion.create_revision():
            chant.save()
        expected: str = "Corrected fulltext after proofreading is"
        chant.refresh_from_db()
        self.assertEqual(chant.incipit, expected)
        version = Version.objects.get_for_object(chant).first()
        self.assertIsNotNone(version, "expected a reversion Version for the chant")
        self.assertEqual(version.field_dict["incipit"], expected)

    def test_generated_incipit_not_added_to_manually_managed_revision(self):
        """A revision opened with `manage_manually=True` has opted out of
        automatic versioning, so regenerating the incipit must not add a version
        to it (issue #1803)."""
        chant: Chant = make_fake_chant(
            incipit="Hand-curated incipit",
            manuscript_full_text_std_spelling="Corrected fulltext after proofreading is complete",
            manuscript_full_text_std_proofread=False,
        )
        chant.manuscript_full_text_std_proofread = True
        with reversion.create_revision(manage_manually=True):
            chant.save()
        chant.refresh_from_db()
        self.assertEqual(chant.incipit, "Corrected fulltext after proofreading is")
        self.assertFalse(
            Version.objects.get_for_object(chant).exists(),
            "manually managed revision should not have been given a version",
        )


class FeastModelTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        make_fake_feast()

    def test_object_name(self):
        feast = Feast.objects.first()
        self.assertEqual(str(feast), feast.name)

    def test_date_constraints(self):
        def create_fake_feast(month, day):
            make_fake_feast(name="fakeFeast", month=month, day=day)

        self.assertRaises(ValidationError, create_fake_feast, month=13, day=1)
        self.assertRaises(ValidationError, create_fake_feast, month=0, day=1)
        self.assertRaises(ValidationError, create_fake_feast, month=-1, day=1)
        self.assertRaises(ValidationError, create_fake_feast, month=1, day=32)
        self.assertRaises(ValidationError, create_fake_feast, month=1, day=0)
        self.assertRaises(ValidationError, create_fake_feast, month=1, day=-1)

    def test_display_name(self):
        feast = Feast.objects.first()
        display_name = feast.display_name
        name_str = feast.__str__()
        self.assertEqual(display_name, name_str)

    def test_absolute_url(self):
        feast = Feast.objects.first()
        absolute_url = reverse("feast-detail", args=[str(feast.id)])
        self.assertEqual(feast.get_absolute_url(), absolute_url)

    def test_update_prefix_field_signal(self):
        feast = make_fake_feast()
        feast_code = "12345678"
        expected_prefix = feast_code[:2]
        feast.feast_code = feast_code
        feast.save()
        feast.refresh_from_db()
        self.assertEqual(feast.feast_code, feast_code)
        self.assertEqual(feast.prefix, expected_prefix)

        feast.feast_code = None
        feast.save()
        feast.refresh_from_db()
        self.assertIs(feast.feast_code, None)
        self.assertEqual(feast.prefix, "")

        feast.feast_code = ""
        feast.save()
        feast.refresh_from_db()
        self.assertIs(feast.feast_code, "")
        self.assertEqual(feast.prefix, "")


class GenreModelTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        make_fake_genre()

    def test_string_representation(self):
        genre = Genre.objects.first()
        self.assertEqual(str(genre), f"[{genre.name}] {genre.description}")

    def test_display_name(self):
        genre = Genre.objects.first()
        display_name = genre.display_name
        name_str = genre.__str__()
        self.assertEqual(display_name, name_str)

    def test_absolute_url(self):
        genre = Genre.objects.first()
        absolute_url = reverse("genre-detail", args=[str(genre.id)])
        self.assertEqual(genre.get_absolute_url(), absolute_url)


class ServiceModelTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        make_fake_service()

    def test_object_string_representation(self):
        service = Service.objects.first()
        self.assertEqual(str(service), f"[{service.name}] {service.description}")

    def test_display_name(self):
        service = Service.objects.first()
        display_name = service.display_name
        name_str = service.__str__()
        self.assertEqual(display_name, name_str)

    def test_absolute_url(self):
        service = Service.objects.first()
        absolute_url = reverse("service-detail", args=[str(service.id)])
        self.assertEqual(service.get_absolute_url(), absolute_url)


class SequenceModelTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        make_fake_sequence()

    def test_display_name(self):
        sequence = Sequence.objects.first()
        display_name = sequence.display_name
        name_str = sequence.__str__()
        self.assertEqual(display_name, name_str)

    def test_absolute_url(self):
        sequence = Sequence.objects.first()
        absolute_url = reverse("sequence-detail", args=[str(sequence.id)])
        self.assertEqual(sequence.get_absolute_url(), absolute_url)

    def test_chant_and_sequence_have_same_fields(self):
        chant_fields = Chant.get_fields_and_properties()
        seq_fields = Sequence.get_fields_and_properties()
        self.assertEqual(chant_fields, seq_fields)

    def test_incipit_signal(self):
        """Test whether a sequence's incipit is updated to reflect its title upon save"""
        sequence: Sequence = make_fake_sequence()
        title: str = "Incipit titulus esse debet"
        expected_incipit: str = title
        sequence.title = title
        sequence.save()
        sequence.refresh_from_db()
        observed_incipit: str = sequence.incipit
        self.assertEqual(observed_incipit, expected_incipit)


class SourceModelTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        make_fake_source()

    def test_number_of_chants(self):
        source = Source.objects.first()
        chant = make_fake_chant(source=source)
        sequence = make_fake_sequence(source=source)
        self.assertIn(chant, source.chant_set.all())
        self.assertIn(sequence, source.sequence_set.all())
        self.assertEqual(source.number_of_chants, 2)

    def test_number_of_melodies(self):
        source = Source.objects.first()
        make_fake_chant(source=source, volpiano="1-a-b-c")
        make_fake_chant(source=source, volpiano=None)
        self.assertEqual(source.number_of_melodies, 1)


class SourceLastModifiedTest(TestCase):
    """
    Recounting a source's chants and melodies is not an edit to the source,
    so it must not change when the source was last modified or by whom
    (issue #2304).
    """

    def setUp(self):
        self.editor = make_fake_user()
        self.source = make_fake_source()
        self.source.last_updated_by = self.editor
        self.source.save()
        self.date_updated = Source.objects.get(pk=self.source.pk).date_updated

    def assert_source_not_modified(self) -> Source:
        source = Source.objects.get(pk=self.source.pk)
        self.assertEqual(source.date_updated, self.date_updated)
        self.assertEqual(source.last_updated_by, self.editor)
        return source

    def test_saving_a_chant_updates_counts_only(self):
        make_fake_chant(source=self.source, volpiano="1-a-b-c")
        source = self.assert_source_not_modified()
        self.assertEqual(source.number_of_chants, 1)
        self.assertEqual(source.number_of_melodies, 1)

    def test_editing_a_chant_updates_counts_only(self):
        chant = make_fake_chant(source=self.source, volpiano="1-a-b-c")
        self.date_updated = Source.objects.get(pk=self.source.pk).date_updated
        chant.volpiano = ""
        chant.save()
        source = self.assert_source_not_modified()
        self.assertEqual(source.number_of_melodies, 0)

    def test_deleting_a_chant_updates_counts_only(self):
        chant = make_fake_chant(source=self.source)
        self.date_updated = Source.objects.get(pk=self.source.pk).date_updated
        chant.delete()
        source = self.assert_source_not_modified()
        self.assertEqual(source.number_of_chants, 0)

    def test_saving_a_sequence_updates_counts_only(self):
        make_fake_sequence(source=self.source)
        source = self.assert_source_not_modified()
        self.assertEqual(source.number_of_chants, 1)

    def test_deleting_a_sequence_updates_counts_only(self):
        sequence = make_fake_sequence(source=self.source)
        self.date_updated = Source.objects.get(pk=self.source.pk).date_updated
        sequence.delete()
        source = self.assert_source_not_modified()
        self.assertEqual(source.number_of_chants, 0)

    def test_recount_history_records_the_current_date_and_person(self):
        chant = Chant.objects.get(pk=make_fake_chant(source=self.source).pk)
        chant.source  # loaded with the chant, as in an edit request
        # Another request (e.g. a submission for proofreading) updates the
        # source after `chant.source` was loaded.
        submitter = make_fake_user()
        Source.objects.filter(pk=self.source.pk).update(
            date_updated=self.date_updated + timedelta(days=1),
            last_updated_by=submitter,
        )
        with reversion.create_revision():
            chant.save()
        version = Version.objects.get_for_object(self.source).first()
        # Revisions store dates to the millisecond.
        recorded = version.field_dict["date_updated"]
        expected = self.date_updated + timedelta(days=1)
        self.assertLess(abs(recorded - expected), timedelta(milliseconds=1))
        self.assertEqual(version.field_dict["last_updated_by_id"], submitter.pk)

    def test_editing_the_source_still_updates_its_date(self):
        source = Source.objects.get(pk=self.source.pk)
        source.shelfmark = "MS 1"
        source.save()
        self.assertGreater(
            Source.objects.get(pk=self.source.pk).date_updated, self.date_updated
        )

    def test_display_name(self):
        source = Source.objects.first()
        display_name = source.display_name
        name_str = source.__str__()
        self.assertEqual(display_name, name_str)

    def test_absolute_url(self):
        source = Source.objects.first()
        absolute_url = reverse("source-detail", args=[str(source.id)])
        self.assertEqual(source.get_absolute_url(), absolute_url)

    def test_compose_short_heading(self):
        for description, institution_siglum, expected in (
            ("institution siglum", "V-CVbav", "V-CVbav San Pietro B.79"),
            ("no siglum", None, "Cantus San Pietro B.79"),
            ("empty siglum", "", "Cantus San Pietro B.79"),
            ("placeholder siglum", "XX-NN", "Cantus San Pietro B.79"),
        ):
            with self.subTest(institution_siglum=description):
                self.assertEqual(
                    Source.compose_short_heading(institution_siglum, "San Pietro B.79"),
                    expected,
                )

    def test_short_heading(self):
        """`short_heading` must agree with `compose_short_heading`, which bulk
        exports call directly on column values. See #2025.
        """
        for description, institution, expected in (
            (
                "institution siglum",
                make_fake_institution(siglum="V-CVbav"),
                "V-CVbav San Pietro B.79",
            ),
            (
                "private collector",
                make_fake_institution(is_private_collector=True),
                "Cantus San Pietro B.79",
            ),
            (
                "placeholder siglum",
                make_fake_institution(siglum="XX-NN"),
                "Cantus San Pietro B.79",
            ),
            ("no holding institution", None, "Cantus San Pietro B.79"),
        ):
            with self.subTest(institution=description):
                source = make_fake_source(
                    holding_institution=institution, shelfmark="San Pietro B.79"
                )
                self.assertEqual(source.short_heading, expected)


class SourceExternalImagesTest(TestCase):
    """Tests for the two properties that reconcile the legacy `image_link`
    field with `SourceURL(EXTERNAL_IMAGES)`, which supersedes it.
    """

    LEGACY = "https://example.com/legacy-images"
    SOURCE_URL = "https://example.com/source-url-images"

    def _make_source_url(self, source, url_type, url=SOURCE_URL):
        return SourceURL.objects.create(source=source, url=url, url_type=url_type)

    def test_legacy_field_used_when_no_source_links(self):
        source = make_fake_source(image_link=self.LEGACY)
        self.assertEqual(source.external_images_url, self.LEGACY)
        self.assertIs(source.show_legacy_image_link, True)

    def test_source_url_supersedes_legacy_field(self):
        source = make_fake_source(image_link=self.LEGACY)
        self._make_source_url(source, SourceURL.URLTypes.EXTERNAL_IMAGES)
        # Pages rendering a single link follow the SourceURL...
        self.assertEqual(source.external_images_url, self.SOURCE_URL)
        # ...and pages that render source_links themselves drop the legacy one,
        # rather than showing the same gallery twice.
        self.assertIs(source.show_legacy_image_link, False)

    def test_source_url_used_when_legacy_field_empty(self):
        source = make_fake_source(image_link="")
        self._make_source_url(source, SourceURL.URLTypes.EXTERNAL_IMAGES)
        self.assertEqual(source.external_images_url, self.SOURCE_URL)
        self.assertIs(source.show_legacy_image_link, False)

    def test_other_url_types_do_not_supersede_legacy_field(self):
        source = make_fake_source(image_link=self.LEGACY)
        self._make_source_url(source, SourceURL.URLTypes.IIIF_MANIFEST)
        self._make_source_url(source, SourceURL.URLTypes.HOST_INSTITUTION_RECORD)
        self.assertEqual(source.external_images_url, self.LEGACY)
        self.assertIs(source.show_legacy_image_link, True)

    def test_no_images_anywhere(self):
        source = make_fake_source(image_link="")
        # Both properties are used as `{% if %}` conditions, so a blank
        # image_link must not leak "" through as the URL.
        self.assertIsNone(source.external_images_url)
        self.assertIs(source.show_legacy_image_link, False)

    def test_null_legacy_field(self):
        # image_link is null=True, so None is reachable as well as "".
        source = make_fake_source(image_link=None)
        self.assertIsNone(source.external_images_url)
        self.assertIs(source.show_legacy_image_link, False)

    def test_reads_prefetch_cache_without_extra_queries(self):
        # Both properties iterate source_links in Python rather than filtering
        # in SQL precisely so a prefetching view pays no per-source query. A
        # .filter() here would still pass every test above.
        source = make_fake_source(image_link=self.LEGACY)
        self._make_source_url(source, SourceURL.URLTypes.EXTERNAL_IMAGES)
        prefetched = Source.objects.prefetch_related("source_links").get(id=source.id)
        with self.assertNumQueries(0):
            self.assertEqual(prefetched.external_images_url, self.SOURCE_URL)
            self.assertIs(prefetched.show_legacy_image_link, False)


class ChantSequenceSyncTest(TestCase):
    def test_chant_sequence_sync(self):
        # for each of the models:
        # retrieve all fields of that model
        # go through all of the fields and create a list of tuples of the following format:
        # [
        #    ("field name", "field type"),
        #    ("field name", "field type"), ...
        # ]

        # if the two models are defined such that
        # they specify the same fields (with the same name and type) in the same order,
        # we assert true

        chant_field_names = [
            (f.name, f.get_internal_type()) for f in Chant._meta.get_fields()
        ]
        sequence_field_names = [
            (f.name, f.get_internal_type()) for f in Sequence._meta.get_fields()
        ]
        self.assertEqual(chant_field_names, sequence_field_names)
