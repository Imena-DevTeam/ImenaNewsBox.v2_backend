"""Pydantic request/response models (DTOs)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.wishes.schemas import UpcomingBirthday

NotificationKind = Literal["post", "resource", "album", "wish"]


class Notification(BaseModel):
    """Something that happened. The frontend words it; this says what and where."""

    kind: NotificationKind
    id: str = Field(description="The post's Sanity ID, or the resource's, album's or wish's ID.")
    at: datetime = Field(description="When it happened.")
    unread: bool = Field(description="Whether it happened since you last looked.")
    title: str | None = Field(
        default=None, description="The post's, document's or album's title; null for a wish."
    )
    slug: str | None = Field(default=None, description="A post's or album's slug, to link to.")
    actor: str | None = Field(
        default=None,
        description="Who did it, by display name: a wish's sender, a post's author.",
    )


class NotificationsRead(BaseModel):
    items: list[Notification] = Field(
        description="The last 30 days, newest first, at most 30. Never your own doing."
    )
    unread: int = Field(description="How many of `items` happened since you last looked.")
    seen_at: datetime | None = Field(description="When you last looked; null if never.")
    birthdays: list[UpcomingBirthday] = Field(
        description="Other members' birthdays today or in the next 7 days, soonest first. "
        "Not counted as unread: they're coming, not new."
    )
