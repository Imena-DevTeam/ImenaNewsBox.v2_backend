"""Notifications, worked out rather than stored.

Everything a notification says is already kept somewhere: posts in Sanity, documents, albums
and wishes in Postgres. So there's no notifications table to fill or to clean: a member's
notifications are what happened in the last 30 days that they didn't do themselves, and
`users.notifications_seen_at` splits them into read and unread. Reading them changes nothing;
`mark_seen` is its own request.
"""

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.albums.models import Album, AlbumPhoto
from app.core.sanity import Sanity, SanityNotConfigured, SanityUnavailable
from app.notifications.schemas import Notification, NotificationsRead
from app.posts import service as posts_service
from app.resources.models import Resource
from app.users.models import User
from app.users.schemas import UserPublicRead
from app.wishes import service as wishes_service
from app.wishes.models import Wish
from app.wishes.schemas import UpcomingBirthday

logger = logging.getLogger(__name__)

WINDOW: Final = timedelta(days=30)
MAX_ITEMS: Final = 30
BIRTHDAYS_AHEAD_DAYS: Final = 7


async def _posts(
    sanity: Sanity, viewer: User, since: datetime, now: datetime
) -> list[Notification]:
    """New posts, from the first page of the shared posts cache. The blog being down or not
    set up leaves them out rather than failing every member's notifications. A post dated
    in the future isn't new yet: counted now, it would stay unread until its date, whatever
    the member did."""
    try:
        posts, _ = await posts_service.list_posts(sanity, offset=0, limit=MAX_ITEMS)
    except SanityUnavailable, SanityNotConfigured:
        logger.info("Notifications left out new posts: the blog couldn't be read")
        return []
    return [
        Notification(
            kind="post",
            id=post.id,
            at=post.published_at,
            unread=False,
            title=post.title,
            slug=post.slug,
            actor=post.author.name if post.author else None,
        )
        for post in posts
        if post.published_at is not None
        and since <= post.published_at <= now
        and not (
            viewer.sanity_author_id
            and post.author is not None
            and post.author.id == viewer.sanity_author_id
        )
    ]


async def _resources(db: AsyncSession, viewer: User, since: datetime) -> list[Notification]:
    rows = await db.execute(
        select(Resource.id, Resource.title, Resource.created_at)
        .where(Resource.created_at >= since, Resource.uploaded_by_id != viewer.id)
        .order_by(Resource.created_at.desc())
        .limit(MAX_ITEMS)
    )
    return [
        Notification(kind="resource", id=str(id_), at=at, unread=False, title=title)
        for id_, title, at in rows
    ]


async def _albums(db: AsyncSession, viewer: User, since: datetime) -> list[Notification]:
    """New albums with at least one photo: the gallery doesn't show an empty album, so
    announcing one would lead a member to nothing."""
    has_photos = select(AlbumPhoto.id).where(AlbumPhoto.album_id == Album.id).exists()
    rows = await db.execute(
        select(Album.id, Album.title, Album.slug, Album.created_at)
        .where(Album.created_at >= since, Album.created_by_id != viewer.id, has_photos)
        .order_by(Album.created_at.desc())
        .limit(MAX_ITEMS)
    )
    return [
        Notification(kind="album", id=str(id_), at=at, unread=False, title=title, slug=slug)
        for id_, title, slug, at in rows
    ]


async def _wishes(db: AsyncSession, viewer: User, since: datetime) -> list[Notification]:
    wishes = await db.scalars(
        select(Wish)
        .where(Wish.recipient_id == viewer.id, Wish.created_at >= since)
        .options(selectinload(Wish.sender))
        .order_by(Wish.created_at.desc())
        .limit(MAX_ITEMS)
    )
    return [
        Notification(
            kind="wish",
            id=str(wish.id),
            at=wish.created_at,
            unread=False,
            actor=wish.sender.display_name,
        )
        for wish in wishes
    ]


async def _birthdays(db: AsyncSession, viewer: User, on: date) -> list[UpcomingBirthday]:
    return [
        UpcomingBirthday(
            member=UserPublicRead.model_validate(item.member),
            falls_on=item.falls_on,
            days_until=item.days_until,
            wished=item.wished,
        )
        for item in await wishes_service.upcoming_birthdays(db, viewer, on=on)
        if item.days_until <= BIRTHDAYS_AHEAD_DAYS and item.member.id != viewer.id
    ]


async def notifications_for(
    db: AsyncSession, sanity: Sanity, viewer: User, *, now: datetime, on: date
) -> NotificationsRead:
    """What happened in the 30 days before `now`, newest first, and the birthdays of the
    week from `on`. Reads only."""
    since = now - WINDOW
    events = [
        *await _posts(sanity, viewer, since, now),
        *await _resources(db, viewer, since),
        *await _albums(db, viewer, since),
        *await _wishes(db, viewer, since),
    ]
    events.sort(key=lambda item: (item.at, item.id), reverse=True)
    seen = viewer.notifications_seen_at
    items = [
        item.model_copy(update={"unread": seen is None or item.at > seen})
        for item in events[:MAX_ITEMS]
    ]
    return NotificationsRead(
        items=items,
        unread=sum(item.unread for item in items),
        seen_at=seen,
        birthdays=await _birthdays(db, viewer, on),
    )


async def mark_seen(db: AsyncSession, viewer: User) -> None:
    """Everything up to now is read. Commits."""
    viewer.notifications_seen_at = datetime.now(UTC)
    await db.commit()
