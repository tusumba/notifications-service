from datetime import UTC, datetime, time, timedelta

from sqlalchemy import DateTime, func, literal, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession
from tusumba_contracts import EventPublished

from app.models import DeviceToken, Notification, NotificationSettings
from app.reminders import ENDED_STATUSES, NOVOSIBIRSK


async def enqueue_publication(session: AsyncSession, event: EventPublished) -> None:
    expires_at = datetime.combine(event.date + timedelta(days=1), time.min, NOVOSIBIRSK)
    if expires_at <= datetime.now(UTC) or event.status in ENDED_STATUSES:
        return

    recipients = (
        select(DeviceToken.user_id)
        .outerjoin(NotificationSettings, NotificationSettings.user_id == DeviceToken.user_id)
        .where(DeviceToken.platform == "android", NotificationSettings.push_enabled.is_not(False))
        .distinct()
        .subquery()
    )
    payload = {
        "subject": "Новое мероприятие",
        "body": event.title,
        "data": {"event_id": str(event.event_id)},
    }
    await session.execute(
        insert(Notification).from_select(
            ["id", "user_id", "type", "payload", "expires_at"],
            select(
                func.gen_random_uuid(),
                recipients.c.user_id,
                literal(event.event_type),
                literal(payload, type_=JSONB),
                literal(expires_at, type_=DateTime(timezone=True)),
            ),
        )
    )
