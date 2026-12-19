import html
import json
import re
from typing import Optional, Any, Dict, Iterable

from django import forms
from django.conf import settings
from django.contrib.auth.forms import ReadOnlyPasswordHashField
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q, Model, QuerySet
from django.contrib.admin.widgets import (
    FilteredSelectMultiple,
)
from django.core.exceptions import ValidationError
from django.forms.models import model_to_dict
from django.forms.utils import pretty_name
from django.forms.widgets import CheckboxSelectMultiple, HiddenInput
from django.utils.functional import cached_property
from dal import autocomplete  # type: ignore[import-untyped]
from volpiano_display_utilities.cantus_text_syllabification import (
    syllabify_text,
    INVALID_CHAR_REGEX,
)
from volpiano_display_utilities.latin_word_syllabification import LatinError
from .models import (
    Chant,
    Service,
    Genre,
    Institution,
    Notation,
    Feast,
    Source,
    Segment,
    Project,
    Provenance,
    Century,
    Sequence,
    Differentia,
)
from .models.url_field import NormalizedURLFormField
from .chant_places import lock_sources
from .widgets import (
    TextInputWidget,
    VolpianoInputWidget,
    TextAreaWidget,
    VolpianoAreaWidget,
    SelectWidget,
    CheckboxWidget,
    MarkdownWidget,
)

# ModelForm allows to build a form directly from a model
# see https://docs.djangoproject.com/en/3.0/topics/forms/modelforms/

# Define choices for the Source model's
# complete_inventory BooleanField
COMPLETE_INVENTORY_FORM_CHOICES = (
    (True, "Full inventory"),
    (False, "Partial inventory"),
)

# Define choices for Chant model's
# various proofreading fields: manuscript_full_text_std_proofread,
# manuscript_full_text_proofread, volpiano_proofread, other_fields_proofread
PROOFREAD_CHOICES = [
    (None, "Any"),
    (True, "Yes"),
    (False, "No"),
]


class NameModelChoiceField(forms.ModelChoiceField):
    """Display an object's name instead of its internal string representation."""

    def label_from_instance(self, obj):
        return obj.name


class GenreServiceChoiceField(forms.ModelChoiceField):
    """Use the same Genre/Service label for selected values and autocomplete."""

    def label_from_instance(self, obj: Genre | Service) -> str:
        return obj.dropdown_label


class SelectWidgetNameModelChoiceField(NameModelChoiceField):
    """
    This class inherits from NameModelChoiceField, but uses the
    the custom SelectWidget defined in widgets.py as its widget
    (for styling).
    """

    widget = SelectWidget()


class CheckboxNameModelMultipleChoiceField(forms.ModelMultipleChoiceField):
    """
    A custom ModelMultipleChoiceField that overrides the label_from_instance method
    to display the object's name attribute instead of str(object) and uses
    the CheckboxMulitpleSelect widget.
    """

    def label_from_instance(self, obj):
        return obj.name

    widget = CheckboxSelectMultiple()


# Characters that ``INVALID_CHAR_REGEX`` flags but that CantusDB's text entry
# protocols do allow. The asterisk marks the end of an incipit; it governs
# neither syllabification nor alignment (the aligner just strips it, via
# ``clean_text=True``), so warning about it would be noise on a large share of
# existing chants. See DDMAL/volpiano-display-utilities#17 and #1674.
TOLERATED_CHARS: frozenset[str] = frozenset("*")

# Cap the length of text we attempt to syllabify, to bound the work done per
# check. Real chant texts are far shorter than this. The cap applies to the save
# path and to the ``validate-chant-text`` endpoint alike, so the two always
# agree on what they report.
MAX_CHECKED_TEXT_LENGTH: int = 10000

# Characters with no visible glyph, mapped to (name for the warning message,
# stand-in markup for the marked echo) so that the user can tell what was
# actually found -- a marked line break or tab would otherwise highlight
# nothing and list nothing.
_INVISIBLE_CHARS: dict[str, tuple[str, str]] = {
    "\n": ("line break", "<mark>&#9166;</mark>\n"),
    "\r": ("line break", "<mark>&#9166;</mark>"),
    "\t": ("tab", "<mark>&#8677;</mark>"),
    "\xa0": ("non-breaking space", "<mark>&#9251;</mark>"),
}


def _describe_char(char: str) -> str:
    """
    Name ``char`` for a warning message: quoted if it has a visible glyph,
    named or given as a code point if it doesn't.
    """
    if char in _INVISIBLE_CHARS:
        return _INVISIBLE_CHARS[char][0]
    if not char.isprintable():
        return f"U+{ord(char):04X}"
    return f'"{char}"'


def _mark_char(char: str) -> str:
    """Wrap ``char`` in a ``<mark>``, standing in a glyph if it has none."""
    if char in _INVISIBLE_CHARS:
        return _INVISIBLE_CHARS[char][1]
    return f"<mark>{html.escape(char)}</mark>"


def _find_invalid_characters(
    value: str,
    disallowed_chars: frozenset[str],
    tolerated_chars: frozenset[str],
) -> tuple[list[str], str]:
    """
    Locate every character in ``value`` that isn't allowed in a chant text
    (per the syllabifier and the field's spelling rules). Return a tuple of
    ``(invalid_chars, marked)`` where ``invalid_chars`` is the list of offending
    characters (in order of appearance, with duplicates) and ``marked`` is an
    HTML-escaped copy of ``value`` with each offending character wrapped in a
    ``<mark>`` element so the user can see exactly where the problems are.
    """
    invalid_chars: list[str] = []
    parts: list[str] = []
    for char in value:
        if char in disallowed_chars or (
            char not in tolerated_chars and INVALID_CHAR_REGEX.fullmatch(char)
        ):
            invalid_chars.append(char)
            parts.append(_mark_char(char))
        else:
            parts.append(html.escape(char))
    return invalid_chars, "".join(parts)


def find_chant_text_problems(
    value: Optional[str],
    text_presyllabified: bool = False,
    *,
    disallowed_chars: frozenset[str] = frozenset(),
    tolerated_chars: frozenset[str] = TOLERATED_CHARS,
) -> list[dict[str, str]]:
    """
    Check ``value`` against the field's spelling rules and check whether it can
    be syllabified. Each problem is a dict::

        {"kind": ..., "message": ..., "marked_html": ...}

    ``marked_html`` is an HTML-escaped rendering of the text with the offending
    *characters* wrapped in ``<mark>``. A structural problem (an unmatched
    bracket, say) has no single character to point at, so its ``marked_html``
    is the escaped text with nothing marked. An empty or unproblematic value
    yields an empty list.

    A text can have more than one problem, so both checks always run. The
    syllabifier removes characters it cannot handle before checking structure.
    Brackets remain available to that check even when the spelling rules flag
    them, so character warnings do not hide structural problems.

    This backs a *non-blocking* warning: texts that don't conform to the entry
    protocols can still be saved (see #1681). Previously (see #1653) these
    problems raised ``ValidationError`` and prevented saving, which turned out
    to block editing of already-existing chants (see #1674).
    """
    if not value:
        return []
    # Multipart form submissions encode a textarea newline as CRLF. Report
    # that as one line break, just as for the validation endpoint's LF input.
    value = value[:MAX_CHECKED_TEXT_LENGTH].replace("\r\n", "\n")
    problems: list[dict[str, str]] = []
    invalid_chars, marked_html = _find_invalid_characters(
        value, disallowed_chars, tolerated_chars
    )
    if invalid_chars:
        # Preserve order but drop duplicates for a readable message.
        shown = ", ".join(_describe_char(char) for char in dict.fromkeys(invalid_chars))
        problems.append(
            {
                "kind": "invalid_characters",
                "message": f"contains character(s) that aren't allowed: {shown}.",
                "marked_html": marked_html,
            }
        )
    try:
        # ``clean_text`` removes characters the syllabifier cannot handle.
        # Keep brackets, even when the spelling rules flag them above, so this
        # separate check can still report structural problems.
        syllabify_text(value, clean_text=True, text_presyllabified=text_presyllabified)
    except LatinError as err:
        # volpiano-display-utilities phrases this as
        # "Word {word} contains non-alphabetic characters."; quote the word so
        # its boundaries are clear (e.g. an unmatched "["). If the upstream
        # wording ever changes, the message passes through unquoted.
        message = re.sub(
            r"^Word (.+) (contains non-alphabetic characters\.)$",
            r'Word "\1" \2',
            str(err),
        )
        problems.append(
            {
                "kind": "structural",
                "message": message,
                "marked_html": html.escape(value),
            }
        )
    except ValueError:
        # Some syllabification failure other than the disallowed characters
        # ``clean_text`` has already removed. Describe it generically rather
        # than claiming a character problem we haven't actually located (there
        # would be nothing marked to point at).
        problems.append(
            {
                "kind": "structural",
                "message": "couldn't be syllabified.",
                "marked_html": html.escape(value),
            }
        )
    return problems


