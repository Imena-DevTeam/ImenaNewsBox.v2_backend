import uuid
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.albums.models import Album, AlbumPhoto
from app.core.fakes import FakeSanity
from app.posts import service as posts_service
from app.resources.models import Resource, ResourceCategory
from app.users.models import Role, User
from app.wishes.models import Wish
from app.wishes.service import today
from app.wishes.tests.helpers import birthday_in

MakeUser = Callable[..., Awaitable[User]]
LoginAs = Callable[[User], Awaitable[dict[str, str]]]
NOTIFICATIONS = "/api/v1/notifications"


def _ago(**delta: float) -> datetime:
    return datetime.now(UTC) - timedelta(**delta)


def _post(**fields: Any) -> dict[str, Any]:
    return {
        "id": "post-1",
        "title": "A visit to Ikuzwe",
        "slug": "visit-to-ikuzwe",
        "published_at": _ago(hours=5).isoformat(),
        "author": {"id": "author-amata", "name": "Amata", "image_url": None},
        **fields,
    }


@pytest.fixture(autouse=True)
def blog(fake_sanity: FakeSanity) -> Iterator[None]:
    posts_service.clear_cache()
    fake_sanity.query_handler = lambda groq, params: {"total": 0, "items": []}
    yield
    posts_service.clear_cache()


def _serve(fake_sanity: FakeSanity, *posts: dict[str, Any]) -> None:
    fake_sanity.query_handler = lambda groq, params: {"total": len(posts), "items": list(posts)}


async def _resource(db: AsyncSession, by: User, at: datetime, title: str = "Minutes") -> Resource:
    resource = Resource(
        title=title,
        category=ResourceCategory.DOCUMENTS,
        file_name="minutes.pdf",
        file_size=1000,
        file_public_id=f"test/{uuid.uuid4().hex}",
        uploaded_by_id=by.id,
        created_at=at,
    )
    db.add(resource)
    await db.flush()
    return resource


async def _album(
    db: AsyncSession, by: User, at: datetime, title: str = "Fete", *, photos: int = 1
) -> Album:
    album = Album(
        slug=f"album-{uuid.uuid4().hex[:8]}", title=title, created_by_id=by.id, created_at=at
    )
    db.add(album)
    await db.flush()
    for position in range(photos):
        db.add(
            AlbumPhoto(
                album_id=album.id,
                position=position + 1,
                public_id=f"test/{uuid.uuid4().hex}",
                url="https://media.test/photo.jpg",
                width=800,
                height=600,
            )
        )
    await db.flush()
    return album


async def _wish(db: AsyncSession, sender: User, recipient: User, at: datetime) -> Wish:
    wish = Wish(
        sender_id=sender.id,
        recipient_id=recipient.id,
        year=today().year,
        message="Happy birthday",
        created_at=at,
    )
    db.add(wish)
    await db.flush()
    return wish


async def test_nothing_yet(client: AsyncClient, make_user: MakeUser, login_as: LoginAs) -> None:
    response = await client.get(NOTIFICATIONS, headers=await login_as(await make_user()))

    assert response.status_code == 200
    assert response.json() == {"items": [], "unread": 0, "seen_at": None, "birthdays": []}


async def test_what_others_did_this_month_newest_first(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_sanity: FakeSanity,
    make_user: MakeUser,
    login_as: LoginAs,
) -> None:
    me, other = await make_user(), await make_user(display_name="Rwema Jean")
    _serve(fake_sanity, _post())
    resource = await _resource(db_session, other, _ago(hours=1))
    album = await _album(db_session, other, _ago(hours=2), title="Fete 2025")
    wish = await _wish(db_session, other, me, _ago(hours=3))

    body = (await client.get(NOTIFICATIONS, headers=await login_as(me))).json()

    assert [(item["kind"], item["id"]) for item in body["items"]] == [
        ("resource", str(resource.id)),
        ("album", str(album.id)),
        ("wish", str(wish.id)),
        ("post", "post-1"),
    ]
    by_kind = {item["kind"]: item for item in body["items"]}
    assert by_kind["album"]["slug"] == album.slug
    assert by_kind["wish"]["actor"] == "Rwema Jean"
    assert (by_kind["post"]["slug"], by_kind["post"]["actor"]) == ("visit-to-ikuzwe", "Amata")
    assert body["unread"] == 4
    assert all(item["unread"] for item in body["items"])


