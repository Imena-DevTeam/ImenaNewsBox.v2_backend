"""HTTP routes: parse input, call the service, shape the response. No business logic here."""

from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends

from app.auth.dependencies import CurrentUser
from app.core.database.session import DbSession
from app.core.sanity import Sanity, get_sanity
from app.notifications import service
from app.notifications.schemas import NotificationsRead
from app.wishes import service as wishes_service

router = APIRouter(prefix="/notifications", tags=["notifications"])

SanityApi = Annotated[Sanity, Depends(get_sanity)]


@router.get("")
async def get_notifications(
    user: CurrentUser, db: DbSession, sanity: SanityApi
) -> NotificationsRead:
    """What happened in the family in the last 30 days that you didn't do yourself (new
    posts, documents and albums, and wishes to you), which of it is new since you last
    looked, and the birthdays of the coming week. Reading it marks nothing."""
    return await service.notifications_for(
        db, sanity, user, now=datetime.now(UTC), on=wishes_service.today()
    )


@router.post("/seen", status_code=HTTPStatus.NO_CONTENT)
async def mark_seen(user: CurrentUser, db: DbSession) -> None:
    """You've looked: everything so far is read."""
    await service.mark_seen(db, user)
