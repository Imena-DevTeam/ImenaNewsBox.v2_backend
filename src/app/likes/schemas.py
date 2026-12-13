"""Pydantic request/response models (DTOs)."""

from pydantic import BaseModel


class LikeState(BaseModel):
    """A post's likes after liking or unliking it."""

    like_count: int
    liked_by_me: bool
