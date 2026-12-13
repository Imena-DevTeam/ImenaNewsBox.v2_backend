"""Pydantic request/response models (DTOs)."""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.comments.models import COMMENT_MAX_LENGTH
from app.core.pagination import PageParams
from app.users.models import SANITY_ID_MAX_LENGTH
from app.users.schemas import SANITY_ID_PATTERN, UserPublicRead

CommentBody = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=COMMENT_MAX_LENGTH)
]
PostId = Annotated[
    str,
    StringConstraints(pattern=SANITY_ID_PATTERN, min_length=1, max_length=SANITY_ID_MAX_LENGTH),
]


class CommentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    post_id: PostId = Field(description="The post's Sanity ID (`id` in the posts API).")
    body: CommentBody


class CommentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: CommentBody


class CommentRead(BaseModel):
    """A comment and its author as every member sees them."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    post_id: str
    author: UserPublicRead
    body: str
    created_at: datetime
    updated_at: datetime


class CommentListParams(PageParams):
    post_id: PostId = Field(description="The post's Sanity ID: its comments, oldest first.")
