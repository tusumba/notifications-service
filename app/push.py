import logging
from asyncio import to_thread
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from uuid import UUID

from firebase_admin import App, messaging
from firebase_admin.exceptions import (
    DeadlineExceededError,
    FirebaseError,
    InternalError,
    InvalidArgumentError,
    ResourceExhaustedError,
    UnavailableError,
)
from google.auth.exceptions import GoogleAuthError, RefreshError, TransportError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import DeviceToken, NotificationSettings

logger = logging.getLogger(__name__)
TEMPORARY_ERRORS = (
    DeadlineExceededError,
    InternalError,
    ResourceExhaustedError,
    UnavailableError,
    TransportError,
)


@dataclass(frozen=True)
class PushResult:
    accepted: int
    invalid: int
    failed: int
    retryable_device_ids: tuple[UUID, ...] = ()
    retry_after: timedelta = timedelta()


def retry_after_delay(error: FirebaseError) -> timedelta:
    response = error.http_response
    if response is None or not (value := response.headers.get("Retry-After")):
        return timedelta()
    try:
        if value.isascii() and value.isdecimal():
            return timedelta(seconds=min(int(value), 86400))
        retry_at = parsedate_to_datetime(value)
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
    except (ValueError, OverflowError):
        return timedelta()
    return max(timedelta(), retry_at - datetime.now(UTC))


async def send_push(
    sessions: async_sessionmaker[AsyncSession],
    firebase_app: App,
    user_id: UUID,
    *,
    title: str,
    body: str,
    data: dict[str, str] | None = None,
    device_ids: Sequence[UUID] | None = None,
) -> PushResult:
    disabled = (
        select(NotificationSettings.user_id)
        .where(
            NotificationSettings.user_id == user_id, NotificationSettings.push_enabled.is_(False)
        )
        .exists()
    )
    query = select(DeviceToken.id, DeviceToken.token).where(
        DeviceToken.user_id == user_id, ~disabled
    )
    if device_ids is not None:
        query = query.where(DeviceToken.id.in_(device_ids))
    async with sessions() as session:
        rows = await session.execute(query)
        devices = rows.all()

    accepted = failed = 0
    invalid: list[UUID] = []
    retryable: list[UUID] = []
    retry_after = timedelta()
    notification = messaging.Notification(title=title, body=body)
    for device_id, token in devices:
        message = messaging.Message(token=token, notification=notification, data=data)
        try:
            await to_thread(messaging.send, message, app=firebase_app)
        except messaging.UnregisteredError:
            invalid.append(device_id)
        except InvalidArgumentError as error:
            if str(error) == "The registration token is not a valid FCM registration token":
                invalid.append(device_id)
            else:
                failed += 1
                logger.warning("FCM rejected the message (invalid argument)")
        except (FirebaseError, GoogleAuthError, ValueError) as error:
            failed += 1
            if isinstance(error, TEMPORARY_ERRORS) or (
                isinstance(error, RefreshError) and error.retryable
            ):
                retryable.append(device_id)
                if isinstance(error, FirebaseError):
                    retry_after = max(retry_after, retry_after_delay(error))
            logger.warning("FCM send failed (%s)", type(error).__name__)
        else:
            accepted += 1

    if invalid:
        async with sessions.begin() as session:
            await session.execute(
                delete(DeviceToken).where(
                    DeviceToken.user_id == user_id, DeviceToken.id.in_(invalid)
                )
            )
    return PushResult(accepted, len(invalid), failed, tuple(retryable), retry_after)