class ChantTextField(forms.CharField):
    """
    Base class for the chant text fields whose contents are checked for
    syllabification problems. ``ChantTextWarningsMixin`` finds these fields on
    a form by type, so any form declaring one gets the non-blocking warning
    without further wiring. Subclasses set the spelling rules and whether
    the contents have already been syllabified.
    """

    text_presyllabified: bool = False
    disallowed_chars: frozenset[str] = frozenset()
    tolerated_chars: frozenset[str] = TOLERATED_CHARS


class CantusDBLatinField(ChantTextField):
    """Standardized spelling allows periods and square brackets, but not curly ones."""

    disallowed_chars = frozenset("{}")
    tolerated_chars = TOLERATED_CHARS | frozenset(".")


class CantusDBSourceLatinField(ChantTextField):
    """Source spelling allows periods and curly brackets, but not square ones."""

    disallowed_chars = frozenset("[]")
    tolerated_chars = TOLERATED_CHARS | frozenset(".")


class CantusDBSyllabifiedLatinField(ChantTextField):
    """A chant text field holding text that has already been syllabified."""

    text_presyllabified = True


class ChantTextWarningsMixin:
    """
    A form mixin for chant forms with text fields. After the form's data has
    been cleaned, every ``ChantTextField`` on the form is checked to see whether
    its contents can be syllabified. Texts that cannot be syllabified do *not*
    invalidate the form (so the chant can still be saved); instead each problem
    is collected in ``self.text_problems`` -- a list of dicts with ``field``,
    ``label``, ``kind``, ``message`` and ``marked_html`` keys -- for the view to
    surface as a non-blocking warning (see #1681).
    """

    def clean(self) -> Optional[dict[str, Any]]:
        cleaned_data = super().clean()
        # ``cleaned_data`` can be None if a parent ``clean()`` returns nothing.
        data = cleaned_data if cleaned_data is not None else self.cleaned_data
        self.text_problems: list[dict[str, str]] = []
        for field_name, field in self.fields.items():
            if not isinstance(field, ChantTextField):
                continue
            label = str(field.label) if field.label else pretty_name(field_name)
            self.text_problems.extend(
                {"field": field_name, "label": label, **problem}
                for problem in find_chant_text_problems(
                    data.get(field_name),
                    text_presyllabified=field.text_presyllabified,
                    disallowed_chars=field.disallowed_chars,
                    tolerated_chars=field.tolerated_chars,
                )
            )
        return cleaned_data


class StyledChoiceField(forms.ChoiceField):
    """
    A custom ChoiceField that uses the custom SelectWidget defined in widgets.py
    as its widget (for styling).
    """

    widget = SelectWidget()


class FormsetOptimizedModelChoiceIterator(forms.models.ModelChoiceIterator):
    """
    An iterator for the FormsetOptimizedModelChoiceField that does not
    evaluate the queryset for each form in the formset. Instead of iterating
    through the field's queryset, we iterate through the field's choices.
    """

    def __init__(self, field):
        self.field = field
        self.choices = field.choices
        self.queryset = field.queryset

    def __iter__(self):
        if self.field.empty_label is not None:
            yield ("", self.field.empty_label)
        queryset = self.queryset
        if queryset is None:
            queryset = self.field.queryset
        for obj in queryset:
            yield self.choice(obj)


class FormsetOptimizedModelChoiceField(forms.ModelChoiceField):
    """
    A ModelChoiceField that is optimized for a ModelFormset.
    In the defaul ModelChoiceField, a queryset is evaluated for
    each form in the formset, leading to a large number of queries
    when summed over multiple formsets.
    """

    def __init__(self, queryset, choices, *args, **kwargs):
        super().__init__(queryset, *args, **kwargs)
        self.choices = choices


class ChantEntryForm(ChantTextWarningsMixin, forms.ModelForm):
    gabc = forms.CharField(
        label="GABC melody",
        widget=TextAreaWidget,
        required=False,
        strip=False,
        empty_value=None,
    )

    def __init__(self, *args, source: Optional[Source] = None, **kwargs):
        super().__init__(*args, **kwargs)
        if (
            source is None
            or not source.segment_m2m.filter(
                pk=settings.CHINESE_CATHOLIC_PLAINCHANT_SEGMENT_ID
            ).exists()
        ):
            del self.fields["gabc"]


