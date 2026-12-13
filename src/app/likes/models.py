"""Likes on blog posts: one row per member who likes a post."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database.base import Base
from app.users.models import SANITY_ID_MAX_LENGTH


def _now() -> datetime:
    return datetime.now(UTC)


class PostLike(Base):
    __tablename__ = "post_likes"

    # The post's Sanity `_id`. The primary key is the pair, so a member likes a post once.
    post_id: Mapped[str] = mapped_column(String(SANITY_ID_MAX_LENGTH), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)

    def __repr__(self) -> str:
        return f"<PostLike {self.post_id} by {self.user_id}>"
