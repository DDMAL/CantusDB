import csv
import re
from typing import Optional, Union, Any, Dict
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.flatpages.models import FlatPage
from django.core.exceptions import PermissionDenied
from django.db.models.query import QuerySet
from django.http.response import JsonResponse
from django.http import HttpResponse, HttpResponseNotFound, Http404, HttpRequest
from django.urls.base import reverse
from django.shortcuts import get_object_or_404
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_GET
from celery.result import AsyncResult
import requests
from requests.exceptions import Timeout, ConnectionError
from articles.models import Article
from main_app.models import (
    Chant,
    Mode,
    Notation,
    Provenance,
    Segment,
    Sequence,
    Source,
)
from main_app.models.mode import mode_ids
from main_app.permissions import get_sources_visible_to_user
from main_app.segments import is_sequence_source
from next_chants import next_chants
from cantusindex import get_json_from_ci_api


def mode_text(record: Union[Chant, Sequence]) -> Optional[str]:
    """A chant's mode as text, or None: what the API gave when mode was text."""
    return record.mode.value if record.mode else None


def with_mode_text(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    `.values()` can't name a lookup "mode" (that's the field), so lists ask for
    "mode__value"; put it back under "mode", in the same place, as before #2023.
    """
    return [
        {("mode" if key == "mode__value" else key): value for key, value in row.items()}
        for row in rows
    ]


# Characters Windows disallows in filenames (`< > : " / \ | ? *`), plus control
# characters, which browsers strip and which Django rejects outright in a header
# value if they include a newline.
UNSAFE_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')

# Cap on the descriptive part of a download filename, in characters: a shelfmark
# can be up to 255 characters, which makes for an unwieldy filename. This keeps
# names to a manageable length; it is not a guarantee about the 255-byte limit
# filesystems impose, which 100 non-ASCII characters could still exceed.
MAX_FILENAME_STEM_LENGTH = 100


def make_csv_download_filename(source_id: int, heading: str) -> str:
    """
    Build the download filename for a source's CSV export.

    Shelfmarks are free text, so a heading like "A-Gu Ms. 12/1" would otherwise
    produce a filename the operating system rejects. Unsafe characters become
    hyphens, runs of hyphens collapse into one, stray hyphens and spaces are
    trimmed from the ends, and the heading is capped at
    ``MAX_FILENAME_STEM_LENGTH`` characters.

    ``django.utils.text.get_valid_filename`` is deliberately not used here: it
    replaces spaces with underscores, which would obscure the heading.

    Args:
        source_id (int): The ID of the source being exported
        heading (str): The source's human-readable identifier, e.g. "A-Gu Ms. 211"

    Returns:
        str: A filename safe to hand to a browser, e.g. "123-A-Gu Ms. 211.csv"
    """
    stem = UNSAFE_FILENAME_CHARS.sub("-", heading)
    stem = re.sub(r"-{2,}", "-", stem)
    stem = stem.strip(" -")[:MAX_FILENAME_STEM_LENGTH].rstrip(" -")
    return f"{source_id}-{stem}.csv"


@get_sources_visible_to_user
def ajax_melody_list(
    request: HttpRequest, cantus_id: str, sources_visible_to_user: QuerySet[Source]
) -> JsonResponse:
    """
    Function-based view responding to the AJAX call for melody list on the chant detail page,
    accessed with ``chants/<int:pk>``, click on "Display melodies connected with this chant"

    Args:
        cantus_id (str): The Cantus ID of the requested concordances group

    Returns:
        JsonResponse: A response to the AJAX call, to be unpacked by the frontend js code
    """
    chants: QuerySet[Chant] = (
        Chant.objects.filter(cantus_id=cantus_id)
        .select_related(
            "source", "source__holding_institution", "feast", "genre", "service", "mode"
        )
        .exclude(volpiano=None)
        .order_by("id")
    )

    chants = chants.filter(source__in=sources_visible_to_user)

    concordances: list[dict[str, str]] = []
    for chant in chants:
        concordance: dict[str, str] = {
            "siglum": chant.source.short_heading,
            "folio": chant.folio or "",
            "service__name": chant.service.name if chant.service else "",
            "genre__name": chant.genre.name if chant.genre else "",
            "position": chant.position or "",
            "feast__name": chant.feast.name if chant.feast else "",
            "cantus_id": chant.cantus_id or "",
            # Query above filters out chants with volpiano=None
            "volpiano": chant.volpiano,  # type: ignore[dict-item]
            "mode": mode_text(chant) or "",
            "manuscript_full_text_std_spelling": chant.manuscript_full_text_std_spelling
            or "",
            "manuscript_syllabized_full_text": chant.manuscript_syllabized_full_text
            or "",
            "ci_link": chant.get_ci_url(),
            "chant_link": chant.get_absolute_url(),
            "source_link": chant.source.get_absolute_url(),
            "db": "CD",
        }
        concordances.append(concordance)

    concordance_count = len(concordances)
    return JsonResponse(
        {"concordances": concordances, "concordance_count": concordance_count},
        safe=True,
    )


@get_sources_visible_to_user
def csv_export(
    request: HttpRequest, source_id: int, sources_visible_to_user: QuerySet[Source]
) -> HttpResponse:
    """
    Function-based view for the CSV export page, accessed with ``csv/<str:source_id>``

    Args:
        source_id (str): The ID of the source to export

    Returns:
        HttpResponse: The CSV response
    """
    # Check if the source exists, then determine if the source is visible to the user
    get_object_or_404(Source, id=source_id)
    try:
        source = sources_visible_to_user.get(id=source_id)
    except Source.DoesNotExist:
        raise PermissionDenied

    # The Bower/sequence DB segment holds sources with sequences instead of chants
    if is_sequence_source(source):
        entries = source.sequence_set.order_by("id").select_related(
            "feast", "service", "genre", "diff_db", "mode"
        )
    else:
        entries = source.chant_set.order_by("id").select_related(
            "feast", "service", "genre", "diff_db", "mode"
        )

    response = HttpResponse(content_type="text/csv")
    filename = make_csv_download_filename(source_id, source.short_heading)
    # `content_disposition_header` is typed as returning `str | None`, but only
    # returns None when the response is neither an attachment nor named, and
    # `make_csv_download_filename` never returns an empty name.
    disposition: str = content_disposition_header(  # type: ignore[assignment]
        as_attachment=True, filename=filename
    )
    response["Content-Disposition"] = disposition

    writer = csv.writer(response)
    writer.writerow(
        [
            "shelfmark",
            "holding_institution",
            "marginalia",
            "folio",
            "sequence",
            "incipit",
            "feast",
            "service",
            "genre",
            "position",
            "cantus_id",
            "mode",
            "finalis",
            "differentia",
            "differentiae_database",
            "fulltext_standardized",
            "fulltext_ms",
            "syllabized_full_text",
            "volpiano",
            "image_link",
            "melody_id",
            "addendum",
            "extra",
            "node_id",
        ]
    )
    shelfmark = source.shelfmark
    holding_institution = source.holding_institution

    for entry in entries:
        feast = entry.feast.name if entry.feast else ""
        service = entry.service.name if entry.service else ""
        genre = entry.genre.name if entry.genre else ""

        writer.writerow(
            [
                shelfmark,
                holding_institution,
                entry.marginalia,
                entry.folio,
                # if entry has a c_sequence, it's a Chant. If it doesn't, it's a Sequence, so write its s_sequence
                entry.c_sequence if entry.c_sequence is not None else entry.s_sequence,
                entry.incipit,
                feast,
                service,
                genre,
                entry.position,
                entry.cantus_id,
                mode_text(entry),
                entry.finalis,
                entry.differentia,
                entry.diff_db,
                entry.manuscript_full_text_std_spelling,
                entry.manuscript_full_text,
                entry.manuscript_syllabized_full_text,
                entry.volpiano,
                entry.image_link,
                entry.melody_id,
                entry.addendum,
                entry.extra,
                entry.id,
            ]
        )

    return response


@get_sources_visible_to_user
def ajax_melody_search(
    request: HttpRequest, sources_visible_to_user: QuerySet[Source]
) -> JsonResponse:
    """
    Function-based view responding to melody search AJAX calls, accessed with ``melody``

    The queryset is filtered according to the ``GET`` parameters

    ``GET`` parameters:
        ``notes``: Note sequence drawn on the canvas by the user
        ``anywhere``: Bool value indicating either "search anywhere" or "search beginning"
        ``transpose``: Bool value indicating either "search exact matches" or "search transpositions"
        ``siglum``: Filters by the siglum
        ``text``: Filters by the chant text
        ``genre_name``: Filters by genre of chant
        ``feast_name``: Filters by feast of chant
        ``mode``: Filters by mode of Chant
        ``source``: Search in a specific source

    Args:
        request (request): The request

    Returns:
        JsonResponse: A response to the AJAX call, to be unpacked by frontend js code
    """
    # all search parameters are passed in as GET params, without using the url conf
    notes = request.GET.get("notes")
    anywhere = request.GET.get("anywhere")
    transpose = request.GET.get("transpose")
    siglum = request.GET.get("siglum")
    text = request.GET.get("text")
    genre_name = request.GET.get("genre")
    feast_name = request.GET.get("feast")
    mode = request.GET.get("mode")
    source = request.GET.get("source")

    chants = Chant.objects.filter(source_id__in=sources_visible_to_user)

    chants = chants.select_related("source__holding_institution")

    # The heading each result displays under, composed from the source's current
    # holding institution and shelfmark. `Chant.siglum` holds a frozen legacy
    # copy of it, so the siglum filter below and the column the results render
    # both read this instead (#2025). The component values stay in the response
    # beside it, so a browser still running the previous `melody_search.js` from
    # its cache keeps rendering a heading.
    chants = chants.annotate(
        computed_siglum=Source.short_heading_expression(
            "source__holding_institution__siglum", "source__shelfmark"
        )
    )

    # if "search exact matches + transpositions"
    if transpose == "true":
        # calculate intervals
        # replace '9' (the note G) with the char corresponding to (ASCII(a) - 1), because 'a' denotes the note A
        notes_copy = list(notes.replace("9", chr(ord("a") - 1)))
        # we model the interval between notes using the difference between the ASCII codes of corresponding letters
        # the letter for the note B is "j" (106), note A is "h" (104), the letter "i" (105) is skipped
        # move all notes above A down by one letter
        for j, note in enumerate(notes_copy):
            if ord(note) >= 106:
                notes_copy[j] = chr(ord(note) - 1)
        # `intervals` records the difference between two adjacent notes
        intervals = "".join(
            [
                str(ord(notes_copy[j]) - ord(notes_copy[j - 1]))
                for j in range(1, len(notes_copy))
            ]
        )
        # if "search anywhere in the melody"
        if anywhere == "true":
            chants = chants.filter(volpiano_intervals__contains=intervals)
        # if "search the beginning of melody"
        else:
            chants = chants.filter(volpiano_intervals__startswith=intervals)
    # if "search exact matches"
    else:
        # if "search anywhere in the melody"
        if anywhere == "true":
            chants = chants.filter(volpiano_notes__contains=notes)
        # if "search the beginning of melody"
        else:
            chants = chants.filter(volpiano_notes__startswith=notes)

    # filter the queryset with search params

    # source id and siglum are duplicate information, they both uniquely identify a source
    # if searching in a specific source, use `source`
    # if searching across all sources, use `siglum`
    if source:
        chants = chants.filter(source__id=source)
    elif siglum:
        chants = chants.filter(computed_siglum__icontains=siglum)

    if text:
        chants = chants.filter(manuscript_full_text_std_spelling__icontains=text)
    if genre_name:
        chants = chants.filter(genre__name__icontains=genre_name)
    if feast_name:
        chants = chants.filter(feast__name__icontains=feast_name)
    if mode:
        chants = chants.filter(mode_id__in=mode_ids(value__icontains=mode))
    # Source 680970 (MS 73) was excluded from melody search in #1635; re-enabled in #1893.
    result_values = chants.order_by("id").values(
        "id",
        "computed_siglum",
        "source__holding_institution__siglum",
        "source__shelfmark",
        "folio",
        "incipit",
        "genre__name",
        "feast__name",
        "mode__value",
        "volpiano",
    )
    # convert queryset to a list of dicts because QuerySet is not JSON serializable
    # the above constructed queryset will be evaluated here
    results = with_mode_text(list(result_values))
    for result in results:
        # construct the url for chant detail page and add it to the result
        result["chant_link"] = reverse("chant-detail", args=[result["id"]])

    result_count = result_values.count()
    return JsonResponse({"results": results, "result_count": result_count}, safe=True)


@get_sources_visible_to_user
def ajax_search_bar(
    request: HttpRequest, search_term: str, sources_visible_to_user: QuerySet[Source]
) -> JsonResponse:
    """
    Function-based view responding to global search bar AJAX calls,
    accessed with the search bar on the top-right corner of almost every page.

    Args:
        search_term (str): The search term input

    Returns:
        JsonResponse: A response to the AJAX call, to be unpacked by frontend js code
    """
    # load only the first seven chants
    CHANT_CNT: int = 7

    chants: QuerySet[Chant]
    if any(map(str.isdigit, search_term)):
        # if the search term contains at least one digit, assume user is searching by Cantus ID
        chants = Chant.objects.filter(cantus_id__istartswith=search_term).order_by("id")
    else:
        # if the search term does not contain any digits, assume user is searching by incipit
        chants = Chant.objects.filter(incipit__istartswith=search_term).order_by("id")

    chants = chants.select_related(
        "source__holding_institution", "genre", "feast", "service"
    )

    chants = chants.filter(source__in=sources_visible_to_user)

    chants = chants[:CHANT_CNT]

    returned_values = with_mode_text(
        chants.values(
            "id",  # not used in the js, but used to calculate chant_link below
            "incipit",
            "genre__name",
            "feast__name",
            "cantus_id",
            "mode__value",
            "source__holding_institution__siglum",
            "source__shelfmark",
            "service__name",
            "folio",
            "c_sequence",
        )
    )
    for values_for_chant in returned_values:
        chant_link = reverse("chant-detail", args=[values_for_chant["id"]])
        values_for_chant["chant_link"] = chant_link
    return JsonResponse({"chants": returned_values}, safe=True)


def json_melody_export(request: HttpRequest, cantus_id: str) -> JsonResponse:
    """
    Similar to the ajax_melody_list view, but designed for external use (for instance,
    it returns absolute URLs for the chant and source detail pages), only returns
    chants in published sources, and contains slightly different chant text fields.
    """
    chants: QuerySet[Chant] = Chant.objects.filter(
        cantus_id=cantus_id, volpiano__isnull=False, source__published=True
    ).select_related("source__holding_institution", "mode")

    chants_export: list[dict[str, Optional[Union[str, int]]]] = []
    for chant in chants:
        chant_values = {
            "mid": chant.melody_id,
            "nid": chant.id,
            "cid": chant.cantus_id,
            "siglum": chant.source.short_heading,
            "srcnid": chant.source.id,
            "folio": chant.folio,
            "incipit": chant.incipit,
            "fulltext": chant.manuscript_full_text_std_spelling,
            "syllabized_full_text": chant.manuscript_syllabized_full_text,
            "volpiano": chant.volpiano,
            "mode": mode_text(chant),
            "feast": chant.feast_id,
            "office": chant.service_id,  # We keep the office key for backwards compatibility
            # with external applications
            "genre": chant.genre_id,
            "position": chant.position,
        }
        chant_uri = request.build_absolute_uri(
            reverse("chant-detail", args=[chant_values["nid"]])
        )
        chant_values["chantlink"] = chant_uri
        src_uri = request.build_absolute_uri(
            reverse("source-detail", args=[chant_values["srcnid"]])
        )
        chant_values["srclink"] = src_uri

        chants_export.append(chant_values)

    return JsonResponse(chants_export, safe=False)


def json_sources_export(request) -> JsonResponse:
    """
    Generate a json object of published sources with their IDs and CSV links
    """
    cantus_segment = Segment.objects.get(id=settings.CANTUS_SEGMENT_ID)
    sources = cantus_segment.sources.filter(published=True)
    ids = [source.id for source in sources]

    csv_links = {id: build_json_sources_export_dictionary(id, request) for id in ids}

    return JsonResponse(csv_links)


def build_json_sources_export_dictionary(
    id: int, request: HttpRequest
) -> Dict[str, str]:
    """Return a dictionary containing a link to the csv-export page for a source

    Args:
        id (int): the pk of the source
        request: passed when this is called in json_sources_export. Used to get the domain
            while building the CSV link

    Returns:
        dict: a dictionary with a single key, "csv", and a link to the source's csv-export
            page
    """
    return {"csv": request.build_absolute_uri(reverse("csv-export", args=[id]))}


def json_nextchants(request: HttpRequest, cantus_id: str) -> JsonResponse:
    ids_and_counts = next_chants(cantus_id, display_unpublished=False)
    suggested_chants_dict = {id: count for (id, count) in ids_and_counts}
    return JsonResponse(suggested_chants_dict)


def json_cid_export(request: HttpRequest, cantus_id: str) -> JsonResponse:
    """Return a JsonResponse containing information on all chants with a given
    Cantus ID, in the following format:
    {
        "chants": [
            {
                "chant": {
                    a bunch of keys and values, created in build_json_cid_dictionary
                },
            },
            {
                "chant": {
                    etc.
                },
            },
        ]
    }
    We believe Cantus Index uses this API in building its list of concordances
    for a given Cantus ID across the databases in the Cantus Network

    Args:
        request: the incoming request
        cantus_id (string): A Cantus ID
    """

    # the API in OldCantus appears to only return chants, and no sequences.
    chants = (
        Chant.objects.select_related(
            "source", "source__holding_institution", "feast", "genre", "service", "mode"
        )
        .filter(cantus_id=cantus_id)
        .filter(source__published=True)
    )
    chant_dicts = [{"chant": build_json_cid_dictionary(c, request)} for c in chants]
    response = {"chants": chant_dicts}
    return JsonResponse(response)


def build_json_cid_dictionary(chant: Chant, request: HttpRequest) -> Dict[str, Any]:
    """Return a dictionary with information on a given chant in the database

    Args:
        chant: a Chant
        request: passed when this is called in json_cid_export. Used to get the domain
            while building the chant link

    Returns:
        dict: a dictionary with information about the chant and its source, including
            absolute URLs for the chant and source detail pages
    """
    source_relative_url = reverse("source-detail", args=[chant.source.id])
    source_absolute_url = request.build_absolute_uri(source_relative_url)
    chant_relative_url = reverse("chant-detail", args=[chant.id])
    chant_absolute_url = request.build_absolute_uri(chant_relative_url)
    dictionary = {
        "siglum": chant.source.short_heading,
        "srclink": source_absolute_url,
        "chantlink": chant_absolute_url,
        "folio": chant.folio if chant.folio else "",
        "sequence": chant.c_sequence if chant.c_sequence else 0,
        "incipit": chant.incipit if chant.incipit else "",
        "feast": chant.feast.name if chant.feast else "",
        "genre": chant.genre.name if chant.genre else "",
        "office": (
            chant.service.name if chant.service else ""
        ),  # We keep the office key for backwards compatibility with external applications
        "position": chant.position if chant.position else "",
        "cantus_id": chant.cantus_id if chant.cantus_id else "",
        "image": chant.image_link if chant.image_link else "",
        "mode": mode_text(chant) or "",
        "full_text": (
            chant.manuscript_full_text_std_spelling
            if chant.manuscript_full_text_std_spelling
            else ""
        ),
        "melody": chant.volpiano if chant.volpiano else "",
        "db": "CD",
    }
    return dictionary


def record_exists(rec_type: Union[Chant, Source, Sequence, Article], pk: int) -> bool:
    """Determines whether record of specific type (chant, source, sequence, article) exists for a given pk

    Args:
        rec_type (BaseModel): Which model to check to see if an object of that type exists
        pk (int): The ID of the object being checked for.

    Returns:
        bool: True if an object of the specified model with the specified ID exists, False otherwise.
    """
    try:
        rec_type.objects.get(id=pk)
        return True
    except rec_type.DoesNotExist:
        return False


def get_user_id_from_old_indexer_id(pk: int) -> Optional[int]:
    """
    Finds the matching User ID in NewCantus for an Indexer ID in OldCantus.
    This is stored in the User table's old_indexer_id column.
    This is necessary because indexers were originally stored in the general Node
    table in OldCantus, but are now represented as users in NewCantus.

    Args:
        pk (int): the ID of an indexer in OldCantus

    Returns:
        Optional int: the ID of the corresponding User in NewCantus
    """
    User = get_user_model()
    try:
        result = User.objects.get(old_indexer_id=pk)
        return result.id
    except User.DoesNotExist:
        return None


NODE_TYPES_AND_VIEWS: list[
    tuple[Union[type[Chant], type[Source], type[Sequence], type[Article]], str]
] = [
    (Chant, "chant-detail"),
    (Source, "source-detail"),
    (Sequence, "sequence-detail"),
    (Article, "article-detail"),
]


# all IDs above this value are created in NewCantus and thus could have conflicts between types.
# when data is migrated from OldCantus to NewCantus, (unpublished) dummy objects are created
# in the database to ensure that all newly created objects have IDs above this number.
NODE_ID_CUTOFF = 1_000_000


def json_node_export(request: HttpRequest, id: int) -> HttpResponse:
    """
    Return public node data for the specified OldCantus ID.
    """

    # all IDs above this value are created in NewCantus and thus could have conflicts between types.
    # when data is migrated from OldCantus to NewCantus, (unpublished) dummy objects are created
    # in the database to ensure that all newly created objects have IDs above this number.
    if id >= NODE_ID_CUTOFF:
        raise Http404()

    user_id = get_user_id_from_old_indexer_id(id)
    if user_id is not None:
        User = get_user_model()
        user = User.objects.filter(id=user_id)
        # in order to easily unpack the object's properties in `vals` below, `user` needs to be
        # a queryset rather than an individual object.
        vals: dict[str, Any] = dict(*user.values())
        return JsonResponse(vals)

    # This seems to return the first object for which the node id matches.
    for rec_type, _ in NODE_TYPES_AND_VIEWS:
        this_rec_qs = rec_type.objects.filter(id=id)

        if rec_type == Source:
            this_rec_qs = this_rec_qs.filter(published=True)
        elif rec_type in (Chant, Sequence):
            this_rec_qs = this_rec_qs.filter(source__published=True)

        # GABC transcriptions are for segment-specific data entry only (#1734).
        fields = [
            field.attname
            for field in rec_type._meta.concrete_fields
            if field.name != "gabc"
        ]
        if node := this_rec_qs.values(*fields).first():
            if "mode_id" in node:
                # Mode is a link since #2023; the export keeps giving its text
                # under "mode", in the same place.
                mode = Mode.objects.filter(id=node["mode_id"]).first()
                node = {
                    ("mode" if key == "mode_id" else key): (
                        (mode.value if mode else None) if key == "mode_id" else value
                    )
                    for key, value in node.items()
                }
            return JsonResponse(node)

    return HttpResponseNotFound()


def notation_json_export(request: HttpRequest, id: int) -> JsonResponse:
    """
    Return JsonResponse containing several key:value pairs
    for the notation with the specified ID
    """

    notation: Notation = get_object_or_404(Notation, id=id)

    data = {
        "id": notation.id,
        "name": notation.name,
        "date_created": notation.date_created,
        "date_updated": notation.date_updated,
        "created_by": notation.created_by_id,
        "last_updated_by": notation.last_updated_by_id,
    }

    return JsonResponse(data)


def provenance_json_export(request: HttpRequest, id: int) -> JsonResponse:
    """
    Return JsonResponse containing several key:value pairs
    for the provenance with the specified ID
    """

    provenance: Provenance = get_object_or_404(Provenance, id=id)

    data = {
        "id": provenance.id,
        "name": provenance.name,
        "date_created": provenance.date_created,
        "date_updated": provenance.date_updated,
        "created_by": provenance.created_by_id,
        "last_updated_by": provenance.last_updated_by_id,
    }

    return JsonResponse(data)


def articles_list_export(request: HttpRequest) -> HttpResponse:
    """Returns a list of URLs of all articles on the site

    Args:
        request: the incoming request

    Returns:
        HttpResponse: A list of URLs, separated by newline characters
    """
    articles = Article.objects.all()
    article_urls = [
        request.build_absolute_uri(reverse("article-detail", args=[article.id]))
        for article in articles
    ]
    return HttpResponse(" ".join(article_urls), content_type="text/plain")


def flatpages_list_export(request: HttpRequest) -> HttpResponse:
    """Returns a list of URLs of all the flat pages on the site

    Args:
        request: the incoming request

    Returns:
        HttpResponse: A list of URLs, separated by newline characters
    """

    flatpages = FlatPage.objects.all()
    flatpage_urls = [
        request.build_absolute_uri(flatpage.get_absolute_url())
        for flatpage in flatpages
    ]
    return HttpResponse(" ".join(flatpage_urls), content_type="text/plain")


@require_GET
def cid_concordances(request: HttpRequest) -> JsonResponse:
    """
    View that proxies a request initiated from the Chant Detail page
    to Cantus Index and Gregorien.info for the chant concordances for
    a given Cantus ID. A proxy is required due to the CORS setup on Cantus
    Index and because Gregorien.info does not have an API (we just check
    whether there are concordances and then display a link to the chant).

    Returns:
        The JSON response to the json-cid endpoint on Cantus Index.
        The resulting object should have three keys:
            - info: an object with common information on the Cantus ID.
            - databases: an object with summary information on concordances
                in each database.
            - chants: an object with the actual concordances.
    """
    cantus_id = request.GET.get("cantus_id")
    if not cantus_id:
        return JsonResponse({"error": "No Cantus ID provided."}, status=400)
    concordances_dict = get_json_from_ci_api(f"/json-cid/{cantus_id}")
    if concordances_dict is None:
        # Cantus Index didn't answer (e.g. busy or rate-limiting); report it so
        # the page can say so instead of showing no concordances (#2366).
        return JsonResponse(
            {"error": "Could not load concordances from Cantus Index."}, status=502
        )
    # If no concordances are found, the API returns an empty list.
    if concordances_dict == []:
        concordances_dict = {"databases": {}, "chants": {}}
    try:
        gregorien_response = requests.get(
            f"https://gregorien.info/chant/cid/{cantus_id}/en",
            timeout=5,
        )
    except (ConnectionError, Timeout):
        gregorien_response = None
    if gregorien_response and gregorien_response.status_code == 200:
        gregorien_database_dict = {
            "name": "Gregorien.info",
            "url": "https://gregorien.info/",
            "url_cid": f"https://gregorien.info/chant/cid/{cantus_id}/en",
            "count": None,
        }
        concordances_dict["databases"]["GRG"] = gregorien_database_dict
    return JsonResponse(concordances_dict)


@require_GET
def get_task_status(request: HttpRequest) -> JsonResponse:
    if task_id := request.GET.get("taskID"):
        result = AsyncResult(id=task_id)
        if result.successful():
            task_result = result.result
            result.forget()
            return JsonResponse({"status": "SUCCESS", "result": task_result})
        else:
            result_status = result.status
            if result.failed():
                result.forget()
            return JsonResponse({"status": result_status})
    else:
        return JsonResponse({"error": "Must provide taskID parameter"})
