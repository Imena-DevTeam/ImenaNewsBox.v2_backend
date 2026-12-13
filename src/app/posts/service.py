"""Business logic and data access.

Posts live in Sanity; there's no posts table. Reads go through one shared in-process cache,
keyed by query and never by user. The router checks the login before anything reaches it, and
every successful write (and the Sanity webhook) clears it. It only works because the free plan
runs a single instance.

Likes and comments live in Postgres, keyed by the post's Sanity ID. Their counts are added to
copies of the cached posts for each request (`with_reactions`), never cached themselves.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Final

from cachetools import TTLCache
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.comments.models import Comment
from app.core.media import detect_image_format
from app.core.sanity import Sanity
from app.likes.models import PostLike
from app.posts.exceptions import (
    PostNotFound,
    SlugTaken,
    UnknownAuthor,
    UnknownImage,
    UnsupportedPostImage,
)
from app.posts.schemas import (
    AuthorRead,
    PostAuthor,
    PostCreate,
    PostImage,
    PostImageUploaded,
    PostRead,
    PostSummary,
    PostUpdate,
)
from app.users import service as users_service
from app.users.exceptions import NotAWriter
from app.users.models import Role, User

CACHE_TTL_SECONDS: Final = 600
CACHE_MAX_ENTRIES: Final = 256

_cache: TTLCache[tuple[object, ...], Any] = TTLCache(
    maxsize=CACHE_MAX_ENTRIES, ttl=CACHE_TTL_SECONDS
)


def clear_cache() -> None:
    """Forget every cached read. Call after every successful write."""
    _cache.clear()


async def _cached_query(
    sanity: Sanity, key: tuple[object, ...], groq: str, params: dict[str, Any]
) -> Any:
    if key in _cache:
        return _cache[key]
    result = await sanity.query(groq, params)
    # "Not found" isn't cached, so made-up slugs can't push real posts out of the cache.
    if result is not None:
        _cache[key] = result
    return result


# --- GROQ ---

# Field names in our API, projected from Sanity's. `categories` holds a single string.
_SUMMARY = """
  "id": _id,
  title,
  "slug": slug.current,
  summary,
  "category": categories,
  "published_at": publishedAt,
  "image": image{
    "url": asset->url,
    "width": asset->metadata.dimensions.width,
    "height": asset->metadata.dimensions.height,
    hotspot,
    crop
  },
  "author": author->{"id": _id, name, "image_url": image.asset->url}
"""
# Only posts with a slug: posts are opened by slug, so one without could never be opened.
_LISTED = (
    '_type == "post" && defined(slug.current) && ($category == null || categories == $category)'
)


async def list_posts(
    sanity: Sanity, *, offset: int, limit: int, category: str | None = None
) -> tuple[list[PostSummary], int]:
    """Published posts, newest first."""
    # offset and limit are validated integers, so they can go straight into the slice.
    groq = (
        f"{{"
        f'"total": count(*[{_LISTED}]),'
        f'"items": *[{_LISTED}] | order(publishedAt desc, _id desc) '
        f"[{int(offset)}...{int(offset) + int(limit)}]{{{_SUMMARY}}}"
        f"}}"
    )
    result = await _cached_query(
        sanity, ("list", offset, limit, category), groq, {"category": category}
    )
    if not isinstance(result, dict):
        return [], 0
    items = [PostSummary.model_validate(item) for item in result.get("items") or []]
    return items, int(result.get("total") or 0)


async def post_exists(sanity: Sanity, post_id: str) -> bool:
    """Whether a published post with this Sanity ID can be opened (it has a slug). Not
    cached: it guards writes (a comment, a like), which must not land on a deleted post."""
    found = await sanity.query(
        'count(*[_type == "post" && _id == $id && defined(slug.current)])', {"id": post_id}
    )
    return bool(found)


# --- Likes and comments ---


async def with_reactions[P: PostSummary](
    db: AsyncSession, viewer: User, posts: Sequence[P]
) -> list[P]:
    """The posts with their like and comment counts and whether `viewer` likes them, read
    from Postgres. Applied to copies after the cache, which is shared by every member: one
    member's `liked_by_me` must never reach another."""
    ids = [post.id for post in posts]
    if not ids:
        return list(posts)
    likes = {
        key: count
        for key, count in await db.execute(
            select(PostLike.post_id, func.count())
            .where(PostLike.post_id.in_(ids))
            .group_by(PostLike.post_id)
        )
    }
    comments = {
        key: count
        for key, count in await db.execute(
            select(Comment.post_id, func.count())
            .where(Comment.post_id.in_(ids))
            .group_by(Comment.post_id)
        )
    }
    mine = set(
        await db.scalars(
            select(PostLike.post_id).where(PostLike.post_id.in_(ids), PostLike.user_id == viewer.id)
        )
    )
    return [
        post.model_copy(
            update={
                "like_count": likes.get(post.id, 0),
                "comment_count": comments.get(post.id, 0),
                "liked_by_me": post.id in mine,
            }
        )
        for post in posts
    ]


