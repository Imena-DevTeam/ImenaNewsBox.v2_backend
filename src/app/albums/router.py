"""HTTP routes: parse input, call the service, shape the response. No business logic here.

An album is read by its slug and changed by its ID, like posts: the slug is the link, the ID
never changes. Deleted photos leave Cloudinary in the background.
"""

import uuid
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Path, Query, UploadFile

from app.albums import service
from app.albums.models import SLUG_MAX_LENGTH
from app.albums.schemas import (
    AlbumCreate,
    AlbumListParams,
    AlbumPhotoRead,
    AlbumRead,
    AlbumSummary,
    AlbumUpdate,
)
from app.auth.dependencies import CurrentUser, SocialMediaManagerUser
from app.core.database.session import DbSession
from app.core.media import MediaStore, get_media_store, read_image
from app.core.pagination import Page

router = APIRouter(prefix="/albums", tags=["albums"])

Media = Annotated[MediaStore, Depends(get_media_store)]
Slug = Annotated[str, Path(min_length=1, max_length=SLUG_MAX_LENGTH)]


@router.get("")
async def list_albums(
    user: CurrentUser, db: DbSession, params: Annotated[AlbumListParams, Query()]
) -> Page[AlbumSummary]:
    """Albums by the day they're of, newest first; undated ones after. Each with its cover
    and how many photos it holds, but not the photos themselves."""
    items, total = await service.list_albums(db, offset=params.offset, limit=params.limit)
    return Page.build(items, params=params, total=total)


@router.post("", status_code=HTTPStatus.CREATED)
async def create_album(
    body: AlbumCreate, writer: SocialMediaManagerUser, db: DbSession
) -> AlbumRead:
    """Social media managers and admins: a new, empty album. Its slug is made from the
    title and never changes."""
    return await service.create_album(db, writer, body)


@router.get("/{slug}")
async def get_album(slug: Slug, user: CurrentUser, db: DbSession) -> AlbumRead:
    """One album and its photos, in the order they were added, by its slug."""
    return await service.read_album_by_slug(db, slug)


@router.patch("/{album_id}")
async def update_album(
    album_id: uuid.UUID, body: AlbumUpdate, writer: SocialMediaManagerUser, db: DbSession
) -> AlbumRead:
    """Social media managers and admins: change any album; send only what changes."""
    return await service.update_album(db, album_id, body)


@router.delete("/{album_id}", status_code=HTTPStatus.NO_CONTENT)
async def delete_album(
    album_id: uuid.UUID,
    writer: SocialMediaManagerUser,
    db: DbSession,
    media: Media,
    background: BackgroundTasks,
) -> None:
    """Social media managers and admins: delete an album and every photo in it."""
    for public_id in await service.delete_album(db, album_id):
        background.add_task(media.delete_image, public_id)


@router.post("/{album_id}/photos", status_code=HTTPStatus.CREATED)
async def add_photo(
    album_id: uuid.UUID,
    image: UploadFile,
    writer: SocialMediaManagerUser,
    db: DbSession,
    media: Media,
) -> AlbumPhotoRead:
    """Social media managers and admins: add one photo to the end of an album (multipart
    field `image`: JPEG, PNG, WebP or HEIC, at most 5 MB). It's stored as a JPEG of at most
    2048px a side; the answer says the size it was stored at."""
    return await service.add_photo(db, media, album_id, await read_image(image))


@router.delete("/{album_id}/photos/{photo_id}", status_code=HTTPStatus.NO_CONTENT)
async def remove_photo(
    album_id: uuid.UUID,
    photo_id: uuid.UUID,
    writer: SocialMediaManagerUser,
    db: DbSession,
    media: Media,
    background: BackgroundTasks,
) -> None:
    """Social media managers and admins: take a photo out of an album. If it was the cover,
    the album's first photo is its cover again."""
    background.add_task(media.delete_image, await service.remove_photo(db, album_id, photo_id))
