"""Photo albums.

Photos are uploaded one at a time, each checked and stored by Cloudinary as a JPEG of at most
2048px a side. A file deleted from Cloudinary is never awaited: the service returns the public
IDs to delete and the router hands them to `BackgroundTasks`, where a lost delete only leaves
an unused file behind.
"""

import re
import unicodedata
import uuid
from collections.abc import Sequence
from typing import Final

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.albums.exceptions import (
    AlbumFull,
    AlbumNotFound,
    PhotoNotFound,
    TitleNotNull,
    UnknownCover,
)
from app.albums.models import MAX_PHOTOS_PER_ALBUM, SLUG_MAX_LENGTH, Album, AlbumPhoto
from app.albums.schemas import (
    AlbumCreate,
    AlbumPhotoRead,
    AlbumRead,
    AlbumSummary,
    AlbumUpdate,
)
from app.core.media import MediaStore
from app.users.models import User

# Room for "-123" after the words, should a title be used many times.
_SLUG_WORDS_LENGTH: Final = SLUG_MAX_LENGTH - 8


def slugify(title: str) -> str:
    """Lowercase ASCII words joined by dashes: "Fête à Kigali" is "fete-a-kigali"."""
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    words = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")
    return words[:_SLUG_WORDS_LENGTH].rstrip("-") or "album"


async def _free_slug(db: AsyncSession, title: str) -> str:
    base = slugify(title)
    taken = set(
        await db.scalars(
            select(Album.slug).where((Album.slug == base) | Album.slug.like(f"{base}-%"))
        )
    )
    if base not in taken:
        return base
    number = 2
    while f"{base}-{number}" in taken:
        number += 1
    return f"{base}-{number}"


def _summary(album: Album, cover: AlbumPhoto | None, count: int) -> AlbumSummary:
    return AlbumSummary(
        id=album.id,
        slug=album.slug,
        title=album.title,
        place=album.place,
        taken_on=album.taken_on,
        description=album.description,
        cover=AlbumPhotoRead.model_validate(cover) if cover is not None else None,
        photo_count=count,
        created_at=album.created_at,
        updated_at=album.updated_at,
    )


async def _covers_and_counts(
    db: AsyncSession, albums: Sequence[Album]
) -> tuple[dict[uuid.UUID, AlbumPhoto], dict[uuid.UUID, int]]:
    """Each album's cover (the chosen one, or else its first photo) and its photo count, in
    three queries whatever the number of albums."""
    ids = [album.id for album in albums]
    if not ids:
        return {}, {}
    counts = {
        key: count
        for key, count in await db.execute(
            select(AlbumPhoto.album_id, func.count())
            .where(AlbumPhoto.album_id.in_(ids))
            .group_by(AlbumPhoto.album_id)
        )
    }
    chosen = [album.cover_photo_id for album in albums if album.cover_photo_id is not None]
    covers: dict[uuid.UUID, AlbumPhoto] = {}
    if chosen:
        for photo in await db.scalars(select(AlbumPhoto).where(AlbumPhoto.id.in_(chosen))):
            covers[photo.album_id] = photo
    rest = [album_id for album_id in ids if album_id not in covers and counts.get(album_id)]
    if rest:
        first = await db.scalars(
            select(AlbumPhoto)
            .where(AlbumPhoto.album_id.in_(rest))
            .order_by(AlbumPhoto.album_id, AlbumPhoto.position)
            .ext(distinct_on(AlbumPhoto.album_id))
        )
        for photo in first:
            covers[photo.album_id] = photo
    return covers, counts


async def list_albums(
    db: AsyncSession, *, offset: int, limit: int
) -> tuple[list[AlbumSummary], int]:
    """Albums by the day they're of, newest first; undated ones after, newest made first."""
    total = await db.scalar(select(func.count()).select_from(Album)) or 0
    albums = (
        await db.scalars(
            select(Album)
            .order_by(Album.taken_on.desc().nulls_last(), Album.created_at.desc(), Album.id.desc())
            .offset(offset)
            .limit(limit)
        )
    ).all()
    covers, counts = await _covers_and_counts(db, albums)
    return [
        _summary(album, covers.get(album.id), counts.get(album.id, 0)) for album in albums
    ], total


async def _read(db: AsyncSession, album: Album) -> AlbumRead:
    photos = (
        await db.scalars(
            select(AlbumPhoto)
            .where(AlbumPhoto.album_id == album.id)
            .order_by(AlbumPhoto.position, AlbumPhoto.id)
        )
    ).all()
    cover = next((photo for photo in photos if photo.id == album.cover_photo_id), None)
    if cover is None and photos:
        cover = photos[0]
    summary = _summary(album, cover, len(photos))
    return AlbumRead(
        **summary.model_dump(exclude={"cover"}),
        cover=summary.cover,
        photos=[AlbumPhotoRead.model_validate(photo) for photo in photos],
    )