async def get_post(sanity: Sanity, slug: str) -> PostRead:
    """One published post by its slug. Raises `PostNotFound`."""
    groq = (
        f'*[_type == "post" && slug.current == $slug] | order(_updatedAt desc)[0]'
        f'{{{_SUMMARY}, body, "updated_at": _updatedAt}}'
    )
    result = await _cached_query(sanity, ("post", slug), groq, {"slug": slug})
    if not isinstance(result, dict):
        raise PostNotFound()
    return PostRead.model_validate(result)


# --- Authors ---

_AUTHORS = (
    '*[_type == "author"] | order(lower(name) asc, _id asc)'
    '{"id": _id, name, "image_url": image.asset->url}'
)


async def list_authors(db: AsyncSession, sanity: Sanity) -> list[AuthorRead]:
    """Every published Sanity author by name, with the user each is linked to. Not cached:
    only admins use it, to link authors."""
    authors = await sanity.query(_AUTHORS) or []
    ids = [author["id"] for author in authors]
    linked: dict[str | None, uuid.UUID] = {}
    if ids:
        rows = await db.execute(
            select(User.sanity_author_id, User.id).where(User.sanity_author_id.in_(ids))
        )
        linked = {author_id: user_id for author_id, user_id in rows}
    return [
        AuthorRead.model_validate({**author, "user_id": linked.get(author["id"])})
        for author in authors
    ]


async def link_author(
    db: AsyncSession, sanity: Sanity, user_id: uuid.UUID, author_id: str | None
) -> User:
    """Credit a user's posts to an existing, published Sanity author (None unlinks). Commits.

    Only social media managers and admins can be linked. Raises `UserNotFound`,
    `NotAWriter`, `UnknownAuthor` or `AuthorAlreadyLinked`.
    """
    user = await users_service.get_user(db, user_id, include_deactivated=True)
    if author_id is not None:
        if not user.role.at_least(Role.SOCIAL_MEDIA_MANAGER):
            raise NotAWriter()
        found = await sanity.query('count(*[_type == "author" && _id == $id])', {"id": author_id})
        if not found:
            raise UnknownAuthor()
    return await users_service.set_sanity_author(db, user, author_id)


# --- Images ---

