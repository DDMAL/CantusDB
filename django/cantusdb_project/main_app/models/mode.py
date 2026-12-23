from django.db import models
from main_app.models import BaseModel


def mode_ids(**lookup) -> list[int]:
    """
    Ids of the modes matching `lookup` (e.g. value="8"), for filtering chants
    with `mode_id__in=`. Filtering on the ids themselves, rather than through
    the join to Mode, lets Postgres see how common each mode is: through the
    join it guessed 6,580 chants for "8" instead of 72,147 and chose a slow
    plan for narrow searches such as the Canadian Chant Database's.
    """
    return list(Mode.objects.filter(**lookup).values_list("pk", flat=True))


class Mode(BaseModel):
    """
    One allowed value of a chant's mode, such as "8", "*8", "6T" or "?"
    (see #2023). Chants and sequences point to one of these.
    """

    value = models.CharField(max_length=63, unique=True)
    description = models.TextField(
        blank=True,
        help_text="Shown as hover text next to the mode on the chant page.",
    )
    legacy = models.BooleanField(
        default=False,
        help_text="Kept on the chants that already use it, but not offered "
        "when creating or editing other chants.",
    )
    order = models.PositiveIntegerField(
        default=0, help_text="Position in the mode dropdown (lowest first)."
    )

    class Meta:
        ordering = ("order", "value")

    def __str__(self) -> str:
        # Mode is shown as its value everywhere (chant pages, tables, exports).
        return self.value
