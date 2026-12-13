"""Comments on blog posts. Posts live in Sanity, so a comment points at the post's Sanity ID."""

import uuid
from typing import Final

from sqlalchemy import ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database.base import Base, TimestampMixin
from app.users.models import SANITY_ID_MAX_LENGTH, User

COMMENT_MAX_LENGTH: Final = 2000


class Comment(TimestampMixin, Base):
    __tablename__ = "comments"
    __table_args__ = (
        # A post's comments are read oldest first.
        Index("ix_comments_post_id_created_at", "post_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    # The post's Sanity `_id`, which never changes (its slug can).
    post_id: Mapped[str] = mapped_column(String(SANITY_ID_MAX_LENGTH))
    # Users are never deleted, so a comment always has its author. A deactivated author's
    # comments are kept under their name, like their wishes.
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    body: Mapped[str] = mapped_column(String(COMMENT_MAX_LENGTH))

    author: Mapped[User] = relationship(lazy="raise")

    def __repr__(self) -> str:
        # No body: it's personal.
        return f"<Comment {self.id} on {self.post_id} by {self.author_id}>"
