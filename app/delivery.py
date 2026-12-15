import asyncio
import logging
from datetime import UTC, datetime, timedelta

from firebase_admin import App
from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tusumba_contracts import TicketPurchased

from app.email_templates import EmailContent
from app.events_client import EventsClient
from app.models.delivery import Notification
from app.purchase_email import PurchaseEmails, PurchaseEmailUnavailable
from app.push import send_push
from app.reminders import deliver_due_reminder
from app.smtp import EmailDeliveryError, SmtpSettings, send_email

logger = logging.getLogger(__name__)


async def deliver_next(
    sessions: async_sessionmaker[AsyncSession],
    firebase_app: App | None,
    smtp: SmtpSettings | None,
    purchase_emails: PurchaseEmails | None = None,
) -> bool:
    if firebase_app is None and smtp is None:
        return False
    purchase_email = Notification.type == TicketPurchased.event_type
    email = or_(Notification.user_id.is_(None), purchase_email)
    query = (
        select(Notification)
        .where(
            Notification.status == "queued",
            or_(Notification.retry_at.is_(None), Notification.retry_at <= datetime.now(UTC)),
        )
        .order_by(Notification.created_at, Notification.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if smtp is None:
        query = query.where(~email)
    elif purchase_emails is None:
        query = query.where(~purchase_email)
    if firebase_app is None:
        query = query.where(email)

    async with sessions.begin() as session:
        notification = await session.scalar(query)
        if notification is None:
            return False
        if notification.expires_at is not None and notification.expires_at <= datetime.now(UTC):
            notification.status = "skipped"
            return True

        payload = notification.payload
        if notification.type == TicketPurchased.event_type and smtp and purchase_emails:
            try:
                sent = await purchase_emails.send(
                    session, smtp, TicketPurchased.model_validate(payload)
                )
            except PurchaseEmailUnavailable:
                notification.retry_at = datetime.now(UTC) + timedelta(minutes=1)
            except (EmailDeliveryError, ValueError):
                notification.status = "failed"
            else:
                notification.status = "sent" if sent else "skipped"
        elif notification.user_id is not None and firebase_app is not None:
            result = await send_push(
                sessions,
                firebase_app,
                notification.user_id,
                title=payload["subject"],
                body=payload["body"],
                data={"type": notification.type, **payload["data"]},
            )
            if result.failed:
                notification.status = "failed"
            elif result.accepted:
                notification.status = "sent"
            else:
                notification.status = "skipped"
        elif smtp is not None:
            try:
                await send_email(
                    smtp, payload["recipient"], EmailContent(payload["subject"], payload["body"])
                )
            except (EmailDeliveryError, ValueError):
                notification.status = "failed"
            else:
                notification.status = "sent"
    return True


async def deliver_notifications(
    sessions: async_sessionmaker[AsyncSession],
    events: EventsClient,
    firebase_app: App | None,
    smtp: SmtpSettings | None,
    purchase_emails: PurchaseEmails,
    stopped: asyncio.Event,
) -> None:
    while not stopped.is_set():
        try:
            reminded = firebase_app is not None and await deliver_due_reminder(
                sessions, events, firebase_app, now=datetime.now(UTC)
            )
            delivered = await deliver_next(sessions, firebase_app, smtp, purchase_emails)
            if reminded or delivered:
                continue
        except SQLAlchemyError as error:
            logger.warning("Notification queue unavailable (%s)", type(error).__name__)
        try:
            await asyncio.wait_for(stopped.wait(), timeout=1)
        except TimeoutError:
            pass
