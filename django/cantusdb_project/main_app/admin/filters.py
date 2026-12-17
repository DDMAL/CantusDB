from django.contrib.admin import SimpleListFilter
from django.db.models import Count, Exists, OuterRef, Q

from main_app.models import Chant


class InputFilter(SimpleListFilter):
    template = "admin/input_filter.html"

    def lookups(self, request, model_admin):
        return ((),)

    def get_facet_counts(self, pk_attname, filtered_qs):
        # A typed-in value has no choices to count; without this the admin's
        # "Show counts" fails on the placeholder choice above (IndexError).
        return {}

    def choices(self, changelist):
        all_choice = next(super().choices(changelist))
        all_choice["query_parts"] = (
            (key, value)
            for key, value in changelist.get_filters_params().items()
            if key != self.parameter_name
        )
        yield all_choice


def _filled(field: str) -> Q:
    """A chant field holding text. Matches how a source's melodies are counted
    (signals.update_source_melody_count): neither NULL nor empty."""
    return ~Q(**{f"{field}__isnull": True}) & ~Q(**{field: ""})


class ChantFieldFilter(SimpleListFilter):
    """Chants with or without a value in `field` (#1761)."""

    field: str

    def lookups(self, request, model_admin):
        return (("missing", "Missing"), ("present", "Present"))

    def get_facet_counts(self, pk_attname, filtered_qs):
        # Count on the field directly. Django's default counts each choice with
        # "pk IN (subquery)", which takes minutes over every chant.
        return {
            "0__c": Count(pk_attname, filter=~_filled(self.field)),
            "1__c": Count(pk_attname, filter=_filled(self.field)),
        }

    def queryset(self, request, queryset):
        if self.value() == "missing":
            return queryset.exclude(_filled(self.field))
        if self.value() == "present":
            return queryset.filter(_filled(self.field))
        return queryset


class ChantStdFullTextFilter(ChantFieldFilter):
    title = "full text (standardized spelling)"
    parameter_name = "std_full_text"
    field = "manuscript_full_text_std_spelling"


class ChantMsFullTextFilter(ChantFieldFilter):
    title = "full text (manuscript spelling)"
    parameter_name = "ms_full_text"
    field = "manuscript_full_text"


class ChantVolpianoFilter(ChantFieldFilter):
    title = "melody (volpiano)"
    parameter_name = "volpiano"
    field = "volpiano"


class SourceChantFieldFilter(SimpleListFilter):
    """Sources by how many of their chants have a value in `field`: none, some
    or all. Sources without chants are left out of every choice (#1761)."""

    field: str

    def lookups(self, request, model_admin):
        return (
            ("none", "No chants"),
            ("some", "Some chants"),
            ("all", "All chants"),
        )

    def queryset(self, request, queryset):
        if self.value() not in ("none", "some", "all"):
            return queryset
        chants = Chant.objects.filter(source=OuterRef("pk"))
        queryset = queryset.annotate(
            _has_filled=Exists(chants.filter(_filled(self.field))),
            _has_empty=Exists(chants.exclude(_filled(self.field))),
        )
        if self.value() == "none":
            return queryset.filter(_has_filled=False, _has_empty=True)
        if self.value() == "some":
            return queryset.filter(_has_filled=True, _has_empty=True)
        return queryset.filter(_has_filled=True, _has_empty=False)


class SourceStdFullTextFilter(SourceChantFieldFilter):
    title = "chants with full text (standardized spelling)"
    parameter_name = "std_full_text"
    field = "manuscript_full_text_std_spelling"


class SourceMsFullTextFilter(SourceChantFieldFilter):
    title = "chants with full text (manuscript spelling)"
    parameter_name = "ms_full_text"
    field = "manuscript_full_text"


class SourceVolpianoFilter(SourceChantFieldFilter):
    title = "chants with a melody (volpiano)"
    parameter_name = "volpiano"
    field = "volpiano"
