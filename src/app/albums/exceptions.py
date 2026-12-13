"""Exceptions raised by this feature."""

from app.albums.models import MAX_PHOTOS_PER_ALBUM
from app.core.exceptions import BadRequest, Conflict, NotFound


class AlbumNotFound(NotFound):
    code = "album_not_found"
    default_message = "That album doesn't exist."


class PhotoNotFound(NotFound):
    code = "photo_not_found"
    default_message = "That photo isn't in this album."


class UnknownCover(BadRequest):
    code = "unknown_cover"
    default_message = "The cover has to be one of the album's own photos."


class AlbumFull(Conflict):
    code = "album_full"
    default_message = f"An album holds at most {MAX_PHOTOS_PER_ALBUM} photos. Start another one."


class TitleNotNull(BadRequest):
    code = "title_required"
    default_message = "An album needs a title."
