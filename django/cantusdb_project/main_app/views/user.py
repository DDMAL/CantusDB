from collections import defaultdict
from typing import Dict, Any

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import LogoutView
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.views.generic import DetailView
from django.views.generic import ListView
from extra_views import SearchableListMixin

from main_app.models import Chant, Source
from main_app.permissions import (
    CustomAccessMixin,
    annotate_proofreading_lock,
    user_is_editor,
)
from users.models import User as UserType

# The Source fields that credit users for their work on it
SOURCE_CREDIT_FIELDS = (
    "inventoried_by",
    "full_text_entered_by",
    "melodies_entered_by",
    "description_entered_by",
    "proofreaders",
    "other_editors",
    "source_data_contributed_by",
)


class UserDetailView(CustomAccessMixin, DetailView):  # type: ignore
    """Detail view for User model

    Accessed by /users/<pk>
    """

    model = get_user_model()
    context_object_name = "user"
    template_name = "user_detail.html"

    def test_func(self) -> bool:
        user = self.get_object()
        viewing_user = self.request.user
        return (
            viewing_user.is_superuser
            or user.is_indexer
            or viewing_user == user
            or is_credited_on_a_published_source(user)
        )

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        user = context["user"]

        viewing_user = self.request.user
        if viewing_user.is_superuser or self.user_is_global_viewer:
            base_source_set = Source.objects.all()
        else:
            base_source_set = self.published_and_assigned_sources

        context["inventoried_sources"] = (
            base_source_set.filter(inventoried_by=user)
            .select_related("holding_institution")
            .all()
            .order_by("holding_institution__siglum")
        )

        context["full_text_sources"] = (
            base_source_set.filter(full_text_entered_by=user)
            .select_related("holding_institution")
            .all()
            .order_by("holding_institution__siglum")
        )

        context["melody_sources"] = (
            base_source_set.filter(melodies_entered_by=user)
            .select_related("holding_institution")
            .all()
            .order_by("holding_institution__siglum")
        )

        context["proofread_sources"] = (
            base_source_set.filter(proofreaders=user)
            .select_related("holding_institution")
            .all()
            .order_by("holding_institution__siglum")
        )

        context["description_sources"] = (
            base_source_set.filter(description_entered_by=user)
            .select_related("holding_institution")
            .all()
            .order_by("holding_institution__siglum")
        )

        context["edited_sources"] = (
            base_source_set.filter(other_editors=user)
            .select_related("holding_institution")
            .all()
            .order_by("holding_institution__siglum")
        )

        context["contributed_data_sources"] = (
            base_source_set.filter(source_data_contributed_by=user)
            .select_related("holding_institution")
            .all()
            .order_by("holding_institution__siglum")
        )

        return context


class UserSourceListView(LoginRequiredMixin, ListView):  # type: ignore [type-arg]
    context_object_name = "sources"
    template_name = "user_source_list.html"
    paginate_by = 3

    def get_queryset(self) -> QuerySet[Source]:
        return annotate_proofreading_lock(
            Source.objects.filter(
                Q(current_editors=self.request.user) | Q(created_by=self.request.user)
            )
            .annotate(has_chants=Exists(Chant.objects.filter(source_id=OuterRef("pk"))))
            .order_by("-date_updated")
            .select_related("holding_institution")
            .distinct()
        )

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        user: UserType = self.request.user
        user_created_sources = annotate_proofreading_lock(
            Source.objects.filter(created_by=user)
            .annotate(has_chants=Exists(Chant.objects.filter(source_id=OuterRef("pk"))))
            .order_by("-date_created")
            .select_related("holding_institution")
            .distinct()
        )
        user_created_paginator = Paginator(user_created_sources, 6)
        user_created_page_num = self.request.GET.get("page2")
        user_created_page_obj = user_created_paginator.get_page(user_created_page_num)

        context["user_created_sources_page_obj"] = user_created_page_obj
        # Editors proofread submitted sources, so the lock never hides their
        # links.
        context["user_is_editor"] = user_is_editor(user)
        return context


class CustomLogoutView(LogoutView):
    def get_next_page(self):
        next_page = super().get_next_page()
        messages.success(self.request, "You have successfully logged out!")
        return next_page


class IndexerListView(SearchableListMixin, ListView):  # type: ignore[type-arg,misc]
    """The public list of contributors (#1807)

    Everyone credited in any role on at least one published source, with
    how many published sources they inventoried and how many they're
    credited on in any role, each source counted once (#485). When passed a
    `?q=<query>` argument in the GET request, it filters users on the fields
    in `search_fields` with the `icontains` lookup.

    Accessed by /indexers/
    """

    model = get_user_model()
    ordering = "full_name"
    search_fields = ["full_name", "institution", "city", "country"]
    paginate_by = 100
    template_name = "indexer_list.html"
    context_object_name = "contributors"
    test_req = False

    def get_queryset(self) -> QuerySet[UserType]:
        self.credits = published_source_credits()
        users: QuerySet[UserType] = super().get_queryset()
        return users.filter(id__in=self.credits)

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        context = super().get_context_data(**kwargs)
        for user in context["contributors"]:
            sources_by_role = self.credits[user.id]
            user.inventoried_count = len(sources_by_role.get("inventoried_by", ()))
            user.source_count = len(set().union(*sources_by_role.values()))
        return context


def published_source_credits() -> dict[int, dict[str, set[int]]]:
    """
    For every user credited on a published source, the IDs of those sources
    by credit field: {user_id: {"inventoried_by": {source_id, ...}, ...}}.
    """
    credits: dict[int, dict[str, set[int]]] = defaultdict(lambda: defaultdict(set))
    for field in SOURCE_CREDIT_FIELDS:
        through = getattr(Source, field).through
        for user_id, source_id in through.objects.filter(
            source__published=True
        ).values_list("user_id", "source_id"):
            credits[user_id][field].add(source_id)
    return credits


def is_credited_on_a_published_source(user: UserType) -> bool:
    return any(
        getattr(Source, field)
        .through.objects.filter(user=user, source__published=True)
        .exists()
        for field in SOURCE_CREDIT_FIELDS
    )
