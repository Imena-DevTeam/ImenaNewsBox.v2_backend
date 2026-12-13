"""Comments on blog posts.

Posts live in Sanity and comments in Postgres, keyed by the post's Sanity ID. A new comment
is only accepted for a post that exists; reading a post's comments doesn't ask Sanity (GETs
have no side effects, and a post that's gone simply has none to show).
"""

import uuid
from collections.abc import Sequence

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.auth.exceptions import NotOwner
from app.comments.exceptions import CommentNotFound
from app.comments.models import Comment
from app.comments.schemas import CommentCreate, CommentUpdate
from app.core.sanity import Sanity
from app.posts import service as posts_service
from app.posts.exceptions import PostNotFound
from app.users.models import Role, User


def _with_author(statement: Select[Comment]) -> Select[Comment]:
    # `CommentRead` shows the author with their sub-family and promotion.
    return statement.options(
        selectinload(Comment.author).selectinload(User.sub_family),
        selectinload(Comment.author).selectinload(User.promotion),
    ).execution_options(populate_existing=True)


async def get_comment(db: AsyncSession, comment_id: uuid.UUID) -> Comment:
    """One comment with its author. Raises `CommentNotFound`."""
    comment = await db.scalar(_with_author(select(Comment).where(Comment.id == comment_id)))
    if comment is None:
        raise CommentNotFound()
    return comment


async def list_comments(
    db: AsyncSession, post_id: str, *, offset: int, limit: int
) -> tuple[Sequence[Comment], int]:
    """A post's comments, oldest first: a conversation reads from the top."""
    total = (
        await db.scalar(select(func.count()).select_from(Comment).where(Comment.post_id == post_id))
        or 0
    )
    comments = await db.scalars(
        _with_author(
            select(Comment)
            .where(Comment.post_id == post_id)
            .order_by(Comment.created_at, Comment.id)
            .offset(offset)
            .limit(limit)
        )
    )
    return comments.all(), total


async def add_comment(
    db: AsyncSession, sanity: Sanity, author: User, data: CommentCreate
) -> Comment:
    """Comment on a published post. Commits. Raises `PostNotFound`."""
    if not await posts_service.post_exists(sanity, data.post_id):
        raise PostNotFound()
    comment = Comment(post_id=data.post_id, author_id=author.id, body=data.body)
    db.add(comment)
    await db.commit()
    return await get_comment(db, comment.id)


async def update_comment(
    db: AsyncSession, actor: User, comment_id: uuid.UUID, data: CommentUpdate
) -> Comment:
    """Change a comment's words. Only its author can: nobody puts words in somebody else's
    mouth, admins included. Commits. Raises `CommentNotFound` or `NotOwner`."""
    comment = await get_comment(db, comment_id)
    if comment.author_id != actor.id:
        raise NotOwner()
    comment.body = data.body
    await db.commit()
    return await get_comment(db, comment_id)


def may_remove(actor: User, comment: Comment) -> bool:
    """Its author, and anyone who looks after the blog (social media managers and admins):
    somebody has to be able to take an unkind comment down."""
    return comment.author_id == actor.id or actor.role.at_least(Role.SOCIAL_MEDIA_MANAGER)


async def delete_comment(db: AsyncSession, actor: User, comment_id: uuid.UUID) -> None:
    """Delete a comment. Commits. Raises `CommentNotFound` or `NotOwner`."""
    comment = await get_comment(db, comment_id)
    if not may_remove(actor, comment):
        raise NotOwner()
    await db.delete(comment)
    await db.commit()
