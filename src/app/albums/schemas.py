"""Pydantic request/response models (DTOs)."""

import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.albums.models import DESCRIPTION_MAX_LENGTH, PLACE_MAX_LENGTH, TITLE_MAX_LENGTH
from app.core.pagination import PageParams

Title = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=TITLE_MAX_LENGTH)
]
# An empty place or description is sent as null; a blank one is refused.
Place = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=PLACE_MAX_LENGTH)
]
Description = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=DESCRIPTION_MAX_LENGTH),
]


class AlbumPhotoRead(BaseModel):
    """One photograph: a public URL and the size it was stored at."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    url: str
    width: int
    height: int
    created_at: datetime


class AlbumSummary(BaseModel):
    """An album in the list: its card, without its photos."""

    id: uuid.UUID
    slug: str
    title: str
    place: str | None
    taken_on: date | None
    description: str | None
    cover: AlbumPhotoRead | None = Field(
        description="The chosen cover, or else the first photo; null when it has none."
    )
    photo_count: int
    created_at: datetime
    updated_at: datetime


class AlbumRead(AlbumSummary):
    photos: list[AlbumPhotoRead] = Field(description="In the order they were added.")


class AlbumCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    place: Place | None = None
    taken_on: date | None = None
    description: Description | None = None


class AlbumUpdate(BaseModel):
    """Send only what changes. Null clears `place`, `taken_on` and `description`, and sets
    the cover back to the first photo. The slug never changes, so links keep working."""

    model_config = ConfigDict(extra="forbid")

    title: Title | None = None
    place: Place | None = None
    taken_on: date | None = None
    description: Description | None = None
    cover_photo_id: uuid.UUID | None = None


class AlbumListParams(PageParams):
    pass
