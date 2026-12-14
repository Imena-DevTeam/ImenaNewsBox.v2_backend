from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from httpx import AsyncClient

from app.albums import service
from app.core.fakes import FakeMediaStore
from app.users.models import Role, User

MakeUser = Callable[..., Awaitable[User]]
LoginAs = Callable[[User], Awaitable[dict[str, str]]]
ALBUMS = "/api/v1/albums"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


@pytest.fixture
async def writer(make_user: MakeUser, login_as: LoginAs) -> dict[str, str]:
    return await login_as(await make_user(role=Role.SOCIAL_MEDIA_MANAGER))


@pytest.fixture
async def member(make_user: MakeUser, login_as: LoginAs) -> dict[str, str]:
    return await login_as(await make_user())


async def _album(client: AsyncClient, headers: dict[str, str], **fields: Any) -> dict[str, Any]:
    response = await client.post(ALBUMS, json={"title": "Fête à Kigali", **fields}, headers=headers)
    assert response.status_code == 201, response.text
    return dict(response.json())


async def _photo(client: AsyncClient, headers: dict[str, str], album_id: str) -> dict[str, Any]:
    response = await client.post(
        f"{ALBUMS}/{album_id}/photos",
        files={"image": ("photo.jpg", JPEG, "image/jpeg")},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


# --- Making one ---


async def test_a_writer_makes_an_album_with_a_slug_from_its_title(
    client: AsyncClient, writer: dict[str, str]
) -> None:
    album = await _album(client, writer, place="Kigali", taken_on="2025-12-20")
    again = await _album(client, writer)

    assert album["slug"] == "fete-a-kigali"
    assert again["slug"] == "fete-a-kigali-2"
    assert (album["place"], album["taken_on"]) == ("Kigali", "2025-12-20")
    assert (album["photo_count"], album["cover"], album["photos"]) == (0, None, [])


async def test_two_albums_made_at_once_with_one_title_both_get_made(
    client: AsyncClient, writer: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slug is checked, then saved: another request can take it in between. That
    second save fails, is rolled back, and tries the next free slug."""
    first = await _album(client, writer)
    real_free_slug = service._free_slug
    calls = 0

    async def taken_on_the_first_try(db: Any, title: str) -> str:
        nonlocal calls
        calls += 1
        # As if the slug were still free when it was checked.
        return first["slug"] if calls == 1 else await real_free_slug(db, title)

    monkeypatch.setattr(service, "_free_slug", taken_on_the_first_try)

    response = await client.post(ALBUMS, json={"title": "Fête à Kigali"}, headers=writer)

    assert response.status_code == 201, response.text
    assert response.json()["slug"] == "fete-a-kigali-2"
    assert calls == 2


async def test_a_title_with_no_letters_still_gets_a_slug(
    client: AsyncClient, writer: dict[str, str]
) -> None:
    assert (await _album(client, writer, title="!!!"))["slug"] == "album"


@pytest.mark.parametrize(
    "body", [{"title": "  "}, {"title": "x" * 201}, {"title": "A", "slug": "mine"}, {}]
)
async def test_a_bad_album_is_refused(
    client: AsyncClient, writer: dict[str, str], body: dict[str, str]
) -> None:
    assert (await client.post(ALBUMS, json=body, headers=writer)).status_code == 422


async def test_members_cannot_make_albums(client: AsyncClient, member: dict[str, str]) -> None:
    assert (await client.post(ALBUMS, json={"title": "Mine"}, headers=member)).status_code == 403
    assert (await client.post(ALBUMS, json={"title": "Mine"})).status_code == 401


# --- Reading ---


async def test_members_read_albums_newest_first_with_their_covers(
    client: AsyncClient, writer: dict[str, str], member: dict[str, str]
) -> None:
    old = await _album(client, writer, title="Old", taken_on="2024-01-01")
    new = await _album(client, writer, title="New", taken_on="2025-06-01")
    undated = await _album(client, writer, title="Undated")
    first = await _photo(client, writer, new["id"])
    await _photo(client, writer, new["id"])

    response = await client.get(ALBUMS, headers=member)

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert [album["id"] for album in body["items"]] == [new["id"], old["id"], undated["id"]]
    listed = body["items"][0]
    assert listed["photo_count"] == 2
    assert listed["cover"]["id"] == first["id"]
    assert "photos" not in listed


async def test_one_album_opens_by_its_slug_with_its_photos_in_order(
    client: AsyncClient, writer: dict[str, str], member: dict[str, str]
) -> None:
    album = await _album(client, writer)
    added = [(await _photo(client, writer, album["id"]))["id"] for _ in range(3)]

    response = await client.get(f"{ALBUMS}/{album['slug']}", headers=member)

    assert response.status_code == 200
    photos = response.json()["photos"]
    assert [photo["id"] for photo in photos] == added
    assert (photos[0]["width"], photos[0]["height"]) == (800, 600)


async def test_an_unknown_album_is_not_found(client: AsyncClient, member: dict[str, str]) -> None:
    response = await client.get(f"{ALBUMS}/no-such-album", headers=member)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "album_not_found"


async def test_reading_albums_needs_a_login(client: AsyncClient) -> None:
    assert (await client.get(ALBUMS)).status_code == 401
    assert (await client.get(f"{ALBUMS}/any")).status_code == 401


# --- Photos ---


async def test_a_photo_that_is_not_an_image_is_refused_before_cloudinary(
    client: AsyncClient, writer: dict[str, str], fake_media: FakeMediaStore
) -> None:
    album = await _album(client, writer)

    response = await client.post(
        f"{ALBUMS}/{album['id']}/photos",
        files={"image": ("a.jpg", b"<script>", "image/jpeg")},
        headers=writer,
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unsupported_image"
    assert fake_media.uploads == {}


async def test_a_failed_upload_saves_nothing(
    client: AsyncClient, writer: dict[str, str], fake_media: FakeMediaStore
) -> None:
    album = await _album(client, writer)
    fake_media.fail_uploads = True

    response = await client.post(
        f"{ALBUMS}/{album['id']}/photos",
        files={"image": ("a.jpg", JPEG, "image/jpeg")},
        headers=writer,
    )

    assert response.status_code == 502
    opened = await client.get(f"{ALBUMS}/{album['slug']}", headers=writer)
    assert opened.json()["photo_count"] == 0


async def test_members_cannot_add_photos(
    client: AsyncClient, writer: dict[str, str], member: dict[str, str]
) -> None:
    album = await _album(client, writer)

    response = await client.post(
        f"{ALBUMS}/{album['id']}/photos",
        files={"image": ("a.jpg", JPEG, "image/jpeg")},
        headers=member,
    )

    assert response.status_code == 403


async def test_a_photo_for_an_album_that_is_gone_is_refused(
    client: AsyncClient, writer: dict[str, str]
) -> None:
    response = await client.post(
        f"{ALBUMS}/0190a1b2-0000-7000-8000-000000000000/photos",
        files={"image": ("a.jpg", JPEG, "image/jpeg")},
        headers=writer,
    )

    assert response.status_code == 404


async def test_a_full_album_takes_no_more(
    client: AsyncClient, writer: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_PHOTOS_PER_ALBUM", 1)
    album = await _album(client, writer)
    await _photo(client, writer, album["id"])

    response = await client.post(
        f"{ALBUMS}/{album['id']}/photos",
        files={"image": ("a.jpg", JPEG, "image/jpeg")},
        headers=writer,
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "album_full"


async def test_removing_a_photo_deletes_its_file_and_its_cover_falls_back(
    client: AsyncClient, writer: dict[str, str], fake_media: FakeMediaStore
) -> None:
    album = await _album(client, writer)
    first = await _photo(client, writer, album["id"])
    second = await _photo(client, writer, album["id"])
    await client.patch(
        f"{ALBUMS}/{album['id']}", json={"cover_photo_id": second["id"]}, headers=writer
    )

    response = await client.delete(f"{ALBUMS}/{album['id']}/photos/{second['id']}", headers=writer)

    assert response.status_code == 204
    opened = (await client.get(f"{ALBUMS}/{album['slug']}", headers=writer)).json()
    assert opened["photo_count"] == 1
    assert opened["cover"]["id"] == first["id"]
    assert fake_media.deleted == ["test/album-photos/2"]


async def test_a_photo_from_another_album_is_not_found(
    client: AsyncClient, writer: dict[str, str]
) -> None:
    one, two = await _album(client, writer), await _album(client, writer)
    photo = await _photo(client, writer, one["id"])

    response = await client.delete(f"{ALBUMS}/{two['id']}/photos/{photo['id']}", headers=writer)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "photo_not_found"


# --- Changing and deleting ---


async def test_renaming_keeps_the_slug_and_null_clears(
    client: AsyncClient, writer: dict[str, str]
) -> None:
    album = await _album(client, writer, place="Kigali")

    response = await client.patch(
        f"{ALBUMS}/{album['id']}", json={"title": "Fete 2025", "place": None}, headers=writer
    )

    assert response.status_code == 200
    changed = response.json()
    assert (changed["title"], changed["slug"], changed["place"]) == (
        "Fete 2025",
        "fete-a-kigali",
        None,
    )


async def test_a_title_cannot_be_cleared(client: AsyncClient, writer: dict[str, str]) -> None:
    album = await _album(client, writer)

    response = await client.patch(f"{ALBUMS}/{album['id']}", json={"title": None}, headers=writer)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "title_required"


async def test_the_cover_is_one_of_its_own_photos(
    client: AsyncClient, writer: dict[str, str]
) -> None:
    one, two = await _album(client, writer), await _album(client, writer)
    elsewhere = await _photo(client, writer, two["id"])

    response = await client.patch(
        f"{ALBUMS}/{one['id']}", json={"cover_photo_id": elsewhere["id"]}, headers=writer
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unknown_cover"


async def test_deleting_an_album_deletes_its_photos(
    client: AsyncClient, writer: dict[str, str], fake_media: FakeMediaStore
) -> None:
    album = await _album(client, writer)
    photo = await _photo(client, writer, album["id"])
    await client.patch(
        f"{ALBUMS}/{album['id']}", json={"cover_photo_id": photo["id"]}, headers=writer
    )

    response = await client.delete(f"{ALBUMS}/{album['id']}", headers=writer)

    assert response.status_code == 204
    assert (await client.get(f"{ALBUMS}/{album['slug']}", headers=writer)).status_code == 404
    assert fake_media.deleted == ["test/album-photos/1"]


async def test_members_cannot_change_or_delete_albums(
    client: AsyncClient, writer: dict[str, str], member: dict[str, str]
) -> None:
    album = await _album(client, writer)

    patched = await client.patch(f"{ALBUMS}/{album['id']}", json={"title": "x"}, headers=member)
    deleted = await client.delete(f"{ALBUMS}/{album['id']}", headers=member)

    assert patched.status_code == deleted.status_code == 403


async def test_changing_an_unknown_album_is_not_found(
    client: AsyncClient, writer: dict[str, str]
) -> None:
    missing = "0190a1b2-0000-7000-8000-000000000000"

    patched = await client.patch(f"{ALBUMS}/{missing}", json={"title": "x"}, headers=writer)
    deleted = await client.delete(f"{ALBUMS}/{missing}", headers=writer)

    assert patched.status_code == deleted.status_code == 404


def test_slugs_are_plain_words() -> None:
    assert service.slugify("Fête à Kigali, 2025!") == "fete-a-kigali-2025"
    assert service.slugify("  ") == "album"
    assert len(service.slugify("word " * 100)) <= 192
