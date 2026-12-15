import asyncio
from datetime import UTC, datetime, timedelta
from io import BytesIO
from uuid import uuid4

import httpx
import pytest
import segno
from faststream.rabbit import RabbitBroker
from google import auth
from sqlalchemy import delete, select
from tusumba_common import InternalClient
from tusumba_contracts import TicketPurchased
from tusumba_contracts.types import Money

from app import events_client, purchase_email
from app.broker import EVENT_EXCHANGE
from app.db import create_engine, create_sessionmaker
from app.main import create_app
from app.models import Notification, NotificationSettings, ProcessedEvent, Reminder
from app.settings import Settings
from tests.test_broker_notifications import missing_adc
from tests.test_email import RECIPIENT, SENDER, smtp_sink


async def test_paid_purchase_delivers_one_smtp_email_with_all_ticket_qr_codes(
    settings: Settings, rabbitmq_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    purchase = TicketPurchased(
        purchase_id=uuid4(),
        event_id=uuid4(),
        user_id=uuid4(),
        ticket_ids=[uuid4(), uuid4()],
        quantity=2,
        total=Money(amount=42050),
        purchased_at=now,
    )
    disabled = purchase.model_copy(update={"purchase_id": uuid4(), "user_id": uuid4()})
    first, duplicate, opt_out = purchase.envelope(), purchase.envelope(), disabled.envelope()
    event_ids = [envelope.event_id for envelope in (first, duplicate, opt_out)]
    purchases = [purchase.purchase_id, disabled.purchase_id]
    codes = {ticket_id: f"test-code-{index}" for index, ticket_id in enumerate(purchase.ticket_ids)}
    fail_identity = True

    def endpoints(request: httpx.Request) -> httpx.Response:
        nonlocal fail_identity
        assert request.headers["X-Service-Token"] == "local-test-token"
        if request.url.host == "events":
            assert request.url.path == f"/internal/events/{purchase.event_id}"
            return httpx.Response(
                200,
                json={
                    "id": str(purchase.event_id),
                    "title": "Шахматный турнир",
                    "date": (now + timedelta(days=3)).date().isoformat(),
                    "status": "confirmed",
                },
            )
        if request.url.host == "identity":
            assert request.url.path == f"/internal/users/{purchase.user_id}/email"
            if fail_identity:
                fail_identity = False
                return httpx.Response(503)
            return httpx.Response(200, json={"email": RECIPIENT})
        assert request.url.host == "ticketing"
        assert request.url.path == f"/internal/purchases/{purchase.purchase_id}/ticket-codes"
        assert request.url.params["user_id"] == str(purchase.user_id)
        return httpx.Response(
            200, json=[{"id": str(ticket_id), "code": code} for ticket_id, code in codes.items()]
        )

    def internal_client(*, base_url: str) -> httpx.AsyncClient:
        return InternalClient(base_url=base_url, transport=httpx.MockTransport(endpoints))

    monkeypatch.setattr(purchase_email, "InternalClient", internal_client)
    monkeypatch.setattr(events_client, "InternalClient", internal_client)
    monkeypatch.setattr(auth, "default", missing_adc)
    monkeypatch.setenv("SERVICE_TOKEN", "local-test-token")
    monkeypatch.setenv("RABBITMQ_URL", rabbitmq_url)
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_SECURITY", "plain")
    monkeypatch.setenv("SMTP_FROM_ADDRESS", SENDER)
    monkeypatch.delenv("SMTP_USERNAME", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    engine = create_engine(settings)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions.begin() as session:
            session.add(
                NotificationSettings(
                    user_id=disabled.user_id, push_enabled=True, email_enabled=False
                )
            )
        async with smtp_sink() as (port, received):
            monkeypatch.setenv("SMTP_PORT", str(port))
            app = create_app(Settings(database_url=settings.database_url))
            async with app.router.lifespan_context(app), RabbitBroker(rabbitmq_url) as broker:
                for envelope in (first, first, duplicate, opt_out):
                    await broker.publish(
                        envelope.model_dump(mode="json"),
                        exchange=EVENT_EXCHANGE,
                        routing_key=TicketPurchased.routing_key,
                        mandatory=True,
                    )

                async with asyncio.timeout(10):
                    while True:
                        async with sessions.begin() as session:
                            row = await session.get(Notification, purchase.purchase_id)
                            if row is not None and row.retry_at is not None:
                                assert not received
                                row.retry_at = now
                                break
                        await asyncio.sleep(0.05)

                async with asyncio.timeout(10):
                    while True:
                        async with sessions() as session:
                            rows = await session.scalars(
                                select(Notification).where(Notification.id.in_(purchases))
                            )
                            statuses = {row.id: row.status for row in rows}
                            handled = await session.scalars(
                                select(ProcessedEvent.event_id).where(
                                    ProcessedEvent.event_id.in_(event_ids)
                                )
                            )
                            if (
                                set(handled) == set(event_ids)
                                and len(statuses) == 2
                                and all(status != "queued" for status in statuses.values())
                            ):
                                break
                        await asyncio.sleep(0.05)

            assert statuses == {purchase.purchase_id: "sent", disabled.purchase_id: "skipped"}
            [message] = received
            assert message["To"] == RECIPIENT
            assert message["From"] == SENDER
            assert "подтверждена" in message["Subject"]
            body = message.get_body(preferencelist=("plain",))
            assert body is not None
            for content in ("Шахматный турнир", str(purchase.purchase_id), "420,50 ₽"):
                assert content in body.get_content()
            attachments = list(message.iter_attachments())
            assert len(attachments) == len(codes)
            for attachment, (ticket_id, code) in zip(attachments, codes.items(), strict=True):
                expected_png = BytesIO()
                segno.make_qr(code).save(expected_png, kind="png", scale=8)
                assert attachment.get_content_type() == "image/png"
                assert attachment.get_filename() == f"ticket-{ticket_id}.png"
                assert attachment.get_payload(decode=True) == expected_png.getvalue()
    finally:
        async with sessions.begin() as session:
            await session.execute(delete(Notification).where(Notification.id.in_(purchases)))
            await session.execute(
                delete(ProcessedEvent).where(ProcessedEvent.event_id.in_(event_ids))
            )
            await session.execute(delete(Reminder).where(Reminder.event_id == purchase.event_id))
            await session.execute(
                delete(NotificationSettings).where(NotificationSettings.user_id == disabled.user_id)
            )
        await engine.dispose()
