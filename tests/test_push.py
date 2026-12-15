import logging
from collections.abc import Iterator
from uuid import uuid4

import firebase_admin
import pytest
from firebase_admin import App, messaging
from firebase_admin.exceptions import InvalidArgumentError, UnavailableError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import DeviceToken, NotificationSettings
from app.push import PushResult, send_push


@pytest.fixture
def firebase_app() -> Iterator[App]:
    app = firebase_admin.initialize_app(name="push-tests")
    try:
        yield app
    finally:
        firebase_admin.delete_app(app)


@pytest.fixture
def sessions(session: AsyncSession) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(
        bind=session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False
    )


async def test_disabled_push_does_not_contact_fcm(
    sessions: async_sessionmaker[AsyncSession], firebase_app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = uuid4()
    device_token = str(uuid4())
    async with sessions.begin() as session:
        session.add_all(
            [
                NotificationSettings(user_id=user_id, push_enabled=False, email_enabled=True),
                DeviceToken(user_id=user_id, platform="android", token=device_token),
            ]
        )

    def unexpected_send(*args: object, **kwargs: object) -> str:
        pytest.fail("FCM was called despite push being disabled")

    monkeypatch.setattr(messaging, "send", unexpected_send)
    result = await send_push(sessions, firebase_app, user_id, title="Tusumba", body="Test")

    assert result == PushResult(accepted=0, invalid=0, failed=0)


@pytest.mark.filterwarnings("ignore:^Message.token is deprecated:DeprecationWarning:app.push")
async def test_send_continues_and_removes_only_invalid_tokens(
    sessions: async_sessionmaker[AsyncSession],
    firebase_app: App,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user_id = uuid4()
    other_token = str(uuid4())
    device_offline = str(uuid4())
    tokens = {
        "working-device",
        "unregistered-device",
        "invalid-device",
        "rejected-device",
        device_offline,
    }
    async with sessions.begin() as session:
        session.add_all(DeviceToken(user_id=user_id, platform="android", token=t) for t in tokens)
        session.add(DeviceToken(user_id=uuid4(), platform="android", token=other_token))

    attempted: set[str] = set()

    def fake_send(message: messaging.Message, *, app: App) -> str:
        assert app is firebase_app
        token = message.token
        assert isinstance(token, str)
        attempted.add(token)
        assert message.notification is not None
        assert message.notification.body == "Test"
        assert message.data == {"event_id": "test-event"}
        match token:
            case "unregistered-device":
                raise messaging.UnregisteredError(token)
            case "invalid-device":
                raise InvalidArgumentError(
                    "The registration token is not a valid FCM registration token"
                )
            case "rejected-device":
                raise InvalidArgumentError(token)
            case _ if token == device_offline:
                raise UnavailableError(token)
        return "message-id"

    monkeypatch.setattr(messaging, "send", fake_send)
    with caplog.at_level(logging.WARNING, logger="app.push"):
        result = await send_push(
            sessions,
            firebase_app,
            user_id,
            title="Tusumba",
            body="Test",
            data={"event_id": "test-event"},
        )

    assert attempted == tokens
    assert "FCM" in caplog.text
    assert all(token not in caplog.text for token in tokens)
    async with sessions() as session:
        remaining = set((await session.scalars(select(DeviceToken.token))).all())
        offline_id = (
            await session.scalars(select(DeviceToken.id).where(DeviceToken.token == device_offline))
        ).one()
    assert result == PushResult(accepted=1, invalid=2, failed=2, retryable_device_ids=(offline_id,))
    assert remaining == {"working-device", "rejected-device", device_offline, other_token}
