"""HTTP routes: parse input, call the service, shape the response. No business logic here."""

import uuid
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.auth.dependencies import CurrentUser
from app.comments import service
from app.comments.schemas import CommentCreate, CommentListParams, CommentRead, CommentUpdate
from app.core.database.session import DbSession
from app.core.pagination import Page
from app.core.sanity import Sanity, get_sanity

router = APIRouter(prefix="/comments", tags=["comments"])

SanityApi = Annotated[Sanity, Depends(get_sanity)]


@router.get("")
async def list_comments(
    user: CurrentUser, db: DbSession, params: Annotated[CommentListParams, Query()]
) -> Page[CommentRead]:
    """A post's comments (`post_id`: its Sanity ID), oldest first."""
    comments, total = await service.list_comments(
        db, params.post_id, offset=params.offset, limit=params.limit
    )
    items = [CommentRead.model_validate(comment) for comment in comments]
    return Page.build(items, params=params, total=total)


@router.post("", status_code=HTTPStatus.CREATED)
async def add_comment(
    body: CommentCreate, user: CurrentUser, db: DbSession, sanity: SanityApi
) -> CommentRead:
    """Comment on a published post, as yourself."""
    return CommentRead.model_validate(await service.add_comment(db, sanity, user, body))


@router.patch("/{comment_id}")
async def update_comment(
    comment_id: uuid.UUID, body: CommentUpdate, user: CurrentUser, db: DbSession
) -> CommentRead:
    """Change the words of a comment you wrote. Only its author can, not admins."""
    return CommentRead.model_validate(await service.update_comment(db, user, comment_id, body))


@router.delete("/{comment_id}", status_code=HTTPStatus.NO_CONTENT)
async def delete_comment(comment_id: uuid.UUID, user: CurrentUser, db: DbSession) -> None:
    """Delete a comment you wrote. Social media managers and admins can delete any."""
    await service.delete_comment(db, user, comment_id)
