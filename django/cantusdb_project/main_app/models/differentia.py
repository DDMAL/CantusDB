from main_app.models import BaseModel
from django.db import models


class Differentia(BaseModel):
    differentia_id = models.CharField(
        blank=False, null=False, max_length=255
    )  # values like `129a` get stored here
    melodic_transcription = models.CharField(
        blank=True, null=True, max_length=255
    )  # values like `1--k-k-l-j-k-h--4` get stored here
    mode = models.CharField(blank=True, null=True, max_length=255)
    # differentiae database stores information on mode, but we don't expect to ever need to display it
    # saeculorum - DD stores a volpiano snippet about the "saeculorum" part of the differentia, but we don't expect to ever need to display it
    # amen - DD stores a volpiano snippet about the "amen" part of the differentia, but we don't expect to ever need to display it

    class Meta:
        verbose_name_plural = "differentiae"

    def save(self, *args, **kwargs) -> None:
        # "118a " and "118a" would be listed as two differentiae (#1776)
        if self.differentia_id and self.differentia_id != self.differentia_id.strip():
            self.differentia_id = self.differentia_id.strip()
            # A save of only some fields must write the trimmed id too
            update_fields = kwargs.get("update_fields")
            if update_fields:
                kwargs["update_fields"] = {*update_fields, "differentia_id"}
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return self.differentia_id
