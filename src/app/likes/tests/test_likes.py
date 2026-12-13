from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest
from httpx import AsyncClient

from app.core.fakes import FakeSanity
from app.posts import service as posts_service
from app.users.models import Role, User

MakeUser = Callable[..., Awaitable[User]]
LoginAs = Callable[[User], Awaitable[dict[str, str]]]
POSTS = "/api/v1/posts"
COMMENTS = "/api/v1/comments"
POST_ID = "010a6464-cff7-497d-a08a-fc0add31e85c"
POST: dict[str, Any] = {
    "id": POST_ID,
    "title": "A visit to our very own Ikuzwe",
    "slug": "visit-to-ikuzwe",
    "summary": "A visit",
    "category": "Enjoyment",
    "published_at": "2025-09-16T09:44:00.000Z",
    "image": None,
    "author": None,
}
LIKE = f"{POSTS}/{POST_ID}/like"


def _blog(*, published: bool = True) -> Callable[[str, dict[str, Any]], Any]:
    """A fake Sanity with one post: answers the list, the slug, and the existence checks."""

    def handler(groq: str, params: dict[str, Any]) -> Any:
        if groq.startswith("count("):
            return 1 if published and params.get("id") == POST_ID else 0
        if "slug.current == $slug" in groq:
            return {**POST, "body": [], "updated_at": "2025-10-18T09:44:13Z"} if published else None
        return {"total": 1, "items": [POST]} if published else {"total": 0, "items": []}

    return handler


@pytest.fixture(autouse=True)
def blog(fake_sanity: FakeSanity) -> Iterator[None]:
    posts_service.clear_cache()
    fake_sanity.query_handler = _blog()
    yield
    posts_service.clear_cache()


# --- Liking ---


async def test_a_member_likes_a_post_once(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    headers = await login_as(await make_user())

    first = await client.put(LIKE, headers=headers)
    again = await client.put(LIKE, headers=headers)

    assert first.status_code == again.status_code == 200
    assert again.json() == {"like_count": 1, "liked_by_me": True}


async def test_a_like_is_taken_back_and_unliking_twice_changes_nothing(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    headers = await login_as(await make_user())
    other = await login_as(await make_user())
    await client.put(LIKE, headers=headers)
    await client.put(LIKE, headers=other)

    first = await client.delete(LIKE, headers=headers)
    again = await client.delete(LIKE, headers=headers)

    assert first.status_code == again.status_code == 200
    assert again.json() == {"like_count": 1, "liked_by_me": False}


async def test_a_post_that_is_gone_cannot_be_liked(
    client: AsyncClient, fake_sanity: FakeSanity, make_user: MakeUser, login_as: LoginAs
) -> None:
    fake_sanity.query_handler = _blog(published=False)

    response = await client.put(LIKE, headers=await login_as(await make_user()))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "post_not_found"


async def test_liking_needs_a_login_and_a_post_id(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    assert (await client.put(LIKE)).status_code == 401
    assert (await client.delete(LIKE)).status_code == 401
    bad = await client.put(f"{POSTS}/not%20an%20id/like", headers=await login_as(await make_user()))
    assert bad.status_code == 422


# --- The counts on the posts ---


async def test_the_list_and_the_post_carry_counts_and_your_own_like(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    fan, other = await login_as(await make_user()), await login_as(await make_user())
    await client.put(LIKE, headers=fan)
    for body in ("One", "Two"):
        await client.post(COMMENTS, json={"post_id": POST_ID, "body": body}, headers=other)

    [listed] = (await client.get(POSTS, headers=fan)).json()["items"]
    opened = (await client.get(f"{POSTS}/visit-to-ikuzwe", headers=fan)).json()

    for post in (listed, opened):
        assert (post["like_count"], post["comment_count"], post["liked_by_me"]) == (1, 2, True)


async def test_one_members_like_never_reaches_another_through_the_cache(
    client: AsyncClient, fake_sanity: FakeSanity, make_user: MakeUser, login_as: LoginAs
) -> None:
    fan, other = await login_as(await make_user()), await login_as(await make_user())
    await client.put(LIKE, headers=fan)

    assert (await client.get(POSTS, headers=fan)).json()["items"][0]["liked_by_me"] is True
    [seen] = (await client.get(POSTS, headers=other)).json()["items"]

    assert seen["liked_by_me"] is False
    assert seen["like_count"] == 1
    # The second read came from the shared cache, and still told the two members apart.
    lists = [groq for groq, _ in fake_sanity.queries if '"items"' in groq]
    assert len(lists) == 1


async def test_a_post_with_nothing_yet(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    [post] = (await client.get(POSTS, headers=await login_as(await make_user()))).json()["items"]

    assert (post["like_count"], post["comment_count"], post["liked_by_me"]) == (0, 0, False)


# --- Deleting the post ---


async def test_deleting_a_post_deletes_its_comments_and_likes(
    client: AsyncClient,
    fake_sanity: FakeSanity,
    make_user: MakeUser,
    login_as: LoginAs,
) -> None:
    member = await login_as(await make_user())
    await client.put(LIKE, headers=member)
    await client.post(COMMENTS, json={"post_id": POST_ID, "body": "Hi"}, headers=member)

    writer = await login_as(await make_user(role=Role.SOCIAL_MEDIA_MANAGER))
    assert (await client.delete(f"{POSTS}/{POST_ID}", headers=writer)).status_code == 204

    comments = await client.get(COMMENTS, params={"post_id": POST_ID}, headers=member)
    assert comments.json()["total"] == 0
    unliked = await client.delete(LIKE, headers=member)
    assert unliked.json()["like_count"] == 0