async def test_never_your_own_doing_nor_what_is_older_than_a_month(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_sanity: FakeSanity,
    make_user: MakeUser,
    login_as: LoginAs,
) -> None:
    me = await make_user(role=Role.SOCIAL_MEDIA_MANAGER, sanity_author_id="author-me")
    other, third = await make_user(), await make_user()
    _serve(fake_sanity, _post(author={"id": "author-me", "name": "Me", "image_url": None}))
    await _resource(db_session, me, _ago(hours=1))
    await _album(db_session, me, _ago(hours=1))
    await _wish(db_session, other, third, _ago(hours=1))
    await _resource(db_session, other, _ago(days=31))

    body = (await client.get(NOTIFICATIONS, headers=await login_as(me))).json()

    assert body["items"] == []


async def test_an_empty_album_and_a_post_dated_ahead_are_not_news_yet(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_sanity: FakeSanity,
    make_user: MakeUser,
    login_as: LoginAs,
) -> None:
    me, other = await make_user(), await make_user()
    ahead = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    _serve(fake_sanity, _post(id="later", published_at=ahead))
    await _album(db_session, other, _ago(hours=1), photos=0)
    headers = await login_as(me)

    body = (await client.get(NOTIFICATIONS, headers=headers)).json()
    assert body["items"] == []

    # And looking then leaves nothing stuck as unread.
    await client.post(f"{NOTIFICATIONS}/seen", headers=headers)
    assert (await client.get(NOTIFICATIONS, headers=headers)).json()["unread"] == 0


async def test_looking_marks_everything_so_far_as_read(
    client: AsyncClient,
    db_session: AsyncSession,
    make_user: MakeUser,
    login_as: LoginAs,
) -> None:
    me, other = await make_user(), await make_user()
    headers = await login_as(me)
    await _resource(db_session, other, _ago(hours=1))

    first = (await client.get(NOTIFICATIONS, headers=headers)).json()
    again = (await client.get(NOTIFICATIONS, headers=headers)).json()
    assert first["unread"] == again["unread"] == 1  # reading changes nothing

    assert (await client.post(f"{NOTIFICATIONS}/seen", headers=headers)).status_code == 204
    seen = (await client.get(NOTIFICATIONS, headers=headers)).json()
    assert seen["unread"] == 0
    assert seen["seen_at"] is not None
    assert seen["items"][0]["unread"] is False

    await _resource(db_session, other, datetime.now(UTC) + timedelta(seconds=1), title="Newer")
    later = (await client.get(NOTIFICATIONS, headers=headers)).json()
    assert later["unread"] == 1
    assert later["items"][0]["title"] == "Newer"


async def test_the_blog_being_down_leaves_out_only_the_posts(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_sanity: FakeSanity,
    make_user: MakeUser,
    login_as: LoginAs,
) -> None:
    me, other = await make_user(), await make_user()
    await _resource(db_session, other, _ago(hours=1))
    fake_sanity.unavailable = True

    response = await client.get(NOTIFICATIONS, headers=await login_as(me))

    assert response.status_code == 200
    assert [item["kind"] for item in response.json()["items"]] == ["resource"]


async def test_the_coming_weeks_birthdays_but_not_yours(
    client: AsyncClient, make_user: MakeUser, login_as: LoginAs
) -> None:
    me = await make_user(birthday=birthday_in(1))
    soon = await make_user(birthday=birthday_in(3))
    await make_user(birthday=birthday_in(20))

    body = (await client.get(NOTIFICATIONS, headers=await login_as(me))).json()

    assert [item["member"]["id"] for item in body["birthdays"]] == [str(soon.id)]
    assert body["birthdays"][0]["days_until"] == 3
    assert body["unread"] == 0


async def test_notifications_need_a_login(client: AsyncClient) -> None:
    assert (await client.get(NOTIFICATIONS)).status_code == 401
    assert (await client.post(f"{NOTIFICATIONS}/seen")).status_code == 401
