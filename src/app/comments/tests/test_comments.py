from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient

from app.core.fakes import FakeSanity
from app.users.models import Role, User

MakeUser = Callable[..., Awaitable[User]]
LoginAs = Callable[[User], Awaitable[dict[str, str]]]
COMMENTS = "/api/v1/comments"
POST_ID = "010a6464-cff7-497d-a08a-fc0add31e85c"
OTHER_POST = "post-two"


def _posts(*ids: str) -> Callable[[str, dict[str, Any]], Any]:
    """A fake Sanity holding these published posts: answers the existence check."""

    def handler(groq: str, params: dict[str, Any]) -> Any:
        if groq.startswith("count(") and "_id == $id" in groq:
            return 1 if params.get("id") in ids else 0
        return None

    return handler


@pytest.fixture(autouse=True)
def published(fake_sanity: FakeSanity) -> None:
    fake_sanity.query_handler = _posts(POST_ID, OTHER_POST)


async def _comment(
    client: AsyncClient, headers: dict[str, str], body: str = "What a day.", post: str = POST_ID
) -> dict[str, Any]:
    response = await client.post(COMMENTS, json={"post_id": post, "body": body}, headers=headers)
    assert response.status_code == 201, response.text
    return dict(response.json())


# --- Writing ---


async def test_a_member_comments_on_a_post(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    author = await make_user(display_name="Rwema Jean")
    comment = await _comment(client, await login_as(author), body="  What a day.  ")

    assert comment["post_id"] == POST_ID
    assert comment["body"] == "What a day."
    assert comment["author"]["id"] == str(author.id)
    assert comment["author"]["display_name"] == "Rwema Jean"
    # Every member sees the author as members see each other: no email, no birth year.
    assert "email" not in comment["author"]


async def test_a_comment_on_a_post_that_is_gone_is_refused(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    response = await client.post(
        COMMENTS,
        json={"post_id": "no-such-post", "body": "Hello"},
        headers=await login_as(await make_user()),
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "post_not_found"


@pytest.mark.parametrize(
    "body",
    [
        {"post_id": POST_ID, "body": "   "},
        {"post_id": POST_ID, "body": "x" * 2001},
        {"post_id": "not an id", "body": "Hello"},
        {"post_id": POST_ID, "body": "Hello", "author_id": "someone-else"},
    ],
)
async def test_a_bad_comment_is_refused_before_sanity(
    client: AsyncClient,
    fake_sanity: FakeSanity,
    make_user: MakeUser,
    login_as: LoginAs,
    body: dict[str, str],
) -> None:
    response = await client.post(COMMENTS, json=body, headers=await login_as(await make_user()))

    assert response.status_code == 422
    assert fake_sanity.queries == []


async def test_commenting_needs_a_login(client: AsyncClient) -> None:
    response = await client.post(COMMENTS, json={"post_id": POST_ID, "body": "Hello"})
    assert response.status_code == 401


# --- Reading ---


async def test_a_posts_comments_read_oldest_first(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    first, second = await make_user(), await make_user()
    await _comment(client, await login_as(first), body="One")
    await _comment(client, await login_as(second), body="Two")
    await _comment(client, await login_as(first), body="Elsewhere", post=OTHER_POST)

    response = await client.get(
        COMMENTS, params={"post_id": POST_ID}, headers=await login_as(await make_user())
    )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert [comment["body"] for comment in body["items"]] == ["One", "Two"]


async def test_reading_comments_never_asks_sanity(
    client: AsyncClient, fake_sanity: FakeSanity, make_user: MakeUser, login_as: LoginAs
) -> None:
    response = await client.get(
        COMMENTS, params={"post_id": "gone"}, headers=await login_as(await make_user())
    )

    assert response.json()["items"] == []
    assert fake_sanity.queries == []


async def test_reading_comments_needs_a_post_and_a_login(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    assert (await client.get(COMMENTS, params={"post_id": POST_ID})).status_code == 401
    missing = await client.get(COMMENTS, headers=await login_as(await make_user()))
    assert missing.status_code == 422


async def test_a_deactivated_authors_comments_stay(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    gone = await make_user()
    await _comment(client, await login_as(gone), body="Still here")
    gone.deactivated_at = datetime.now(UTC)

    response = await client.get(
        COMMENTS, params={"post_id": POST_ID}, headers=await login_as(await make_user())
    )

    [comment] = response.json()["items"]
    assert comment["author"]["id"] == str(gone.id)


# --- Changing and removing ---


async def test_its_author_changes_a_comment(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    headers = await login_as(await make_user())
    comment = await _comment(client, headers)

    response = await client.patch(
        f"{COMMENTS}/{comment['id']}", json={"body": "Mended"}, headers=headers
    )

    assert response.status_code == 200
    assert response.json()["body"] == "Mended"


@pytest.mark.parametrize("role", [Role.MEMBER, Role.SOCIAL_MEDIA_MANAGER, Role.ADMIN])
async def test_nobody_else_changes_a_comment(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs, role: Role
) -> None:
    comment = await _comment(client, await login_as(await make_user()))

    response = await client.patch(
        f"{COMMENTS}/{comment['id']}",
        json={"body": "Not mine"},
        headers=await login_as(await make_user(role=role)),
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "not_owner"


async def test_its_author_removes_a_comment(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    headers = await login_as(await make_user())
    comment = await _comment(client, headers)

    response = await client.delete(f"{COMMENTS}/{comment['id']}", headers=headers)

    assert response.status_code == 204
    after = await client.get(COMMENTS, params={"post_id": POST_ID}, headers=headers)
    assert after.json()["total"] == 0


@pytest.mark.parametrize("role", [Role.SOCIAL_MEDIA_MANAGER, Role.ADMIN])
async def test_whoever_looks_after_the_blog_removes_any_comment(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs, role: Role
) -> None:
    comment = await _comment(client, await login_as(await make_user()))

    response = await client.delete(
        f"{COMMENTS}/{comment['id']}", headers=await login_as(await make_user(role=role))
    )

    assert response.status_code == 204


async def test_another_member_cannot_remove_a_comment(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    comment = await _comment(client, await login_as(await make_user()))

    response = await client.delete(
        f"{COMMENTS}/{comment['id']}", headers=await login_as(await make_user())
    )

    assert response.status_code == 403


async def test_an_unknown_comment_is_not_found(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    headers = await login_as(await make_user())
    missing = "0190a1b2-0000-7000-8000-000000000000"

    patched = await client.patch(f"{COMMENTS}/{missing}", json={"body": "x"}, headers=headers)
    deleted = await client.delete(f"{COMMENTS}/{missing}", headers=headers)

    assert patched.status_code == deleted.status_code == 404
    assert deleted.json()["error"]["code"] == "comment_not_found"
