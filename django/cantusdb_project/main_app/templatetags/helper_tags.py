import calendar
import re
from typing import Union, Optional, Any

from django.conf import settings
from django import template
from django.core.paginator import Paginator, Page
from django.db.models import Exists, OuterRef, Q
from django.template.defaultfilters import stringfilter
from django.utils.safestring import mark_safe, SafeString
from django.http import HttpRequest, QueryDict
from django.utils.html import format_html_join

from articles.models import Article
from main_app.models import Chant, Source, BaseModel
from main_app.permissions import (
    annotate_proofreading_lock,
    user_is_editor as user_has_editor_privileges,
)
from main_app.credits import credited_in_order
from main_app.markdown import render_markdown, sanitize_html
from users.models import User

register = template.Library()


@register.filter
def credited(source: Source, field_name: str) -> list[User]:
    """The users in one of a source's people fields, in the order they were added.

    Usage: {% for editor in source|credited:"proofreaders" %}
    """
    return credited_in_order(source, field_name)


@register.filter
def split_missing_music(
    alignment: Optional[list[tuple[str, str]]],
) -> list[tuple[str, str]]:
    """Allow unnotated text to wrap between words without changing its staff.

    The alignment library returns a missing-music passage as one text/staff
    pair. Split only its empty staff (bounded by Volpiano's ``6`` markers),
    leaving notes and other aligned sections intact.
    """
    pieces = []
    for text, melody in alignment or []:
        missing_music = re.fullmatch(r"6(-+)6([-7]*)", melody)
        # The library gives passages of up to ten characters a fixed six-dash
        # staff. Dividing that short staff can leave gaps between the words.
        if not missing_music or len(text) <= 10:
            pieces.append((text, melody))
            continue

        staff, ending = missing_music.groups()
        staff_start = 0
        for word in re.finditer(r"\S+\s*|\s+", text):
            # Preserve every staff character and distribute the existing
            # spacing in proportion to each word's share of the text.
            staff_end = len(staff) * word.end() // len(text)
            word_melody = staff[staff_start:staff_end]
            if word.start() == 0:
                word_melody = "6" + word_melody
            if word.end() == len(text):
                word_melody += "6" + ending
            pieces.append((word.group(), word_melody))
            staff_start = staff_end
    return pieces


@register.simple_tag(takes_context=False)
def recent_articles() -> SafeString:
    """
    Generates a html unordered list of recent articles for display on the homepage

    Used in:
        templates/flatpages/default.html
    """
    articles = Article.objects.order_by("-date_created")[:5]
    list_item_template = (
        '<li style="padding-bottom: 0.5em;">'
        '<a href="{}">{}</a><br><small>{}</small></li>'
    )
    list_items_string = format_html_join(
        sep="",
        format_string=list_item_template,
        args_generator=(
            (a.get_absolute_url(), a.title, a.date_created.strftime("%A %B %-d, %Y"))
            for a in articles
        ),
    )
    recent_articles_string = f"<ul>{list_items_string}</ul>"
    return mark_safe(recent_articles_string)


@register.filter(name="month_to_string")
def month_to_string(value: Optional[Union[str, int]]) -> Optional[Union[str, int]]:
    """
    Converts month number to textual representation, 3 letters (Jan, Mar, etc)

    used in:
        main_app/templates/feast_detail.html
        main_app/templates/feast_list.html
    """
    if isinstance(value, int) and value in range(1, 13):
        return calendar.month_abbr[value]
    return value


@register.simple_tag(takes_context=True)
def url_add_get_params(context: dict[str, Any], **kwargs: str) -> str:
    """
    accounts for the situations where there may be two paginations in one page

    Used in:
        main_app/templates/pagination.html
        main_app/templates/user_source_list.html
    """
    query: QueryDict = context["request"].GET.copy()
    if "page" in kwargs:
        query.pop("page", None)
    if "page2" in kwargs:
        query.pop("page2", None)
    query.update(kwargs)
    return query.urlencode()


@register.simple_tag(takes_context=False)
def source_links() -> SafeString:
    """
    Generates a series of html option tags linking to sources in
    Cantus Database, for display on the homepage

    Used in:
        templates/flatpages/default.html
    """
    sources = (
        Source.objects.filter(
            published=True, segment_m2m__id=settings.CANTUS_SEGMENT_ID
        )
        .select_related("holding_institution")
        .order_by("holding_institution__siglum", "shelfmark", "id")
        .iterator()
    )
    options = format_html_join(
        sep="\n",
        format_string="<option value=source/{0}>{1}</option>",
        args_generator=((source.id, source.short_heading) for source in sources),
    )

    return options


