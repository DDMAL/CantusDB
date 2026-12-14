from dal import autocomplete
from django.db.models import Q
from django.contrib.auth import get_user_model

from main_app.models import (
    Century,
    Differentia,
    Feast,
    Genre,
    Mode,
    Service,
    Institution,
    Provenance,
)


class ActiveUsersAutocomplete(autocomplete.Select2QuerySetView):
    def get_queryset(self):
        if not self.request.user.is_authenticated:
            return get_user_model().objects.none()
        # pylint: disable=unsupported-binary-operation
        qs = get_user_model().objects.filter(is_active=True).order_by("full_name")
        if self.q:
            qs = qs.filter(
                Q(full_name__istartswith=self.q) | Q(email__istartswith=self.q)
            )
        return qs


class AllUsersAutocomplete(autocomplete.Select2QuerySetView):
    def get_queryset(self):
        if not self.request.user.is_authenticated:
            return get_user_model().objects.none()
        qs = get_user_model().objects.all().order_by("full_name")
        if self.q:
            qs = qs.filter(
                Q(full_name__istartswith=self.q) | Q(email__istartswith=self.q)
            )
        return qs


class CenturyAutocomplete(autocomplete.Select2QuerySetView):
    def get_queryset(self):
        if not self.request.user.is_authenticated:
            return Century.objects.none()
        qs = Century.objects.all().order_by("name")
        if self.q:
            qs = qs.filter(name__istartswith=self.q)
        return qs


class FeastAutocomplete(autocomplete.Select2QuerySetView):
    def get_result_label(self, result):
        if result.description:
            return f"{result.name} – {result.description}"
        return result.name

    def get_queryset(self):
        qs = Feast.objects.all().order_by("name")
        if self.q:
            qs = qs.filter(Q(name__icontains=self.q) | Q(description__icontains=self.q))
        return qs


class ModeAutocomplete(autocomplete.Select2QuerySetView):
    """
    Modes for the chant search's Mode box, typed to filter like Feast (#649).
    The value sent is the mode itself ("8", not its id), so search links stay
    `?mode=8`. Legacy modes are listed after the others, since chants still
    have them. The same box is used on every search page.
    """

    def get_result_value(self, result: Mode) -> str:
        return result.value

    def get_result_label(self, result: Mode) -> str:
        return result.value

    def get_queryset(self):
        qs = Mode.objects.order_by("legacy", "order", "value")
        if self.q:
            qs = qs.filter(value__istartswith=self.q)
        return qs


class ServiceAutocomplete(autocomplete.Select2QuerySetView):
    def get_result_label(self, result: Service) -> str:
        return result.dropdown_label

    def get_queryset(self):
        if not self.request.user.is_authenticated:
            return Service.objects.none()
        qs = Service.objects.all().order_by("name")
        if self.q:
            qs = qs.filter(
                Q(name__istartswith=self.q) | Q(description__icontains=self.q)
            )
        return qs


class GenreAutocomplete(autocomplete.Select2QuerySetView):
    def get_result_label(self, result: Genre) -> str:
        return result.dropdown_label

    def get_queryset(self):
        if not self.request.user.is_authenticated:
            return Genre.objects.none()
        qs = Genre.objects.all().order_by("name")
        if self.q:
            qs = qs.filter(
                Q(name__istartswith=self.q) | Q(description__icontains=self.q)
            )
        return qs


class DifferentiaAutocomplete(autocomplete.Select2QuerySetView):
    # unlike most autocompletes here, not gated behind authentication:
    # it's also used by the public Chant Search "Differentia ID" filter.
    def get_queryset(self):
        qs = Differentia.objects.all().order_by("differentia_id")
        if self.q:
            qs = qs.filter(differentia_id__istartswith=self.q)
        return qs


class ProvenanceAutocomplete(autocomplete.Select2QuerySetView):
    def get_queryset(self):
        if not self.request.user.is_authenticated:
            return Provenance.objects.none()
        qs = Provenance.objects.all().order_by("name")
        if self.q:
            qs = qs.filter(name__icontains=self.q)
        return qs


class ProofreadByAutocomplete(autocomplete.Select2QuerySetView):
    def get_queryset(self):
        if not self.request.user.is_authenticated:
            return get_user_model().objects.none()
        qs = (
            get_user_model()
            .objects.filter(Q(is_superuser=True) | Q(groups_new__name="editor"))
            .distinct()
            .order_by("full_name")
        )
        if self.q:
            qs = qs.filter(
                Q(full_name__istartswith=self.q) | Q(email__istartswith=self.q)
            )
        return qs


class HoldingAutocomplete(autocomplete.Select2QuerySetView):
    def get_queryset(self):
        if not self.request.user.is_authenticated:
            return Institution.objects.none()

        qs = Institution.objects.all().order_by("name")
        if self.q:
            qs = qs.filter(
                Q(name__icontains=self.q)
                | Q(siglum__icontains=self.q)
                | Q(city__istartswith=self.q)
                | Q(country__istartswith=self.q)
            )
        return qs
