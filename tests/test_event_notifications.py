from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta
from uuid import UUID, uuid4

import firebase_admin
import httpx
import pytest
from firebase_admin import App, messaging
from firebase_admin.exceptions import UnavailableError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tusumba_contracts import (
    EventInvitationSent,
    EventPublished,
    EventUpdated,
    FriendRequested,
    RegistrationChanged,
    TicketPurchased,
)
from tusumba_contracts.types import Money

from app.broker import enqueue_notification
from app.delivery import deliver_next
from app.events_client import EventsClient
from app.models import DeviceToken, Notification, NotificationSettings, Reminder
from app.reminders import NOVOSIBIRSK, deliver_due_reminder


@pytest.fixture
def firebase_app() -> Iterator[App]:
    app = firebase_admin.initialize_app(name="event-notifications-tests")
    try:
        yield app
    finally:
        firebase_admin.delete_app(app)


@pytest.fixture
def sessions(session: AsyncSession) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(
        bind=session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False
    )


@pytest.fixture
def pushes(monkeypatch: pytest.MonkeyPatch) -> list[messaging.Message]:
    sent: list[messaging.Message] = []

    def fake_send(message: messaging.Message, *, app: App) -> str:
        sent.append(message)
        return "message-id"

    monkeypatch.setattr(messaging, "send", fake_send)
    return sent


async def add_device(session: AsyncSession, user_id: UUID) -> str:
    value = str(uuid4())
    session.add(DeviceToken(user_id=user_id, platform="android", token=value))
    return value


@pytest.mark.parametrize("push_enabled", [True, False])
@pytest.mark.filterwarnings("ignore:^Message.token is deprecated:DeprecationWarning:app.push")
async def test_social_notifications_are_sent_once_to_the_recipient(
    sessions: async_sessionmaker[AsyncSession],
    firebase_app: App,
    pushes: list[messaging.Message],
    push_enabled: bool,
) -> None:
    sender_id, recipient_id = uuid4(), uuid4()
    async with sessions.begin() as session:
        await add_device(session, sender_id)
        recipient_device = await add_device(session, recipient_id)
        session.add(
            NotificationSettings(
                user_id=recipient_id, push_enabled=push_enabled, email_enabled=True
            )
        )

    request = FriendRequested(
        friend_request_id=uuid4(), from_user_id=sender_id, to_user_id=recipient_id
    )
    invitation = EventInvitationSent(
        invitation_id=uuid4(),
        event_id=uuid4(),
        from_user_id=sender_id,
        to_user_id=recipient_id,
    )
    async with httpx.AsyncClient() as http:
        events = EventsClient("http://events", client=http)
        for event in (request, invitation):
            message = event.envelope().model_dump(mode="json")
            await enqueue_notification(sessions, events, message)
            await enqueue_notification(sessions, events, message)

    while await deliver_next(sessions, firebase_app, None):
        pass

    async with sessions() as session:
        notifications = (await session.scalars(select(Notification))).all()
    assert len(notifications) == 2
    assert all(notification.user_id == recipient_id for notification in notifications)
    assert {notification.status for notification in notifications} == {
        "sent" if push_enabled else "skipped"
    }
    if push_enabled:
        assert len(pushes) == 2
        assert {push.token for push in pushes} == {recipient_device}
        assert {push.data["type"]: push.data for push in pushes} == {
            "FriendRequested": {
                "type": "FriendRequested",
                "friend_request_id": str(request.friend_request_id),
            },
            "EventInvitationSent": {
                "type": "EventInvitationSent",
                "event_id": str(invitation.event_id),
                "invitation_id": str(invitation.invitation_id),
            },
        }
    else:
        assert not pushes


