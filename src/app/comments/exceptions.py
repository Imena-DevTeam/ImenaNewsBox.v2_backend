"""Exceptions raised by this feature."""

from app.core.exceptions import NotFound


class CommentNotFound(NotFound):
    code = "comment_not_found"
    default_message = "That comment doesn't exist."