async def get_album(db: AsyncSession, album_id: uuid.UUID) -> Album:
    """Raises `AlbumNotFound`."""
    album = await db.get(Album, album_id, populate_existing=True)
    if album is None:
        raise AlbumNotFound()
    return album


async def read_album(db: AsyncSession, album_id: uuid.UUID) -> AlbumRead:
    return await _read(db, await get_album(db, album_id))


async def read_album_by_slug(db: AsyncSession, slug: str) -> AlbumRead:
    """One album and its photos, by its slug. Raises `AlbumNotFound`."""
    album = await db.scalar(select(Album).where(Album.slug == slug))
    if album is None:
        raise AlbumNotFound()
    return await _read(db, album)


async def create_album(db: AsyncSession, creator: User, data: AlbumCreate) -> AlbumRead:
    """A new, empty album, its slug made from its title. Commits."""
    # Read once, before any rollback: a rollback expires every object in the session, and
    # reading `creator.id` after one would load it again outside the async context.
    creator_id = creator.id
    for _ in range(3):
        album = Album(
            slug=await _free_slug(db, data.title),
            title=data.title,
            place=data.place,
            taken_on=data.taken_on,
            description=data.description,
            created_by_id=creator_id,
        )
        db.add(album)
        try:
            await db.commit()
        except IntegrityError:
            # Another album took the same slug a moment ago: pick the next free one.
            await db.rollback()
            continue
        return await read_album(db, album.id)
    msg = "No free slug after three tries"
    raise RuntimeError(msg)


async def update_album(db: AsyncSession, album_id: uuid.UUID, data: AlbumUpdate) -> AlbumRead:
    """Change what was sent. Commits. Raises `AlbumNotFound`, `TitleNotNull` or
    `UnknownCover`."""
    album = await get_album(db, album_id)
    sent = data.model_fields_set
    if "title" in sent:
        if data.title is None:
            raise TitleNotNull()
        album.title = data.title
    if "place" in sent:
        album.place = data.place
    if "taken_on" in sent:
        album.taken_on = data.taken_on
    if "description" in sent:
        album.description = data.description
    if "cover_photo_id" in sent:
        if data.cover_photo_id is not None:
            owner = await db.scalar(
                select(AlbumPhoto.album_id).where(AlbumPhoto.id == data.cover_photo_id)
            )
            if owner != album.id:
                raise UnknownCover()
        album.cover_photo_id = data.cover_photo_id
    await db.commit()
    return await read_album(db, album_id)


async def delete_album(db: AsyncSession, album_id: uuid.UUID) -> list[str]:
    """Delete an album and its photos. Commits. Returns the photos' public IDs, for the
    caller to delete from Cloudinary in the background. Raises `AlbumNotFound`."""
    album = await get_album(db, album_id)
    public_ids = list(
        await db.scalars(select(AlbumPhoto.public_id).where(AlbumPhoto.album_id == album.id))
    )
    album.cover_photo_id = None
    await db.flush()
    await db.execute(delete(AlbumPhoto).where(AlbumPhoto.album_id == album.id))
    await db.execute(delete(Album).where(Album.id == album.id))
    await db.commit()
    db.expunge(album)
    return public_ids


async def add_photo(
    db: AsyncSession, media: MediaStore, album_id: uuid.UUID, data: bytes
) -> AlbumPhotoRead:
    """Upload a checked image (see `read_image`) to the end of an album. Commits. Raises
    `AlbumNotFound`, `AlbumFull` or `MediaUnavailable`. If it can't be saved after the
    upload, the uploaded file is deleted again rather than left behind."""
    album = await get_album(db, album_id)
    count, last = (
        await db.execute(
            select(func.count(), func.max(AlbumPhoto.position)).where(
                AlbumPhoto.album_id == album.id
            )
        )
    ).one()
    if count >= MAX_PHOTOS_PER_ALBUM:
        raise AlbumFull()
    uploaded = await media.upload_album_photo(data)
    photo = AlbumPhoto(
        album_id=album.id,
        position=(last or 0) + 1,
        public_id=uploaded.public_id,
        url=uploaded.url,
        width=uploaded.width,
        height=uploaded.height,
    )
    db.add(photo)
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        await media.delete_image(uploaded.public_id)
        raise
    return AlbumPhotoRead.model_validate(photo)


async def remove_photo(db: AsyncSession, album_id: uuid.UUID, photo_id: uuid.UUID) -> str:
    """Take a photo out of its album (and off the cover). Commits. Returns its public ID, for
    the caller to delete in the background. Raises `AlbumNotFound` or `PhotoNotFound`."""
    album = await get_album(db, album_id)
    photo = await db.scalar(
        select(AlbumPhoto).where(AlbumPhoto.id == photo_id, AlbumPhoto.album_id == album.id)
    )
    if photo is None:
        raise PhotoNotFound()
    if album.cover_photo_id == photo.id:
        album.cover_photo_id = None
        await db.flush()
    public_id = photo.public_id
    await db.delete(photo)
    await db.commit()
    return public_id
