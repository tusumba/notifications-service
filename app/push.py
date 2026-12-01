import logging
from asyncio import to_thread
from dataclasses import dataclass
from uuid import UUID

from firebase_admin import App, messaging
from firebase_admin.exceptions import FirebaseError, InvalidArgumentError
from google.auth.exceptions import GoogleAuthError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import DeviceToken, NotificationSettings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PushResult:
    accepted: int
    invalid: int
    failed: int


async def send_push(
    sessions: async_sessionmaker[AsyncSession],
    firebase_app: App,
    user_id: UUID,
    *,
    title: str,
    body: str,
    data: dict[str, str] | None = None,
) -> PushResult:
    disabled = (
        select(NotificationSettings.user_id)
        .where(
            NotificationSettings.user_id == user_id, NotificationSettings.push_enabled.is_(False)
        )
        .exists()
    )
    async with sessions() as session:
        rows = await session.execute(
            select(DeviceToken.id, DeviceToken.token).where(
                DeviceToken.user_id == user_id, ~disabled
            )
        )
        devices = rows.all()

    accepted = failed = 0
    invalid: list[UUID] = []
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
    return PushResult(accepted=accepted, invalid=len(invalid), failed=failed)
