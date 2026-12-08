import asyncio
from collections.abc import Iterator
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from faststream.rabbit import RabbitBroker
from firebase_admin import messaging
from google import auth
from google.auth.credentials import AnonymousCredentials
from google.auth.exceptions import DefaultCredentialsError
from sqlalchemy import select
from testcontainers.community.rabbitmq import RabbitMqContainer
from tusumba_contracts import ApplicationApproved, ApplicationRejected, TeamInvitationSent
from tusumba_contracts.events.moderation import EventApplicationData

from app import delivery
from app.broker import EVENT_EXCHANGE
from app.db import create_engine, create_sessionmaker
from app.email_templates import EmailContent
from app.main import create_app
from app.models import DeviceToken, Notification, NotificationSettings
from app.settings import Settings
from app.smtp import SmtpSettings


@pytest.fixture(scope="session")
def rabbitmq_url() -> Iterator[str]:
    with RabbitMqContainer("rabbitmq:3.13-alpine") as rabbit:
        connection = rabbit.get_connection_params()
        yield f"amqp://guest:guest@{connection.host}:{connection.port}/"


def missing_adc(*args: object, **kwargs: object) -> tuple[AnonymousCredentials, str]:
    raise DefaultCredentialsError("No ADC in test")  # type: ignore[no-untyped-call]


def available_adc(*args: object, **kwargs: object) -> tuple[AnonymousCredentials, str]:
    return AnonymousCredentials(), "notifications-test"  # type: ignore[no-untyped-call]


@pytest.mark.filterwarnings("ignore:^Message.token is deprecated:DeprecationWarning:app.push")
async def test_events_are_delivered_once_and_respect_push_settings(
    settings: Settings, rabbitmq_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RABBITMQ_URL", rabbitmq_url)
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_FROM_ADDRESS", "sender@example.test")
    settings = Settings(database_url=settings.database_url, service_name="notifications-test")
    author, disabled_user = uuid4(), uuid4()
    address = "invitee@example.test"
    invitation = TeamInvitationSent(
        invitation_id=uuid4(),
        event_id=uuid4(),
        event_title="Workshop",
        invitee_email=address,
        role="editor",
        invited_by=uuid4(),
    )
    rejection = ApplicationRejected(
        application_id=uuid4(),
        type="event",
        author_user_id=author,
        moderator_comment="Причина",
        processed_by=uuid4(),
        processed_at=datetime.now(UTC),
    )
    approval = ApplicationApproved(
        application_id=uuid4(),
        type="event",
        author_user_id=author,
        event=EventApplicationData(
            title="Workshop",
            description="Event description",
            date=date(2026, 12, 8),
            place_address="NSU",
            is_free=True,
        ),
        result_object_id=uuid4(),
        processed_by=uuid4(),
        processed_at=datetime.now(UTC),
    )
    disabled_invitation = invitation.model_copy(
        update={"invitation_id": uuid4(), "invitee_email": None, "invitee_user_id": disabled_user}
    )
    emails: list[tuple[str, EmailContent]] = []
    pushes: list[messaging.Message] = []

    async def email(smtp: SmtpSettings, recipient: str, content: EmailContent) -> None:
        emails.append((recipient, content))

    def push(message: messaging.Message, *, app: object) -> str:
        pushes.append(message)
        return "message-id"

    monkeypatch.setattr(delivery, "send_email", email)
    monkeypatch.setattr(messaging, "send", push)
    monkeypatch.setattr(auth, "default", missing_adc)
    engine = create_engine(settings)
    sessions = create_sessionmaker(engine)
    app = create_app(settings)
    user_token, disabled_token = str(uuid4()), str(uuid4())
    try:
        async with sessions.begin() as session:
            session.add_all(
                [
                    DeviceToken(user_id=author, platform="android", token=user_token),
                    DeviceToken(user_id=disabled_user, platform="android", token=disabled_token),
                    NotificationSettings(
                        user_id=disabled_user, push_enabled=False, email_enabled=True
                    ),
                ]
            )
        envelopes = [
            event.envelope() for event in (invitation, rejection, approval, disabled_invitation)
        ]
        async with app.router.lifespan_context(app), RabbitBroker(rabbitmq_url) as broker:
            for envelope in envelopes:
                message = envelope.model_dump(mode="json")
                for _ in range(2):
                    await broker.publish(
                        message,
                        exchange=EVENT_EXCHANGE,
                        routing_key=envelope.payload.routing_key,
                        mandatory=True,
                    )

            async with asyncio.timeout(10):
                while True:
                    async with sessions() as session:
                        rows = (await session.scalars(select(Notification))).all()
                    if len(rows) == len(envelopes) and any(row.status == "sent" for row in rows):
                        break
                    await asyncio.sleep(0.05)

        assert {row.id: row.status for row in rows} == {
            envelope.event_id: ("sent" if index == 0 else "queued")
            for index, envelope in enumerate(envelopes)
        }
        assert not pushes

        monkeypatch.setattr(auth, "default", available_adc)
        async with app.router.lifespan_context(app), asyncio.timeout(10):
            while True:
                async with sessions() as session:
                    rows = (await session.scalars(select(Notification))).all()
                if all(row.status != "queued" for row in rows):
                    break
                await asyncio.sleep(0.05)

        assert {row.id: row.status for row in rows} == dict(
            zip(
                (envelope.event_id for envelope in envelopes),
                ["sent", "sent", "sent", "skipped"],
                strict=True,
            )
        )
        assert len(emails) == 1 and emails[0][0] == address
        assert "Workshop" in emails[0][1].body
        assert len(pushes) == 2 and all(message.token == user_token for message in pushes)
        by_type = {message.data["type"]: message for message in pushes}
        assert by_type["ApplicationRejected"].data["application_id"] == str(
            rejection.application_id
        )
        assert "Причина" in by_type["ApplicationRejected"].notification.body
        assert by_type["ApplicationApproved"].data["result_object_id"] == str(
            approval.result_object_id
        )
    finally:
        await engine.dispose()