@pytest.mark.filterwarnings("ignore:^Message.token is deprecated:DeprecationWarning:app.push")
async def test_publication_fans_out_once_and_respects_push_settings(
    sessions: async_sessionmaker[AsyncSession], firebase_app: App, pushes: list[messaging.Message]
) -> None:
    enabled, disabled, disabled_after_queue = uuid4(), uuid4(), uuid4()
    async with sessions.begin() as session:
        expected_tokens = {await add_device(session, enabled), await add_device(session, enabled)}
        await add_device(session, disabled)
        await add_device(session, disabled_after_queue)
        session.add(NotificationSettings(user_id=disabled, push_enabled=False, email_enabled=True))

    event = EventPublished(
        event_id=uuid4(),
        current_version_id=uuid4(),
        title="Лекция",
        date=datetime.now(NOVOSIBIRSK).date() + timedelta(days=1),
        place_address="НГУ",
        is_free=True,
        status="confirmed",
        created_by_user_id=uuid4(),
    )
    async with httpx.AsyncClient() as http:
        events = EventsClient("http://events", client=http)
        message = event.envelope().model_dump(mode="json")
        await enqueue_notification(sessions, events, message)
        await enqueue_notification(sessions, events, message)

    async with sessions.begin() as session:
        assert set(await session.scalars(select(Notification.user_id))) == {
            enabled,
            disabled_after_queue,
        }
        session.add(
            NotificationSettings(
                user_id=disabled_after_queue, push_enabled=False, email_enabled=True
            )
        )
    while await deliver_next(sessions, firebase_app, None):
        pass

    assert {push.token for push in pushes} == expected_tokens
    assert len(pushes) == len(expected_tokens)
    assert all(
        push.data == {"type": "EventPublished", "event_id": str(event.event_id)} for push in pushes
    )


@pytest.mark.filterwarnings("ignore:^Message.token is deprecated:DeprecationWarning:app.push")
async def test_reminders_move_cancel_and_send_only_to_enabled_devices(
    sessions: async_sessionmaker[AsyncSession], firebase_app: App, pushes: list[messaging.Message]
) -> None:
    enabled, disabled, cancelled = uuid4(), uuid4(), uuid4()
    event_id = uuid4()
    now = datetime.now(UTC)
    event_date = now.astimezone(NOVOSIBIRSK).date() + timedelta(days=3)
    event_data = {
        "id": str(event_id),
        "title": "Лекция",
        "date": event_date.isoformat(),
        "status": "confirmed",
    }

    def get_event(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/internal/events/{event_id}"
        return httpx.Response(200, json=event_data)

    async with sessions.begin() as session:
        allowed_token = await add_device(session, enabled)
        await add_device(session, disabled)
        await add_device(session, cancelled)
        session.add(NotificationSettings(user_id=disabled, push_enabled=False, email_enabled=True))

    async with httpx.AsyncClient(
        base_url="http://events", transport=httpx.MockTransport(get_event)
    ) as http:
        events = EventsClient("http://events", client=http)
        registration = RegistrationChanged(
            registration_id=uuid4(),
            event_id=event_id,
            user_id=cancelled,
            action="created",
            status="going",
            source="free_signup",
        )
        await enqueue_notification(
            sessions, events, registration.envelope(occurred_at=now).model_dump(mode="json")
        )
        cancelled_registration = registration.model_copy(
            update={"action": "deleted", "status": None}
        )
        await enqueue_notification(
            sessions,
            events,
            cancelled_registration.envelope(occurred_at=now + timedelta(seconds=1)).model_dump(
                mode="json"
            ),
        )
        await enqueue_notification(
            sessions, events, registration.envelope(occurred_at=now).model_dump(mode="json")
        )

        for user_id in (enabled, disabled):
            purchase = TicketPurchased(
                purchase_id=uuid4(),
                event_id=event_id,
                user_id=user_id,
                ticket_ids=[uuid4()],
                quantity=1,
                total=Money(amount=100),
                purchased_at=now,
            )
            purchase_message = purchase.envelope().model_dump(mode="json")
            await enqueue_notification(sessions, events, purchase_message)
            await enqueue_notification(sessions, events, purchase_message)

        original_due = datetime.combine(event_date - timedelta(days=1), time(18), NOVOSIBIRSK)
        new_date = event_date + timedelta(days=1)
        event_data["date"] = new_date.isoformat()
        edited = EventUpdated(
            event_id=event_id,
            current_version_id=uuid4(),
            title="Лекция",
            date=new_date,
            place_address="НГУ",
            is_free=False,
            status="confirmed",
            edited_by=uuid4(),
            changed_fields=["date"],
        )
        await enqueue_notification(sessions, events, edited.envelope().model_dump(mode="json"))

        assert not await deliver_due_reminder(sessions, events, firebase_app, now=original_due)
        new_due = original_due + timedelta(days=1)
        assert not await deliver_due_reminder(
            sessions, events, firebase_app, now=new_due - timedelta(seconds=1)
        )
        while await deliver_due_reminder(sessions, events, firebase_app, now=new_due):
            pass

    assert len(pushes) == 1 and pushes[0].token == allowed_token
    assert pushes[0].data == {"type": "EventReminder", "event_id": str(event_id)}
    async with sessions() as session:
        rows = (await session.scalars(select(Reminder))).all()
    assert len(rows) == 3
    assert {row.user_id: row.sent_at for row in rows} == {
        enabled: new_due,
        disabled: None,
        cancelled: None,
    }


async def test_due_reminder_is_discarded_after_event_day_starts(
    sessions: async_sessionmaker[AsyncSession], firebase_app: App, pushes: list[messaging.Message]
) -> None:
    event_id, user_id = uuid4(), uuid4()
    event_day = datetime.now(NOVOSIBIRSK).date()
    scheduled = datetime.combine(event_day - timedelta(days=1), time(18), NOVOSIBIRSK)
    async with sessions.begin() as session:
        await add_device(session, user_id)
        session.add(
            Reminder(user_id=user_id, event_id=event_id, registered=True, remind_at=scheduled)
        )

    def get_event(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": str(event_id),
                "title": "Лекция",
                "date": event_day.isoformat(),
                "status": "confirmed",
            },
        )

    async with httpx.AsyncClient(
        base_url="http://events", transport=httpx.MockTransport(get_event)
    ) as http:
        events = EventsClient("http://events", client=http)
        now = datetime.combine(event_day, time.min, NOVOSIBIRSK)
        assert await deliver_due_reminder(sessions, events, firebase_app, now=now)
        assert not await deliver_due_reminder(sessions, events, firebase_app, now=now)
    assert not pushes


