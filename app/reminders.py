from datetime import UTC, datetime, time, timedelta, timezone

from firebase_admin import App
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tusumba_contracts import EventUpdated, RegistrationChanged, TicketPurchased

from app.events_client import EventInfo, EventsClient, EventsUnavailable
from app.models import Reminder
from app.push import send_push

NOVOSIBIRSK = timezone(timedelta(hours=7), "Asia/Novosibirsk")
ENDED_STATUSES = {"held", "not_held"}


def reminder_time(event: EventInfo | None, now: datetime) -> datetime | None:
    if (
        event is None
        or event.status in ENDED_STATUSES
        or event.date <= now.astimezone(NOVOSIBIRSK).date()
    ):
        return None
    return datetime.combine(event.date - timedelta(days=1), time(18), NOVOSIBIRSK)


async def update_reminders(
    session: AsyncSession,
    events: EventsClient,
    event: EventUpdated | RegistrationChanged | TicketPurchased,
    occurred_at: datetime,
) -> None:
    if isinstance(event, EventUpdated) and not {"date", "status"}.intersection(
        event.changed_fields
    ):
        return

    # Одновременная смена даты и регистрация должны читать дату по очереди.
    lock_id = int.from_bytes(event.event_id.bytes[:8], byteorder="big", signed=True)
    await session.execute(select(func.pg_advisory_xact_lock(lock_id)))
    pending = Reminder.handled_at.is_(None)
    if isinstance(event, EventUpdated):
        current = await events.get_event(event.event_id)
        await session.execute(
            update(Reminder)
            .where(
                Reminder.event_id == event.event_id,
                pending,
                or_(Reminder.registered, Reminder.has_ticket),
            )
            .values(remind_at=reminder_time(current, datetime.now(UTC)))
        )
        return

    pair = (Reminder.user_id == event.user_id, Reminder.event_id == event.event_id)
    await session.execute(
        insert(Reminder)
        .values(user_id=event.user_id, event_id=event.event_id)
        .on_conflict_do_nothing(index_elements=[Reminder.user_id, Reminder.event_id])
    )
    reminder = (await session.scalars(select(Reminder).where(*pair).with_for_update())).one()
    if isinstance(event, RegistrationChanged):
        if (
            reminder.registration_changed_at is not None
            and occurred_at <= reminder.registration_changed_at
        ):
            return
        reminder.registration_changed_at = occurred_at
        reminder.registered = event.action != "deleted"
    else:
        reminder.has_ticket = True

    if reminder.handled_at is not None:
        return
    if reminder.registered or reminder.has_ticket:
        current = await events.get_event(event.event_id)
        reminder.remind_at = reminder_time(current, datetime.now(UTC))
    else:
        reminder.remind_at = None


async def deliver_due_reminder(
    sessions: async_sessionmaker[AsyncSession],
    events: EventsClient,
    firebase_app: App,
    *,
    now: datetime,
) -> bool:
    async with sessions.begin() as session:
        reminder = await session.scalar(
            select(Reminder)
            .where(
                Reminder.remind_at <= now,
                Reminder.handled_at.is_(None),
                or_(Reminder.retry_at.is_(None), Reminder.retry_at <= now),
            )
            .order_by(Reminder.remind_at, Reminder.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if reminder is None:
            return False
        try:
            current = await events.get_event(reminder.event_id)
        except EventsUnavailable:
            reminder.retry_at = now + timedelta(minutes=1)
            return True

        due = reminder_time(current, now)
        if due is not None and due > now:
            reminder.remind_at = due
            return True

        if current is not None and due is not None:
            result = await send_push(
                sessions,
                firebase_app,
                reminder.user_id,
                title="Напоминание о мероприятии",
                body=current.title,
                data={"type": "EventReminder", "event_id": str(reminder.event_id)},
                device_ids=reminder.retry_device_ids,
            )
            if result.accepted and reminder.sent_at is None:
                reminder.sent_at = now
            if result.retryable_device_ids:
                backoff = timedelta(minutes=min(2 ** min(reminder.retry_count, 5), 30))
                cutoff = datetime.combine(current.date, time.min, NOVOSIBIRSK)
                failed_at = max(now, datetime.now(UTC))
                delay = min(max(backoff, result.retry_after), max(timedelta(), cutoff - failed_at))
                reminder.retry_at = failed_at + delay
                reminder.retry_count += 1
                reminder.retry_device_ids = list(result.retryable_device_ids)
                return True

        reminder.remind_at = None
        reminder.retry_at = None
        reminder.retry_device_ids = None
        reminder.handled_at = now
    return True