_POST_IMAGE_TYPES: Final = {"jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


async def upload_image(sanity: Sanity, data: bytes) -> PostImageUploaded:
    """Store an image (already checked by `read_image`) in Sanity for a post to use.

    Nothing is cached or changed until a post uses it. An image no post ever uses stays in
    Sanity unused, like a lost Cloudinary delete.
    """
    content_type = _POST_IMAGE_TYPES.get(detect_image_format(data) or "")
    if content_type is None:
        raise UnsupportedPostImage()
    asset = await sanity.upload_image(data, content_type=content_type)
    return PostImageUploaded(asset_id=asset["_id"], url=asset["url"])


# --- Writing ---


async def _write_context(
    sanity: Sanity,
    *,
    post_id: str,
    slug: str | None = None,
    asset_id: str | None = None,
    author_id: str | None = None,
    with_post: bool = False,
) -> dict[str, Any]:
    """What a write needs to know, in one uncached query: whether the slug is free, the
    image asset, the author, and (for edits) the post as it is now. Only the parts asked for
    are queried, so no parameter is ever null."""
    parts: list[str] = []
    params: dict[str, Any] = {"id": post_id}
    if with_post:
        parts.append(
            f'"post": *[_type == "post" && _id == $id][0]'
            f'{{{_SUMMARY}, body, "updated_at": _updatedAt}}'
        )
    if slug is not None:
        parts.append(
            '"slug_taken": count(*[_type == "post" && slug.current == $slug && _id != $id]) > 0'
        )
        params["slug"] = slug
    if asset_id is not None:
        parts.append(
            '"asset": *[_type == "sanity.imageAsset" && _id == $asset][0]'
            '{url, "width": metadata.dimensions.width, "height": metadata.dimensions.height}'
        )
        params["asset"] = asset_id
    if author_id is not None:
        parts.append(
            '"author": *[_type == "author" && _id == $author][0]'
            '{"id": _id, name, "image_url": image.asset->url}'
        )
        params["author"] = author_id
    result = await sanity.query("{" + ", ".join(parts) + "}", params)
    return result if isinstance(result, dict) else {}


def _check_slug_and_image(context: dict[str, Any], *, slug: bool, image: bool) -> None:
    if slug and context.get("slug_taken"):
        raise SlugTaken()
    if image and not context.get("asset"):
        raise UnknownImage()


def _sanity_datetime(value: datetime) -> str:
    """Sanity's datetime format, as the Studio writes it: UTC with milliseconds."""
    utc = value.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def _image_field(asset_id: str) -> dict[str, Any]:
    return {"_type": "image", "asset": {"_type": "reference", "_ref": asset_id}}


def _updated_at(result: dict[str, Any], post_id: str) -> datetime | None:
    # The mutate API returns the saved documents; the fake doesn't.
    for item in result.get("results") or []:
        document = item.get("document") or {}
        if document.get("_id") == post_id and document.get("_updatedAt"):
            return datetime.fromisoformat(document["_updatedAt"])
    return None


def author_id_for(user: User) -> str:
    """The Sanity author a writer's posts are credited to: theirs if linked, otherwise one
    named after their user ID (created with their first post)."""
    return user.sanity_author_id or f"author-{user.id}"


async def create_post(db: AsyncSession, sanity: Sanity, writer: User, data: PostCreate) -> PostRead:
    """Publish a post credited to its writer. Clears the posts cache.

    One Sanity transaction makes sure the writer's author exists, gives it their current
    display name and creates the post, so a failure leaves nothing half-written. A writer
    who wasn't linked to an author is linked to the new one afterwards (`createIfNotExists`
    makes a retry safe if that step fails). Raises `SlugTaken` or `UnknownImage`.
    """
    assert data.slug is not None  # PostCreate fills it in from the title
    post_id = str(uuid.uuid4())
    author_id = author_id_for(writer)
    context = await _write_context(
        sanity, post_id=post_id, slug=data.slug, asset_id=data.image_asset_id, author_id=author_id
    )
    _check_slug_and_image(context, slug=True, image=True)

    published_at = data.published_at or datetime.now(UTC)
    body = [block.model_dump(exclude_none=True) for block in data.body]
    result = await sanity.mutate(
        [
            {
                "createIfNotExists": {
                    "_id": author_id,
                    "_type": "author",
                    "name": writer.display_name,
                }
            },
            {"patch": {"id": author_id, "set": {"name": writer.display_name}}},
            {
                "create": {
                    "_id": post_id,
                    "_type": "post",
                    "title": data.title,
                    "slug": {"_type": "slug", "current": data.slug},
                    "summary": data.summary,
                    "categories": data.category,
                    "publishedAt": _sanity_datetime(published_at),
                    "author": {"_type": "reference", "_ref": author_id},
                    "image": _image_field(data.image_asset_id),
                    "body": body,
                }
            },
        ]
    )
    clear_cache()
    if writer.sanity_author_id is None:
        await users_service.set_sanity_author(db, writer, author_id)

    author = context.get("author") or {}
    return PostRead(
        id=post_id,
        title=data.title,
        slug=data.slug,
        summary=data.summary,
        category=data.category,
        published_at=published_at,
        image=PostImage.model_validate(context["asset"]),
        author=PostAuthor(
            id=author_id, name=writer.display_name, image_url=author.get("image_url")
        ),
        body=body,
        updated_at=_updated_at(result, post_id),
    )


async def update_post(sanity: Sanity, post_id: str, changes: PostUpdate) -> PostRead:
    """Change a post's fields (any writer's post). The author stays the original writer.
    Clears the posts cache. Raises `PostNotFound`, `SlugTaken` or `UnknownImage`.

    Changes go to the published post. If someone also has an unpublished draft of it open
    in the Studio, publishing that draft there would overwrite these changes.
    """
    sent = changes.model_fields_set
    context = await _write_context(
        sanity,
        post_id=post_id,
        slug=changes.slug if "slug" in sent else None,
        asset_id=changes.image_asset_id if "image_asset_id" in sent else None,
        with_post=True,
    )
    if not context.get("post"):
        raise PostNotFound()
    _check_slug_and_image(context, slug="slug" in sent, image="image_asset_id" in sent)
    current = PostRead.model_validate(context["post"])

    sanity_fields: dict[str, Any] = {}
    read_fields: dict[str, Any] = {}
    if changes.title is not None:
        sanity_fields["title"] = read_fields["title"] = changes.title
    if changes.slug is not None:
        sanity_fields["slug"] = {"_type": "slug", "current": changes.slug}
        read_fields["slug"] = changes.slug
    if changes.summary is not None:
        sanity_fields["summary"] = read_fields["summary"] = changes.summary
    if changes.category is not None:
        sanity_fields["categories"] = read_fields["category"] = changes.category
    if changes.published_at is not None:
        sanity_fields["publishedAt"] = _sanity_datetime(changes.published_at)
        read_fields["published_at"] = changes.published_at
    if changes.image_asset_id is not None:
        sanity_fields["image"] = _image_field(changes.image_asset_id)
        read_fields["image"] = PostImage.model_validate(context["asset"])
    if changes.body is not None:
        body = [block.model_dump(exclude_none=True) for block in changes.body]
        sanity_fields["body"] = read_fields["body"] = body
    if not sanity_fields:
        return current

    result = await sanity.mutate([{"patch": {"id": post_id, "set": sanity_fields}}])
    clear_cache()
    read_fields["updated_at"] = _updated_at(result, post_id) or current.updated_at
    return current.model_copy(update=read_fields)


async def delete_post(db: AsyncSession, sanity: Sanity, post_id: str) -> None:
    """Delete a published post (any writer's), with its comments and likes. Clears the posts
    cache. Commits. Raises `PostNotFound`.

    Its image stays in Sanity unused. An unpublished Studio draft of it, if one exists, stays
    a draft (our tokens only see published posts), and publishing it would bring it back.
    A post deleted in the Studio leaves its comments and likes behind: nothing shows them,
    since they're only ever read beside the post.
    """
    if not await sanity.query('count(*[_type == "post" && _id == $id])', {"id": post_id}):
        raise PostNotFound()
    await sanity.mutate([{"delete": {"id": post_id}}])
    clear_cache()
    await db.execute(delete(Comment).where(Comment.post_id == post_id))
    await db.execute(delete(PostLike).where(PostLike.post_id == post_id))
    await db.commit()