@pytest.mark.parametrize("recovers_in_time", [True, False])
@pytest.mark.filterwarnings("ignore:^Message.token is deprecated:DeprecationWarning:app.push")
async def test_reminder_retries_only_the_temporarily_unavailable_device(
    sessions: async_sessionmaker[AsyncSession],
    firebase_app: App,
    monkeypatch: pytest.MonkeyPatch,
    recovers_in_time: bool,
) -> None:
    event_id, user_id = uuid4(), uuid4()
    event_day = datetime.now(NOVOSIBIRSK).date() + timedelta(days=2)
    scheduled = datetime.combine(event_day - timedelta(days=1), time(18), NOVOSIBIRSK)
    async with sessions.begin() as session:
        working = await add_device(session, user_id)
        unavailable = await add_device(session, user_id)
        session.add(
            Reminder(user_id=user_id, event_id=event_id, registered=True, remind_at=scheduled)
        )

    attempted: list[str] = []

    def fake_send(message: messaging.Message, *, app: App) -> str:
        assert isinstance(message.token, str)
        attempted.append(message.token)
        if message.token == unavailable and attempted.count(unavailable) == 1:
            response = httpx.Response(503, headers={"Retry-After": "120"})
            raise UnavailableError("Temporary FCM outage", http_response=response)
        return "message-id"

    def get_event(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": str(event_id),
                "title": "Лекция",
                "date": event_day.isoformat(),
                "status": "confirmed",
            },
        )

    monkeypatch.setattr(messaging, "send", fake_send)
    async with httpx.AsyncClient(
        base_url="http://events", transport=httpx.MockTransport(get_event)
    ) as http:
        events = EventsClient("http://events", client=http)
        assert await deliver_due_reminder(sessions, events, firebase_app, now=scheduled)
        retry_at = scheduled + timedelta(minutes=2)
        async with sessions() as session:
            pending = (await session.scalars(select(Reminder))).one()
        assert pending.handled_at is None and pending.retry_at == retry_at
        assert not await deliver_due_reminder(
            sessions, events, firebase_app, now=retry_at - timedelta(seconds=1)
        )

        next_poll = (
            retry_at if recovers_in_time else datetime.combine(event_day, time.min, NOVOSIBIRSK)
        )
        assert await deliver_due_reminder(sessions, events, firebase_app, now=next_poll)
        assert not await deliver_due_reminder(sessions, events, firebase_app, now=next_poll)

    assert attempted.count(working) == 1
    assert attempted.count(unavailable) == (2 if recovers_in_time else 1)
    async with sessions() as session:
        completed = (await session.scalars(select(Reminder))).one()
    assert completed.handled_at == next_poll
    assert completed.sent_at == scheduled