class ChantCreateForm(ChantEntryForm):
    class Meta:
        model = Chant
        # specify either 'fields' or 'excludes' so that django knows which fields to use
        fields = [
            "marginalia",
            "folio",
            "c_sequence",
            "service",
            "genre",
            "position",
            "cantus_id",
            "feast",
            "mode",
            "differentia",
            "diff_db",
            "finalis",
            "extra",
            "chant_range",
            "manuscript_full_text_std_spelling",
            "manuscript_full_text",
            "volpiano",
            "gabc",
            "image_link",
            "melody_id",
            "content_structure",
            "indexing_notes",
            "addendum",
            "project",
            "liturgical_function",
            "polyphony",
            "cm_melody_id",
            "incipit_of_refrain",
            "later_addition",
            "rubrics",
            "source",
            "text_language",
        ]
        # the widgets dictionary is ignored for a model field with a non-empty
        # choices attribute. In this case, you must override the form field to
        # use a different widget. this goes for all foreignkey and required fields
        # here, which are written explicitly below to override form field
        widgets = {
            "marginalia": TextInputWidget(),
            # folio: defined below (required)
            # c_sequence: defined below (required)
            "service": autocomplete.ModelSelect2(url="service-autocomplete"),
            "genre": autocomplete.ModelSelect2(url="genre-autocomplete"),
            "position": TextInputWidget(),
            "cantus_id": TextInputWidget(),
            "feast": autocomplete.ModelSelect2(url="feast-autocomplete"),
            "mode": TextInputWidget(),
            "differentia": TextInputWidget(),
            "diff_db": autocomplete.ModelSelect2(url="differentia-autocomplete"),
            "finalis": TextInputWidget(),
            "extra": TextInputWidget(),
            "chant_range": VolpianoInputWidget(),
            # manuscript_full_text_std_spelling: defined below (required & special field)
            # "manuscript_full_text": defined below (special field)
            "volpiano": VolpianoAreaWidget(),
            "image_link": TextInputWidget(),
            "melody_id": TextInputWidget(),
            "content_structure": TextInputWidget(),
            "indexing_notes": TextAreaWidget(),
            "addendum": TextInputWidget(),
            "polyphony": SelectWidget(),
            "liturgical_function": SelectWidget(),
            "cm_melody_id": TextInputWidget(),
            "incipit_of_refrain": TextInputWidget(),
            "later_addition": TextInputWidget(),
            "rubrics": TextInputWidget(),
            "text_language": SelectWidget(),
        }
        field_classes = {
            "genre": GenreServiceChoiceField,
            "service": GenreServiceChoiceField,
        }

    folio = forms.CharField(
        required=True,
        widget=TextInputWidget,
        help_text="Binding order",
    )

    c_sequence = forms.IntegerField(
        required=True,
        widget=TextInputWidget,
        help_text="Each folio starts with '1'.",
    )

    manuscript_full_text_std_spelling = CantusDBLatinField(
        widget=TextAreaWidget,
        help_text=Chant._meta.get_field("manuscript_full_text_std_spelling").help_text,
        label="Full text as in Source (standardized spelling)",
        required=True,
    )

    manuscript_full_text = CantusDBSourceLatinField(
        widget=TextAreaWidget,
        label="Full text as in Source (source spelling)",
        help_text=Chant._meta.get_field("manuscript_full_text").help_text,
        required=False,
    )

    project = SelectWidgetNameModelChoiceField(
        queryset=Project.objects.all().order_by("id"),
        initial=None,
        required=False,
        help_text="Select the project (if any) that the chant belongs to.",
    )

    def clean(self) -> dict[str, Any]:
        """
        Provide custom clean method that ensures the created chant does
        not duplicate the folio and c_sequence of an already-existing chant.
        """
        # Call super().clean() to ensure that the form's built-in validation
        # is run before our custom validation.
        super().clean()
        folio = self.cleaned_data["folio"]
        c_sequence = self.cleaned_data["c_sequence"]
        source = self.cleaned_data["source"]
        if source.chant_set.filter(folio=folio, c_sequence=c_sequence):
            raise forms.ValidationError(
                "Chant with the same sequence and folio already exists in this source.",
                code="duplicate-folio-sequence",
            )
        return self.cleaned_data


