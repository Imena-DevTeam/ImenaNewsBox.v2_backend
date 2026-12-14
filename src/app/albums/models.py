"""Photo albums and their photographs. The photos themselves are public images on Cloudinary;
these rows hold where each one is and the size it was stored at."""

import uuid
from datetime import date
from typing import Final

from sqlalchemy import ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database.base import Base, TimestampMixin

TITLE_MAX_LENGTH: Final = 200
SLUG_MAX_LENGTH: Final = 200
PLACE_MAX_LENGTH: Final = 200
DESCRIPTION_MAX_LENGTH: Final = 2000
URL_MAX_LENGTH: Final = 1024
# More than an afternoon's photographs, and few enough that an album still opens quickly.
MAX_PHOTOS_PER_ALBUM: Final = 500


class Album(TimestampMixin, Base):
    __tablename__ = "albums"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    # Made from the title when the album is created, and kept when it's renamed, so a link to
    # it keeps working.
    slug: Mapped[str] = mapped_column(String(SLUG_MAX_LENGTH), unique=True)
    title: Mapped[str] = mapped_column(String(TITLE_MAX_LENGTH))
    place: Mapped[str | None] = mapped_column(String(PLACE_MAX_LENGTH))
    # The day it's of, when known. Albums are listed by it, newest first.
    taken_on: Mapped[date | None]
    description: Mapped[str | None] = mapped_column(String(DESCRIPTION_MAX_LENGTH))
    # The card's photo. Empty means its first photo. Created after `album_photos` exists, so
    # the two tables can refer to each other.
    cover_photo_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "album_photos.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_albums_cover_photo_id_album_photos",
        )
    )
    # Who made it. Users are never deleted, so this always points somewhere.
    created_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))

    photos: Mapped[list[AlbumPhoto]] = relationship(
        foreign_keys="AlbumPhoto.album_id",
        order_by="AlbumPhoto.position",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
    )

    def __repr__(self) -> str:
        return f"<Album {self.id} {self.slug}>"


class AlbumPhoto(TimestampMixin, Base):
    __tablename__ = "album_photos"
    __table_args__ = (Index("ix_album_photos_album_id_position", "album_id", "position"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    album_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("albums.id", ondelete="CASCADE"))
    # Its order in the album: the order it was added in.
    position: Mapped[int]
    public_id: Mapped[str] = mapped_column(String(255), unique=True)
    url: Mapped[str] = mapped_column(String(URL_MAX_LENGTH))
    width: Mapped[int]
    height: Mapped[int]

    def __repr__(self) -> str:
        return f"<AlbumPhoto {self.id} in {self.album_id}>"