# Short keys mapped to the segment-ID constants in settings.py. Lets
# templates reference segment IDs by name instead of hardcoding the
# numbers (templates can't import settings directly). Scoped on purpose:
# only these constants are exposed, never arbitrary settings.
_SEGMENT_ID_SETTINGS = {
    "cantus": "CANTUS_SEGMENT_ID",
    "bower": "BOWER_SEGMENT_ID",
    "ccdb": "CCDB_SEGMENT_ID",
    "cantorales": "CANTORALES_SEGMENT_ID",
}


@register.simple_tag(takes_context=False)
def segment_id(key: str) -> int:
    """
    Returns a chant segment's numeric ID from settings, so templates can
    reference segment IDs without hardcoding them. `key` is one of
    "cantus", "bower", "ccdb", or "cantorales" (case-insensitive).

    Used in:
        main_app/templates/source_lists/source_list.html
        main_app/templates/source_lists/canadian_chant_db.html
        templates/header/navbar_links.html
    """
    try:
        setting_name = _SEGMENT_ID_SETTINGS[key.lower()]
    except KeyError:
        raise template.TemplateSyntaxError(
            f"segment_id: unknown segment key {key!r}; expected one of "
            f"{', '.join(sorted(_SEGMENT_ID_SETTINGS))}"
        )
    return getattr(settings, setting_name)


@register.filter(is_safe=True)
def classname(obj: BaseModel) -> str:
    """
    Returns the name of the object's class
    A use-case is: {% if object|classname == "Notation" %}

    Used in:
        main_app/templates/content_overview.html
    """
    return obj.__class__.__name__


@register.filter
def admin_url_name(class_name: str, action: str) -> str:
    """
    Accepts the name of a class in "main_app",
    and an action (either "change" or "delete") as arguments.
    Returns the name of the URL for changing/deleting an
    object in the admin interface.

    Used in:
        main_app/templates/content_overview.html
    """
    class_name = class_name.lower()
    action = action.lower()

    return f"admin:main_app_{class_name}_{action}"


@register.filter(name="has_group")
def has_group(user: User, group_name: str) -> bool:
    """
    Used in:
        templates/base.html
    """
    return user.groups_new.filter(name=group_name).exists()


@register.filter(name="in_groups")
def in_groups(user: User, groups: str) -> bool:
    """
    Takes a comma-separated string of group names and
    returns True if the user is in those groups.
    """
    grouplist = groups.split(",")
    return user.groups_new.filter(name__in=grouplist).exists()


@register.filter(name="split")
@stringfilter
def split(value: str, key: str) -> list[str]:
    """
    Returns the value turned into a list.
    """
    return value.split(key)


@register.simple_tag(takes_context=True)
def user_is_editor(context: dict[str, Any]) -> bool:
    """
    Whether the current user has editor privileges. Source lists use it to
    keep chant-editing links for editors on sources submitted for
    proofreading, which are locked to everyone else (issue #1962).
    """
    return user_has_editor_privileges(context["user"])


@register.simple_tag(takes_context=True)
def get_user_source_pagination(context: dict[str, Any]) -> Page[Source]:
    """
    Gets the appropriate `Page` object for the user's sources,
    based on the current page number in the request's GET parameters.
    """
    user_created_sources = annotate_proofreading_lock(
        Source.objects.filter(
            Q(current_editors=context["user"]) | Q(created_by=context["user"])
        )
        .select_related("holding_institution")
        .annotate(has_chants=Exists(Chant.objects.filter(source_id=OuterRef("pk"))))
        .order_by("-date_updated")
        .distinct()
        .only(
            "id",
            "holding_institution__id",
            "holding_institution__city",
            "holding_institution__siglum",
            "holding_institution__name",
            "holding_institution__is_private_collector",
            "shelfmark",
            "name",
        )
    )
    paginator = Paginator(user_created_sources, 6)
    page_number = context["request"].GET.get("page")
    user_sources_page_obj = paginator.get_page(page_number)
    return user_sources_page_obj