class SourceCreateForm(forms.ModelForm):
    class Meta:
        model = Source
        fields = [
            # "title",
            # "siglum",
            "holding_institution",
            "shelfmark",
            "name",
            "segment_m2m",
            "provenance",
            "provenance_notes",
            "full_source",
            "date",
            "century",
            "cursus",
            "current_editors",
            "melodies_entered_by",
            "inventoried_by",
            "full_text_entered_by",
            "description_entered_by",
            "proofreaders",
            "other_editors",
            "source_data_contributed_by",
            "complete_inventory",
            "summary",
            "liturgical_occasions",
            "description",
            "selected_bibliography",
            "image_link",
            "fragmentarium_id",
            "dact_id",
            "indexing_notes",
            "production_method",
            "source_completeness",
        ]
        widgets = {
            # "title": TextInputWidget(),
            # "siglum": TextInputWidget(),
            "holding_institution": autocomplete.ModelSelect2(
                url="holding-autocomplete"
            ),
            "shelfmark": TextInputWidget(),
            "provenance": autocomplete.ModelSelect2(url="provenance-autocomplete"),
            "name": TextInputWidget(),
            "provenance_notes": TextInputWidget(),
            "date": TextInputWidget(),
            "cursus": SelectWidget(),
            "summary": TextAreaWidget(),
            "liturgical_occasions": TextAreaWidget(),
            "description": MarkdownWidget(),
            "selected_bibliography": MarkdownWidget(),
            "image_link": TextInputWidget(),
            "fragmentarium_id": TextInputWidget(),
            "dact_id": TextInputWidget(),
            "indexing_notes": TextAreaWidget(),
            "current_editors": autocomplete.ModelSelect2Multiple(
                url="active-users-autocomplete"
            ),
            "melodies_entered_by": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "century": autocomplete.ModelSelect2Multiple(url="century-autocomplete"),
            "inventoried_by": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "full_text_entered_by": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "description_entered_by": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "proofreaders": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "other_editors": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "source_data_contributed_by": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "production_method": SelectWidget(),
            "source_completeness": SelectWidget(),
        }
        field_classes = {
            "segment_m2m": CheckboxNameModelMultipleChoiceField,
        }

    complete_inventory = StyledChoiceField(
        choices=COMPLETE_INVENTORY_FORM_CHOICES, required=False
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # "Benedicamus Domino" is a chant-level project designation, not a
        # source segment, so it's excluded here (see #2131).
        self.fields["segment_m2m"].queryset = Segment.objects.exclude(
            id=settings.BENEDICAMUS_DOMINO_SEGMENT_ID
        )


class ChantEditForm(ChantEntryForm):
    class Meta:
        model = Chant
        fields = [
            "manuscript_full_text_std_spelling",
            "manuscript_full_text",
            "volpiano",
            "gabc",
            "marginalia",
            "folio",
            "c_sequence",
            "feast",
            "service",
            "genre",
            "position",
            "cantus_id",
            "melody_id",
            "mode",
            "finalis",
            "differentia",
            "diff_db",
            "extra",
            "image_link",
            "indexing_notes",
            "addendum",
            "chant_range",
            "other_fields_proofread",
            "manuscript_full_text_std_proofread",
            "manuscript_full_text_proofread",
            "volpiano_proofread",
            "proofread_by",
            "project",
            "liturgical_function",
            "polyphony",
            "cm_melody_id",
            "incipit_of_refrain",
            "later_addition",
            "rubrics",
            "source",
            "text_language",
        ]
        widgets = {
            # manuscript_full_text_std_spelling: defined below (required) & special field
            # manuscript_full_text: defined below (special field)
            "volpiano": VolpianoAreaWidget(),
            "marginalia": TextInputWidget(),
            # folio: defined below (required)
            # c_sequence: defined below (required)
            "feast": autocomplete.ModelSelect2(url="feast-autocomplete"),
            "service": autocomplete.ModelSelect2(url="service-autocomplete"),
            "genre": autocomplete.ModelSelect2(url="genre-autocomplete"),
            "position": TextInputWidget(),
            "cantus_id": TextInputWidget(),
            "melody_id": TextInputWidget(),
            "mode": TextInputWidget(),
            "finalis": TextInputWidget(),
            "differentia": TextInputWidget(),
            "diff_db": autocomplete.ModelSelect2(url="differentia-autocomplete"),
            "extra": TextInputWidget(),
            "image_link": TextInputWidget(),
            "indexing_notes": TextAreaWidget(),
            "addendum": TextInputWidget(),
            "chant_range": VolpianoAreaWidget(),
            "other_fields_proofread": CheckboxWidget(),
            "manuscript_full_text_std_proofread": CheckboxWidget(),
            "manuscript_full_text_proofread": CheckboxWidget(),
            "volpiano_proofread": CheckboxWidget(),
            "proofread_by": autocomplete.ModelSelect2Multiple(
                url="proofread-by-autocomplete"
            ),
            "polyphony": SelectWidget(),
            "liturgical_function": SelectWidget(),
            "cm_melody_id": TextInputWidget(),
            "incipit_of_refrain": TextInputWidget(),
            "later_addition": TextInputWidget(),
            "rubrics": TextInputWidget(),
            "text_language": SelectWidget(),
        }
        field_classes = {
            "genre": GenreServiceChoiceField,
            "service": GenreServiceChoiceField,
        }

    manuscript_full_text_std_spelling = CantusDBLatinField(
        widget=TextAreaWidget,
        help_text=Chant._meta.get_field("manuscript_full_text_std_spelling").help_text,
        label="Full text as in Source (standardized spelling)",
        required=False,
    )

    manuscript_full_text = CantusDBSourceLatinField(
        widget=TextAreaWidget,
        label="Full text as in Source (source spelling)",
        help_text=Chant._meta.get_field("manuscript_full_text").help_text,
        required=False,
    )

    folio = forms.CharField(
        required=True,
        widget=TextInputWidget,
        help_text="Binding order",
    )

    c_sequence = forms.IntegerField(
        required=True,
        widget=TextInputWidget,
        help_text="Each folio starts with '1'.",
    )

    project = SelectWidgetNameModelChoiceField(
        queryset=Project.objects.all().order_by("id"),
        help_text="Select the project (if any) that the chant belongs to.",
        required=False,
    )

    # The chant's values when the page was loaded. A save then writes only
    # the fields the user changed: an edit page left open must not put back
    # values someone changed in the meantime, e.g. sequence numbers fixed in
    # bulk edit (#2253).
    loaded = forms.CharField(widget=HiddenInput(), required=False)
    changed_meanwhile = False

    STALE_ERROR = "This chant was changed after you opened this page."
    RELOAD_ERROR = "Reload the page and make your change again."

    # Only shown to users who can proofread the chant (see chant_edit.html).
    PROOFREADING_FIELDS = (
        "chant_range",
        "other_fields_proofread",
        "manuscript_full_text_std_proofread",
        "manuscript_full_text_proofread",
        "volpiano_proofread",
        "proofread_by",
    )

    def __init__(self, *args: Any, can_proofread: bool = True, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not can_proofread:
            # Not on the page, so not submitted: leave them as they are.
            for name in self.PROOFREADING_FIELDS:
                del self.fields[name]
        self.initial["loaded"] = json.dumps(
            {name: self._value_now(name) for name in self._compared()}
        )

    def _compared(self) -> list[str]:
        return [name for name in self.fields if name not in ("loaded", "source")]

    def _value_now(self, name: str) -> Any:
        """The chant's saved value for `name`, as it is stored in `loaded`."""
        return _loaded_value(self.get_initial_for_field(self.fields[name], name))

    @cached_property
    def loaded_values(self) -> Optional[dict[str, Any]]:
        """What the page showed when it was loaded, if the page sent it."""
        if not self.is_bound:
            return None
        try:
            values = json.loads(self.data.get(self.add_prefix("loaded")) or "")
        except ValueError:
            return None
        return values if isinstance(values, dict) else None

    def _differs(self, name: str, value: Any) -> bool:
        """Whether what was submitted for `name` differs from `value`."""
        data = self[name].data
        field = self.fields[name]
        if isinstance(field, forms.BooleanField):
            # A checkbox: an empty (NULL) flag shows as unticked.
            return bool(value) != bool(field.to_python(data))
        if (value is None or isinstance(value, str)) and (
            data is None or isinstance(data, str)
        ):
            return _as_submitted(value) != _as_submitted(data)
        return field.has_changed(value, data)

    @cached_property
    def changed_data(self) -> list[str]:
        """The fields the user changed on the page."""
        loaded = self.loaded_values
        if loaded is None:
            return [name for name in super().changed_data if name != "loaded"]
        # A field the snapshot doesn't cover counts as changed, so every
        # field that gets written is reported (the view decides from this
        # list whether proofreading approval still holds).
        return [
            name
            for name in self._compared()
            if name not in loaded or self._differs(name, loaded[name])
        ]

    def _keep_newer_values(self) -> None:
        """
        Only the fields the user changed are written; every other field keeps
        the chant's current value, including one changed after the page was
        loaded. A field the user changed that was also changed in the
        meantime refuses the save rather than overwriting someone's change.
        """
        loaded = self.loaded_values
        if loaded is None:
            return
        changed_by_user = set(self.changed_data)
        conflicts = []
        for name in self._compared():
            changed_meanwhile = self._value_now(name) != loaded.get(name)
            if name not in changed_by_user:
                if name in self.cleaned_data or changed_meanwhile:
                    field = self.fields[name]
                    value = getattr(self.instance, name)
                    if isinstance(field, forms.ModelMultipleChoiceField):
                        value = value.all()
                    self.cleaned_data[name] = value
                if changed_meanwhile:
                    self._errors.pop(name, None)
            elif name in loaded and changed_meanwhile:
                if self._differs(name, self._value_now(name)):
                    conflicts.append(name)
        if conflicts:
            self.changed_meanwhile = True
            self.add_error(None, self.STALE_ERROR)

    def full_clean(self) -> None:
        super().full_clean()
        # After any other errors (e.g. the folio/sequence check), so the
        # message reads: changed, what else is wrong, what to do.
        if self.changed_meanwhile:
            self.add_error(None, self.RELOAD_ERROR)

    def clean_manuscript_full_text_std_spelling(self) -> Optional[str]:
        """
        Provide a custom validation function for the
        manuscript_full_text_std_spelling field to ensure that
        if it initially contained text, it cannot be made blank.
        """
        if (
            self["manuscript_full_text_std_spelling"].initial
            and not self["manuscript_full_text_std_spelling"].data
        ):
            raise forms.ValidationError(
                "This field cannot be blank for this chant.",
                code="txt-req-prev-existing",
            )
        entered_text: str = self["manuscript_full_text_std_spelling"].data
        return entered_text

    def clean(self) -> dict[str, Any]:
        """
        Custom validation to ensure that the edited chant does not duplicate
        the folio and c_sequence of an already-existing chant.
        """
        # Fields the user didn't touch keep the chant's current values, so the
        # checks below see what will actually be saved.
        self._keep_newer_values()
        # Call super().clean() to ensure that the form's built-in validation
        # is run before our custom validation.
        super().clean()
        folio = self.cleaned_data["folio"]
        c_sequence = self.cleaned_data["c_sequence"]
        source = self.cleaned_data["source"]
        if (
            source.chant_set.exclude(id=self.instance.id)
            .filter(folio=folio, c_sequence=c_sequence)
            .exists()
        ):
            raise forms.ValidationError(
                "A chant with this folio and sequence already exists.",
                code="duplicate-folio-sequence",
            )
        return self.cleaned_data


class SourceEditForm(forms.ModelForm):
    class Meta:
        model = Source
        fields = [
            # "title",
            # "siglum",
            "holding_institution",
            "shelfmark",
            "name",
            "segment_m2m",
            "provenance",
            "provenance_notes",
            "full_source",
            "date",
            "century",
            "cursus",
            "complete_inventory",
            "summary",
            "liturgical_occasions",
            "description",
            "selected_bibliography",
            "image_link",
            "fragmentarium_id",
            "dact_id",
            "indexing_notes",
            "melodies_entered_by",
            "inventoried_by",
            "full_text_entered_by",
            "description_entered_by",
            "proofreaders",
            "other_editors",
            "source_data_contributed_by",
            "production_method",
            "source_completeness",
        ]
        widgets = {
            "holding_institution": autocomplete.ModelSelect2(
                url="holding-autocomplete"
            ),
            "shelfmark": TextInputWidget(),
            "segment_m2m": CheckboxSelectMultiple(),
            "name": TextInputWidget(),
            "provenance": autocomplete.ModelSelect2(url="provenance-autocomplete"),
            "provenance_notes": TextInputWidget(),
            "date": TextInputWidget(),
            "cursus": SelectWidget(),
            "summary": TextAreaWidget(),
            "liturgical_occasions": TextAreaWidget(),
            "description": MarkdownWidget(),
            "selected_bibliography": MarkdownWidget(),
            "image_link": TextInputWidget(),
            "fragmentarium_id": TextInputWidget(),
            "dact_id": TextInputWidget(),
            "indexing_notes": TextAreaWidget(),
            "melodies_entered_by": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "century": autocomplete.ModelSelect2Multiple(url="century-autocomplete"),
            "inventoried_by": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "full_text_entered_by": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "description_entered_by": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "proofreaders": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "other_editors": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "source_data_contributed_by": autocomplete.ModelSelect2Multiple(
                url="all-users-autocomplete"
            ),
            "production_method": SelectWidget(),
            "source_completeness": SelectWidget(),
        }
        field_classes = {
            "segment_m2m": CheckboxNameModelMultipleChoiceField,
        }

    complete_inventory = StyledChoiceField(
        choices=COMPLETE_INVENTORY_FORM_CHOICES, required=False
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # "Benedicamus Domino" is a chant-level project designation, not a
        # source segment, so it's excluded here (see #2131).
        self.fields["segment_m2m"].queryset = Segment.objects.exclude(
            id=settings.BENEDICAMUS_DOMINO_SEGMENT_ID
        )


class ChantSearchForm(forms.Form):
    feast = forms.ModelChoiceField(
        queryset=Feast.objects.all(),
        required=False,
        widget=autocomplete.ModelSelect2(url="feast-autocomplete"),
    )
    differentia_id = forms.ModelChoiceField(
        queryset=Differentia.objects.all(),
        required=False,
        label="Differentia ID",
        widget=autocomplete.ModelSelect2(url="differentia-autocomplete"),
    )


class SourceBrowseChantsProofreadForm(forms.Form):
    manuscript_full_text_std_proofread = forms.ChoiceField(
        label="Full text as in Source (standardized spelling) proofread",
        choices=PROOFREAD_CHOICES,
        widget=forms.RadioSelect,
        required=False,
    )
    manuscript_full_text_proofread = forms.ChoiceField(
        label="Full text as in Source (source spelling) proofread",
        choices=PROOFREAD_CHOICES,
        widget=forms.RadioSelect,
        required=False,
    )

    volpiano_proofread = forms.ChoiceField(
        label="Volpiano proofread",
        choices=PROOFREAD_CHOICES,
        widget=forms.RadioSelect,
        required=False,
    )

    other_fields_proofread = forms.ChoiceField(
        label="Other fields proofread",
        choices=PROOFREAD_CHOICES,
        widget=forms.RadioSelect,
        required=False,
    )


# Debra (#2327): for sequences, `s_sequence` is the order within the source,
# not the position on the folio, so it is labelled "Order".
SEQUENCE_ORDER_HELP = (
    "The order of this sequence within the source (not its position on the folio)."
)


class SequenceEditForm(forms.ModelForm):
    class Meta:
        model = Sequence
        fields = [
            "title",
            # "siglum",
            "incipit_std_spelling",
            "incipit",
            "folio",
            "s_sequence",
            "genre",
            "rubrics",
            "analecta_hymnica",
            "indexing_notes",
            "date",
            "col1",
            "col2",
            "col3",
            "ah_volume",
            "source",
            "cantus_id",
            "image_link",
        ]
        widgets = {
            "title": TextInputWidget(),
            # "siglum": TextInputWidget(),
            "incipit_std_spelling": TextInputWidget(),
            "incipit": TextInputWidget(),
            "folio": TextInputWidget(),
            "s_sequence": TextInputWidget(),
            "rubrics": TextInputWidget(),
            "analecta_hymnica": TextInputWidget(),
            "indexing_notes": TextAreaWidget(),
            "date": TextInputWidget(),
            "col1": TextInputWidget(),
            "col2": TextInputWidget(),
            "col3": TextInputWidget(),
            "ah_volume": TextInputWidget(),
            "cantus_id": TextInputWidget(),
            "image_link": TextInputWidget(),
        }
        labels = {"s_sequence": "Order"}
        help_texts = {"s_sequence": SEQUENCE_ORDER_HELP}

    genre = GenreServiceChoiceField(
        queryset=Genre.objects.all().order_by("name"), required=False
    )
    genre.widget.attrs.update({"class": "form-control custom-select custom-select-sm"})

    # select_related avoids an N+1 query: rendering each option calls
    # Source.__str__, which reads source.holding_institution (see #2039).
    source = forms.ModelChoiceField(
        queryset=Source.objects.select_related("holding_institution").order_by("title"),
        required=False,
    )
    source.widget.attrs.update({"class": "form-control custom-select custom-select-sm"})


class ChantEditSyllabificationForm(ChantTextWarningsMixin, forms.ModelForm):
    class Meta:
        model = Chant
        fields = [
            "manuscript_full_text",
            "manuscript_syllabized_full_text",
        ]

    manuscript_full_text = CantusDBSourceLatinField(
        widget=TextAreaWidget, label="Full text as in Source (source spelling)"
    )

    manuscript_syllabized_full_text = CantusDBSyllabifiedLatinField(
        widget=TextAreaWidget, label="Syllabized full text"
    )


# The chant text fields the ``validate-chant-text`` endpoint checks, mapped to
# the label, spelling rules and syllabification setting to use for each. The
# endpoint sees only POST data, so unlike ``ChantTextWarningsMixin`` it can't
# find the fields on a form by type -- this derives the same information from
# the forms that declare them, so the two still agree.
# ``chant_text_validation.js`` mirrors these names.
CHANT_TEXT_FIELDS: dict[str, dict[str, Any]] = {
    name: {
        "label": str(field.label) if field.label else pretty_name(name),
        "text_presyllabified": field.text_presyllabified,
        "disallowed_chars": field.disallowed_chars,
        "tolerated_chars": field.tolerated_chars,
    }
    for form_class in (ChantCreateForm, ChantEditForm, ChantEditSyllabificationForm)
    for name, field in form_class.base_fields.items()
    if isinstance(field, ChantTextField)
}


class AdminCenturyForm(forms.ModelForm):
    class Meta:
        model = Century
        fields = "__all__"

    name = forms.CharField(required=True, widget=TextInputWidget)


class AdminChantForm(forms.ModelForm):
    class Meta:
        model = Chant
        fields = "__all__"
        widgets = {
            "volpiano": VolpianoAreaWidget(),
            "indexing_notes": TextAreaWidget(),
            "manuscript_full_text_std_proofread": CheckboxWidget(),
            "manuscript_full_text_proofread": CheckboxWidget(),
            "volpiano_proofread": CheckboxWidget(),
            "other_fields_proofread": CheckboxWidget(),
            "chant_range": VolpianoAreaWidget(),
        }

    manuscript_full_text_std_spelling = forms.CharField(
        required=True,
        widget=TextAreaWidget,
        help_text="Manuscript full text with standardized spelling. Enter the words "
        "according to the manuscript but normalize their spellings following "
        "Classical Latin forms. Use upper-case letters for proper nouns, "
        'the first word of each chant, and the first word after "Alleluia" for '
        "Mass Alleluias. Punctuation is omitted.",
    )
    # Django's default text area widget selection for form inputs is non-intuitive
    # and manual updates to fields (e.g., changing required=True) affect widget properties unexpectedly;
    # this workaround is our current best solution.
    manuscript_full_text_std_spelling.widget.attrs.update(
        {"style": "width: 610px; height: 170px;"}
    )

    folio = forms.CharField(
        required=True,
        widget=TextInputWidget,
        help_text="Binding order",
    )

    c_sequence = forms.CharField(
        required=True,
        widget=TextInputWidget,
        help_text="Each folio starts with '1'.",
        label="Sequence",
    )

    service = GenreServiceChoiceField(
        queryset=Service.objects.all().order_by("name"),
        required=False,
    )
    genre = GenreServiceChoiceField(
        queryset=Genre.objects.all().order_by("name"), required=False
    )

    proofread_by = forms.ModelMultipleChoiceField(
        queryset=get_user_model()
        .objects.filter(Q(is_superuser=True) | Q(groups_new__name="editor"))
        .distinct()
        .order_by("last_name"),
        required=False,
        widget=FilteredSelectMultiple(verbose_name="proofread by", is_stacked=False),
    )

    def clean(self) -> Optional[dict[str, Any]]:
        # The same rule as the add and edit pages: one chant per folio and
        # sequence in a source (#2253).
        cleaned_data = super().clean()
        source = cleaned_data.get("source")
        folio = cleaned_data.get("folio")
        sequence = cleaned_data.get("c_sequence")
        try:
            # This field takes any text; a non-number is reported by the
            # model's own validation, so don't look it up.
            sequence = Chant._meta.get_field("c_sequence").to_python(sequence)
        except ValidationError:
            sequence = None
        if source and folio and sequence is not None:
            # Take turns with the add, edit and bulk-edit saves, in the same
            # order (source, then chant). The admin saves in a transaction.
            if transaction.get_connection().in_atomic_block:
                lock_sources([source.pk])
            taken = Chant.objects.filter(
                source=source, folio=folio, c_sequence=sequence
            ).exclude(pk=self.instance.pk)
            if taken.exists():
                self.add_error("c_sequence", DUPLICATE_PLACE_ERROR)
        return cleaned_data


class AdminFeastForm(forms.ModelForm):
    class Meta:
        model = Feast
        fields = "__all__"

    name = forms.CharField(required=True, widget=TextInputWidget)


class AdminGenreForm(forms.ModelForm):
    class Meta:
        model = Genre
        fields = "__all__"

    name = forms.CharField(required=True, widget=TextInputWidget)
    description = forms.CharField(required=True, widget=TextAreaWidget)


class AdminNotationForm(forms.ModelForm):
    class Meta:
        model = Notation
        fields = "__all__"

    name = forms.CharField(required=True, widget=TextInputWidget)
    name.widget.attrs.update({"style": "width: 400px;"})


class AdminServiceForm(forms.ModelForm):
    class Meta:
        model = Service
        fields = "__all__"

    name = forms.CharField(required=True, widget=TextInputWidget)
    description = forms.CharField(required=True, widget=TextAreaWidget)


class AdminProvenanceForm(forms.ModelForm):
    class Meta:
        model = Provenance
        fields = "__all__"

    name = forms.CharField(required=True, widget=TextInputWidget)


class AdminSegmentForm(forms.ModelForm):
    class Meta:
        model = Segment
        fields = "__all__"

    name = forms.CharField(required=True, widget=TextInputWidget)
    name.widget.attrs.update({"style": "width: 400px;"})


class AdminSequenceForm(forms.ModelForm):
    class Meta:
        model = Sequence
        fields = "__all__"
        widgets = {
            "volpiano": VolpianoAreaWidget(),
            "indexing_notes": TextAreaWidget(),
            "manuscript_full_text_std_proofread": CheckboxWidget(),
            "manuscript_full_text_proofread": CheckboxWidget(),
            "volpiano_proofread": CheckboxWidget(),
            "other_fields_proofread": CheckboxWidget(),
            "chant_range": VolpianoAreaWidget(),
        }
        labels = {"s_sequence": "Order"}
        help_texts = {"s_sequence": SEQUENCE_ORDER_HELP}

    service = GenreServiceChoiceField(
        queryset=Service.objects.all().order_by("name"),
        required=False,
    )
    genre = GenreServiceChoiceField(
        queryset=Genre.objects.all().order_by("name"), required=False
    )

    proofread_by = forms.ModelMultipleChoiceField(
        queryset=get_user_model()
        .objects.filter(Q(is_superuser=True) | Q(groups_new__name="editor"))
        .distinct()
        .order_by("last_name"),
        required=False,
        widget=FilteredSelectMultiple(verbose_name="proofread by", is_stacked=False),
    )


# class AdminSourceForm(forms.ModelForm):
#     class Meta:
#         model = Source
#         fields = "__all__"
#
#     # title = forms.CharField(
#     #     required=True,
#     #     widget=TextInputWidget,
#     #     help_text="Full Source Identification (City, Archive, Shelf-mark)",
#     # )
#     # title.widget.attrs.update({"style": "width: 610px;"})
#     #
#     # siglum = forms.CharField(
#     #     required=True,
#     #     widget=TextInputWidget,
#     #     help_text="RISM-style siglum + Shelf-mark (e.g. GB-Ob 202).",
#     # )
#
#     shelfmark = forms.CharField(
#         required=True,
#         widget=TextInputWidget,
#     )
#
#     name = forms.CharField(required=False, widget=TextInputWidget)
#
#     holding_institution = forms.ModelChoiceField(
#         queryset=Institution.objects.all().order_by("city", "name"),
#         required=False,
#     )
#
#     provenance = forms.ModelChoiceField(
#         queryset=Provenance.objects.all().order_by("name"),
#         required=False,
#     )
#
#     century = forms.ModelMultipleChoiceField(
#         queryset=Century.objects.all().order_by("name"),
#         required=False,
#         widget=FilteredSelectMultiple(verbose_name="Century", is_stacked=False),
#     )
#
#     current_editors = forms.ModelMultipleChoiceField(
#         queryset=get_user_model()
#         .objects.filter(
#             Q(groups__name="project manager")
#             | Q(groups__name="editor")
#             | Q(groups__name="contributor")
#         )
#         .distinct()
#         .order_by("full_name"),
#         required=False,
#         widget=FilteredSelectMultiple(verbose_name="current editors", is_stacked=False),
#     )
#
#     inventoried_by = forms.ModelMultipleChoiceField(
#         queryset=get_user_model().objects.all().order_by("full_name"),
#         required=False,
#         widget=FilteredSelectMultiple(verbose_name="inventoried by", is_stacked=False),
#     )
#
#     full_text_entered_by = forms.ModelMultipleChoiceField(
#         queryset=get_user_model().objects.all().order_by("full_name"),
#         required=False,
#         widget=FilteredSelectMultiple(
#             verbose_name="full text entered by", is_stacked=False
#         ),
#     )
#
#     description_entered_by = forms.ModelMultipleChoiceField(
#         queryset=get_user_model().objects.all().order_by("full_name"),
#         required=False,
#         widget=FilteredSelectMultiple(
#             verbose_name="description entered by", is_stacked=False
#         ),
#     )
#
#     melodies_entered_by = forms.ModelMultipleChoiceField(
#         queryset=get_user_model().objects.all().order_by("full_name"),
#         required=False,
#         widget=FilteredSelectMultiple(
#             verbose_name="melodies entered by", is_stacked=False
#         ),
#     )
#
#     proofreaders = forms.ModelMultipleChoiceField(
#         queryset=get_user_model().objects.all().order_by("full_name"),
#         required=False,
#         widget=FilteredSelectMultiple(verbose_name="proofreaders", is_stacked=False),
#     )
#
#     other_editors = forms.ModelMultipleChoiceField(
#         queryset=get_user_model().objects.all().order_by("full_name"),
#         required=False,
#         widget=FilteredSelectMultiple(verbose_name="other editors", is_stacked=False),
#     )
#
#     complete_inventory = forms.ChoiceField(
#         choices=COMPLETE_INVENTORY_FORM_CHOICES, required=False
#     )


class AdminUserChangeForm(forms.ModelForm):
    class Meta:
        model = get_user_model()
        fields = "__all__"

    email = forms.CharField(
        required=True,
        widget=TextInputWidget,
    )
    email.widget.attrs.update({"style": "width: 300px;"})

    password = ReadOnlyPasswordHashField(
        help_text=(
            "Raw passwords are not stored, so there is no way to see "
            "this user's password, but you can change the password "
            'using <a href="../password/">this form</a>.'
        )
    )


# Bound the work per import while allowing sources such as Tours 149, which
# has 1044 folios. Larger files can be split into separate imports.
MAX_IMAGE_LINK_ROWS = 5000

# Listing every bad row would produce an unreadable error, so name a few.
_MAX_REPORTED_INVALID_LINKS = 10


class ImageLinkForm(forms.Form):
    """
    Applies image links to the chants of a source, folio by folio.

    The page posts one JSON field holding the rows the preview table shows: a
    list of [folio, image_link] pairs in the order the CSV listed them. A
    hidden input per folio would instead send one field per folio, which
    exceeds DATA_UPLOAD_MAX_NUMBER_FIELDS on a source the size of Tours 149 and
    fails the request with HTTP 400 before form validation.

    A folio the file omits, and a folio whose link is blank, keeps the image
    link it already has. Folios that do not belong to this source are counted
    in `ignored_folios` and never written.
    """

    image_links = forms.JSONField(
        required=False,
        widget=HiddenInput(attrs={"id": "imgLinkData"}),
        error_messages={
            "invalid": (
                "The image links could not be read. "
                "Select the CSV file again and resubmit."
            )
        },
    )

    def __init__(
        self, *args: Any, source_folios: Iterable[str] = (), **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self.source_folios: set[str] = set(source_folios)
        self.ignored_folios: list[str] = []

    def clean_image_links(self) -> dict[str, str]:
        """
        Turn the submitted rows into the {folio: image link} map to write.

        Returns the links for this source's folios only, keeping the last row
        for a folio the file lists more than once.
        """
        rows = self.cleaned_data.get("image_links")
        unreadable = self.fields["image_links"].error_messages["invalid"]
        if not rows:
            raise ValidationError("Select a CSV file of image links before saving.")
        if not isinstance(rows, list):
            raise ValidationError(unreadable)
        if len(rows) > MAX_IMAGE_LINK_ROWS:
            raise ValidationError(
                f"The file holds {len(rows)} rows; at most "
                f"{MAX_IMAGE_LINK_ROWS} can be imported at once."
            )

        # Chant.image_link is a URL column of a fixed width, so a link that
        # passes URL validation can still be too long for the database to
        # store. Validate against the column the import writes to.
        link_field = NormalizedURLFormField(
            required=False,
            max_length=Chant._meta.get_field("image_link").max_length,
        )
        final_links: dict[str, str] = {}
        for row in rows:
            if not (
                isinstance(row, list)
                and len(row) == 2
                and all(isinstance(value, str) for value in row)
            ):
                raise ValidationError(unreadable)
            folio, image_link = (value.strip() for value in row)
            if folio not in self.source_folios:
                self.ignored_folios.append(folio)
                continue
            final_links[folio] = image_link

        image_links: dict[str, str] = {}
        invalid_links: list[str] = []
        # Resolve repeated folios before validating their final values. A
        # final blank keeps the stored link, even after a nonblank earlier row.
        for folio, image_link in final_links.items():
            if not image_link:
                continue
            try:
                if any(char in image_link for char in "\ufffd\r\n\t"):
                    raise ValidationError(
                        "The link contains unreadable characters or line breaks. "
                        "Correct the link and export the file as UTF-8 CSV."
                    )
                image_links[folio] = link_field.clean(image_link)
            except ValidationError as error:
                invalid_links.append(f"{folio} ({' '.join(error.messages)})")

        if invalid_links:
            reported = ", ".join(invalid_links[:_MAX_REPORTED_INVALID_LINKS])
            hidden = len(invalid_links) - _MAX_REPORTED_INVALID_LINKS
            if hidden > 0:
                reported += f", and {hidden} more"
            raise ValidationError(f"Fix the image links for these folios: {reported}.")
        if not final_links:
            raise ValidationError(
                "None of the folios in the file belong to this source, "
                "so there is nothing to save."
            )
        return image_links

    def save(self, source: Source) -> int:
        """
        Save the image links to the database.

        Args:
            source: The source to which the image links belong.

        Returns:
            The number of folios whose chants were given an image link.
        """
        image_links: dict[str, str] = self.cleaned_data["image_links"]
        with transaction.atomic():
            for folio, image_link in image_links.items():
                source.chant_set.filter(folio=folio).update(image_link=image_link)
        return len(image_links)


# The add and edit pages' wording, for the other places that check it (#2253).
DUPLICATE_PLACE_ERROR = "A chant with this folio and sequence already exists."


def _loaded_value(value: Any) -> Any:
    """A form's initial value in a form that survives JSON: objects as their
    ids, text with LF line breaks."""
    if isinstance(value, Model):
        return value.pk
    if isinstance(value, (list, tuple, QuerySet)):
        return sorted(_loaded_value(item) for item in value)
    if isinstance(value, str):
        return value.replace("\r\n", "\n")
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


def _as_submitted(value: Any) -> str:
    """`value` as text, the way a form submits it, with LF line breaks and no
    surrounding whitespace."""
    if value is None:
        return ""
    return str(value).replace("\r\n", "\n").strip()


class BrowseChantsBulkEditForm(ChantTextWarningsMixin, forms.ModelForm):
    class Meta:
        model = Chant
        fields = [
            "id",
            "folio",
            "c_sequence",
            "manuscript_full_text_std_spelling",
            "feast",
            "service",
            "genre",
            "position",
            "cantus_id",
            "mode",
        ]
        widgets = {
            "id": HiddenInput(),
            "position": TextInputWidget(),
            "cantus_id": TextInputWidget(),
            "mode": TextInputWidget(),
        }

    folio = forms.CharField(
        required=True,
        widget=TextInputWidget,
    )

    c_sequence = forms.IntegerField(
        required=True,
        widget=TextInputWidget,
    )

    manuscript_full_text_std_spelling = CantusDBLatinField(
        widget=TextAreaWidget,
        required=True,
        label="Full text (standard spelling)",
    )

    feast = forms.ChoiceField(
        widget=autocomplete.Select2(url="feast-autocomplete"), required=False
    )

    service = forms.ChoiceField(
        widget=autocomplete.Select2(url="service-autocomplete"), required=False
    )

    genre = forms.ChoiceField(
        widget=autocomplete.Select2(url="genre-autocomplete"), required=False
    )

    # The row's values when the page was loaded, so a save compares with what
    # the user saw, not with what's in the database now (#2253).
    loaded = forms.CharField(widget=HiddenInput(), required=False)

    STALE_ROW_ERROR = (
        "This chant was changed after you opened this page. "
        "Reload the page and make your change again."
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        field_choices = kwargs.pop("field_choices")
        self.field_objects: Dict[str, Dict[int, Model]] = kwargs.pop("field_objects")
        super().__init__(*args, **kwargs)
        self.fields["feast"].choices = field_choices["feast"]
        self.fields["service"].choices = field_choices["service"]
        self.fields["genre"].choices = field_choices["genre"]
        self.initial["loaded"] = self.loaded_json(
            {name: self[name].initial for name in self._editable()}
        )

    def _editable(self) -> list[str]:
        return [name for name in self.fields if name not in ("id", "loaded")]

    @staticmethod
    def loaded_json(values: dict[str, Any]) -> str:
        return json.dumps(
            {name: _as_submitted(value) for name, value in values.items()}
        )

    def saved_loaded_json(self) -> str:
        """The `loaded` value for this row after a save, so the open page can
        keep editing and save again without its own save counting as someone
        else's change."""
        return self.loaded_json(model_to_dict(self.instance, fields=self._editable()))

    @cached_property
    def loaded_values(self) -> Optional[dict[str, str]]:
        """What the page showed for this row, if the page sent it."""
        if not self.is_bound:
            return None
        try:
            values = json.loads(self.data.get(self.add_prefix("loaded")) or "")
        except ValueError:
            return None
        return values if isinstance(values, dict) else None

    def _differs_from(self, name: str, value: str) -> bool:
        """Whether the submitted `name` differs from `value` ("007" is 7)."""
        data = _as_submitted(self[name].data)
        field = self.fields[name]
        if isinstance(field, forms.IntegerField):
            try:
                return field.to_python(value) != field.to_python(data)
            except ValidationError:
                pass
        return value != data

    @cached_property
    def changed_data(self) -> list[str]:
        """The fields the user changed, so rows nobody touched aren't saved.

        The browser submits every value as text: a feast id as "12", line
        breaks as CRLF, and surrounding whitespace the field then strips.
        Django would count each of those as a change from the saved value,
        so saving the page re-saved every row and credited the editor with
        all of them (#2297).

        Changes are measured against what the page showed when it was
        loaded. Against the database, a chant someone else changed in the
        meantime would look "changed" on an older page, and saving that page
        put the old values back (#2253).
        """
        loaded = self.loaded_values
        if loaded is not None:
            return [
                name
                for name in self._editable()
                if name in loaded and self._differs_from(name, loaded[name])
            ]
        return [
            name
            for name in super().changed_data
            if name != "loaded"
            and _as_submitted(self[name].initial) != _as_submitted(self[name].data)
        ]

    def clean(self) -> dict[str, Any]:
        cleaned_data = super().clean()
        loaded = self.loaded_values
        if loaded is not None and self.changed_data:
            changed_meanwhile = [
                name
                for name in self._editable()
                if name in loaded and loaded[name] != _as_submitted(self[name].initial)
            ]
            if changed_meanwhile:
                raise ValidationError(self.STALE_ROW_ERROR)
        return cleaned_data

    def _clean_fk_field(self, field: str) -> Optional[Model]:
        id_str = self.cleaned_data[field]
        if id_str == "":
            return None
        obj = self.field_objects[field][int(id_str)]
        return obj

    def clean_feast(self) -> Optional[Feast]:
        return self._clean_fk_field("feast")

    def clean_genre(self) -> Optional[Genre]:
        return self._clean_fk_field("genre")

    def clean_service(self) -> Optional[Service]:
        return self._clean_fk_field("service")


class BaseBrowseChantsBulkEditFormset(forms.BaseModelFormSet):

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """
        Override the formset initialization to do a single
        query for the field choices instead of one query
        for each form in the formset.

        `user`, if given, is recorded as the last editor of the chants saved.
        """
        self.user = kwargs.pop("user", None)
        form_kwargs = kwargs.get("form_kwargs", {})
        feasts = Feast.objects.all().in_bulk()
        services = Service.objects.all().in_bulk()
        genres = Genre.objects.all().in_bulk()
        form_kwargs["field_choices"] = {
            "feast": [(feast.id, feast.name) for feast in feasts.values()],
            "service": [
                (service.id, service.dropdown_label) for service in services.values()
            ],
            "genre": [(genre.id, genre.dropdown_label) for genre in genres.values()],
        }
        form_kwargs["field_objects"] = {
            "feast": feasts,
            "service": services,
            "genre": genres,
        }
        kwargs["form_kwargs"] = form_kwargs
        kwargs["prefix"] = "chant_set"
        super().__init__(*args, **kwargs)

    def clean(self) -> None:
        """
        Refuse a save that would leave two chants in a source on the same
        folio and sequence (#2253), the rule the single add and edit pages
        already enforce. Only where every chant ends up counts, so swapping
        two chants' numbers is fine. Chants not on the page are counted too,
        and a duplicate already in the data doesn't block unrelated edits:
        a clash is only reported if one of its chants is moved by this save.
        The error goes on each moved row in the clash.
        """
        super().clean()
        if any(form.errors for form in self.forms):
            return

        final: dict[int, tuple] = {}  # chant id -> (source, folio, sequence)
        moved: set[int] = set()
        for form in self.forms:
            chant = form.instance
            # A row moves only if the user changed its folio or sequence and
            # the place really changes ("01" for 1 doesn't). Any other row
            # stays where the database has it (form.instance already holds
            # the posted values, so read form.initial).
            stored = (form.initial.get("folio"), form.initial.get("c_sequence"))
            place = (
                form.cleaned_data.get("folio"),
                form.cleaned_data.get("c_sequence"),
            )
            if {"folio", "c_sequence"} & set(form.changed_data) and place != stored:
                moved.add(chant.pk)
            else:
                place = stored
            final[chant.pk] = (chant.source_id, *place)
        if not moved:
            return

        # Every other chant on the folios the moved rows end up on.
        places = {final[pk] for pk in moved}
        sources = {source for source, _, _ in places}
        folios = {folio for _, folio, _ in places}
        others = (
            Chant.objects.filter(source_id__in=sources, folio__in=folios)
            .exclude(pk__in=final.keys())
            .values_list("pk", "source_id", "folio", "c_sequence")
        )
        holders: dict[tuple, list[int]] = {}
        for pk, place in final.items():
            holders.setdefault(place, []).append(pk)
        for pk, source, folio, sequence in others:
            holders.setdefault((source, folio, sequence), []).append(pk)

        form_of = {form.instance.pk: form for form in self.forms}
        for chants in holders.values():
            if len(chants) < 2:
                continue
            for pk in moved.intersection(chants):
                form_of[pk].add_error(None, DUPLICATE_PLACE_ERROR)

    def save_existing(self, form: Any, obj: Chant, commit: bool = True) -> Chant:
        # Only called for the rows that changed.
        if self.user is not None:
            obj.last_updated_by = self.user
        return super().save_existing(form, obj, commit=commit)


BrowseChantsBulkEditFormset = forms.modelformset_factory(
    Chant,
    form=BrowseChantsBulkEditForm,
    formset=BaseBrowseChantsBulkEditFormset,
    extra=0,
    can_delete=False,
    can_order=False,
)
