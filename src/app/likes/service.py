"""Likes on blog posts. Liking and unliking are idempotent: doing either twice is not an
error, so a double tap or two tabs never show the member a refusal."""

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.sanity import Sanity
from app.likes.models import PostLike
from app.posts import service as posts_service
from app.posts.exceptions import PostNotFound
from app.users.models import User


async def like_count(db: AsyncSession, post_id: str) -> int:
    return (
        await db.scalar(
            select(func.count()).select_from(PostLike).where(PostLike.post_id == post_id)
        )
        or 0
    )


async def like(db: AsyncSession, sanity: Sanity, user: User, post_id: str) -> int:
    """Like a published post. Commits. Returns its like count. Raises `PostNotFound`."""
    if not await posts_service.post_exists(sanity, post_id):
        raise PostNotFound()
    await db.execute(
        insert(PostLike)
        .values(post_id=post_id, user_id=user.id)
        .on_conflict_do_nothing(index_elements=[PostLike.post_id, PostLike.user_id])
    )
    await db.commit()
    return await like_count(db, post_id)


async def unlike(db: AsyncSession, user: User, post_id: str) -> int:
    """Take a like back, if there was one. Commits. Returns the post's like count."""
    await db.execute(
        delete(PostLike).where(PostLike.post_id == post_id, PostLike.user_id == user.id)
    )
    await db.commit()
    return await like_count(db, post_id)