@register.simple_tag(takes_context=True)
def get_user_created_source_pagination(context: dict[str, Any]) -> Page[Source]:
    """
    Gets the appropriate `Page` object for the user's created sources,
    based on the current page number in the request's GET parameters.
    """
    user_created_sources = annotate_proofreading_lock(
        Source.objects.filter(created_by=context["user"])
        .select_related("holding_institution")
        .annotate(has_chants=Exists(Chant.objects.filter(source_id=OuterRef("pk"))))
        .order_by("-date_created", "-id")
        .distinct()
        .only(
            "id",
            "holding_institution__id",
            "holding_institution__city",
            "holding_institution__siglum",
            "holding_institution__name",
            "holding_institution__is_private_collector",
            "shelfmark",
            "name",
        )
    )
    paginator = Paginator(user_created_sources, 6)
    page_number = context["request"].GET.get("page2")
    user_created_sources_page_obj = paginator.get_page(page_number)
    return user_created_sources_page_obj


@register.inclusion_tag("tag_templates/sortable_header.html")
def sortable_header(
    request: HttpRequest,
    order_attribute: str,
    column_name: Optional[str] = None,
) -> dict[str, Union[str, bool, Optional[str]]]:
    """
    A template tag for use in `ListView` templates or other templates that display
    a table of model instances. This tag generates a table header (<th>) element
    that, when clicked, sorts the table by the specified attribute.

    params:
        context: the current template-rendering context (passed by Django)
        order_attribute: the attribute of the model that clicking the table header
            should sort by
        column_name: the user-facing name of the column (e.g. the text
            of the <th> element). If None, use the camel-case version of
            `sort_attribute`.

    returns:
        a dictionary containing the following
            - order_attribute: the unchanged `order_attribute` parameter
            - column_name: the user-facing name of the column (e.g. the value of `column_name`
                or the camel-case version of `order_attribute`)
            - attr_is_currently_ordering: a boolean indicating whether the table is currently
                ordered by `order_attribute`
            - current_sort_param: the current sort order (either "asc" or "desc")
            - url_wo_sort_params: the current URL without sorting and pagination parameters
    """
    current_order_param = request.GET.get("order")
    current_sort_param = request.GET.get("sort")
    # Remove order, sort, and page parameters from the query string
    query_dict = request.GET.copy()
    for param in ["order", "sort", "page"]:
        if param in query_dict:
            query_dict.pop(param)
    # Create the current URL without sorting and pagination parameters
    url_wo_sort_params = f"{request.path}?{query_dict.urlencode()}"
    if column_name is None:
        column_name = order_attribute.replace("_", " ").title()
    return {
        "order_attribute": order_attribute,
        "column_name": column_name,
        "attr_is_currently_ordering": order_attribute == current_order_param,
        "current_sort_param": current_sort_param,
        "url_wo_sort_params": url_wo_sort_params,
    }


@register.simple_tag(takes_context=False)
def join_absolute_url_links(
    objects: list[BaseModel], display_attr: str, sep: str, newtab: bool = False
) -> SafeString:
    """
    Takes a series of objects and returns an html string of
    links to their absolute urls (i.e. their detail page).

    Additional parameters:
        display_attr: the attribute of the object to display in the link
        sep: the separator between links
    """
    return format_html_join(
        sep,
        '<b><a href="{0}"{2}>{1}</a></b>',
        (
            (
                obj.get_absolute_url(),
                getattr(obj, display_attr),
                ' target="_blank"' if newtab else "",
            )
            # in id order, so a source's centuries always read the same way
            for obj in sorted(objects, key=lambda obj: obj.pk)
        ),
    )


register.filter("render_markdown", render_markdown)
register.filter("sanitize_html", sanitize_html)


# Used by the audit and conversion commands to distinguish HTML from Markdown
# autolinks such as <https://example.com> and <user@example.com>. Keep namespaced
# tags such as Word's <o:p> detectable for manual review.
HTML_TAG_RE = re.compile(r"<\s*/?\s*[A-Za-z][A-Za-z0-9:-]*(?:\s+[^<>]*)?/?\s*>")


@register.filter
def contains_html_tags(value: str) -> bool:
    """Detect raw HTML for the legacy-content audit and conversion commands."""
    return bool(value) and bool(HTML_TAG_RE.search(value))
