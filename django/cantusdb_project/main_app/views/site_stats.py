"""
A module containing views for pages that provide general site statistics.
"""

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import render
from django.core.exceptions import PermissionDenied

from main_app.models import (
    Chant,
    Sequence,
    Source,
    Feast,
    Service,
    Provenance,
    Genre,
    Notation,
    Century,
)


@login_required
def items_count(request):
    """
    Function-based view for the ``items count`` page, accessed with ``content-statistics``

    Update 2022-01-05:
    This page has been changed on the original Cantus. It is now in the private domain

    Args:
        request (request): The request

    Returns:
        HttpResponse: Render the page
    """
    # in items count, the number on old cantus shows the total count of a type of object (chant, seq)
    # no matter published or not
    # but for the count of sources, it only shows the count of published sources
    chant_count = Chant.objects.count()
    sequence_count = Sequence.objects.count()
    source_count = Source.objects.filter(published=True).count()

    context = {
        "chant_count": chant_count,
        "sequence_count": sequence_count,
        "source_count": source_count,
    }
    return render(request, "items_count.html", context)


@login_required
def content_overview(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    objects = []
    models = [
        Source,
        Chant,
        Feast,
        Sequence,
        Service,
        Provenance,
        Genre,
        Notation,
        Century,
    ]

    model_names = [model._meta.verbose_name_plural for model in models]
    selected_model_name = request.GET.get("model", None)
    selected_model = None
    if selected_model_name in model_names:
        selected_model = models[model_names.index(selected_model_name)]

    objects = []
    if selected_model:
        objects = selected_model.objects.select_related(
            "created_by", "last_updated_by"
        ).order_by("-date_updated")
        if selected_model is Source:
            objects = objects.select_related("holding_institution")

    paginator = Paginator(objects, 100)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    # the first column shows a source's heading, a chant's or sequence's
    # incipit, and the name of everything else (#1686)
    if selected_model is Source:
        first_column = "Source"
    elif selected_model in (Chant, Sequence):
        first_column = "Incipit"
    else:
        first_column = "Name"

    context = {
        "models": model_names,
        "selected_model_name": selected_model_name,
        "page_obj": page_obj,
        "first_column": first_column,
    }

    return render(request, "content_overview.html", context)
