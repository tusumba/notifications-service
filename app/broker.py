import asyncio
import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from faststream import AckPolicy
from faststream.rabbit import ExchangeType, RabbitBroker, RabbitExchange, RabbitQueue
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tusumba_contracts import (
    EXCHANGE,
    ApplicationApproved,
    ApplicationRejected,
    EventInvitationSent,
    EventPublished,
    EventUpdated,
    FriendRequested,
    RegistrationChanged,
    TeamInvitationSent,
    TicketPurchased,
    parse_envelope,
)

from app.email_templates import EmailContent, application_decision, team_invitation
from app.events_client import EventsClient, EventsUnavailable
from app.models import Notification, ProcessedEvent
from app.publications import enqueue_publication
from app.reminders import update_reminders

logger = logging.getLogger(__name__)
EVENT_EXCHANGE = RabbitExchange(EXCHANGE, type=ExchangeType.TOPIC, durable=True)
EVENT_NOTIFICATION_TYPES = (EventPublished, EventUpdated, RegistrationChanged, TicketPurchased)
SUPPORTED_EVENTS = (
    TeamInvitationSent,
    ApplicationApproved,
    ApplicationRejected,
    FriendRequested,
    EventInvitationSent,
    *EVENT_NOTIFICATION_TYPES,
)


async def process_event_notification(
    sessions: async_sessionmaker[AsyncSession],
    events: EventsClient,
    message_id: UUID,
    occurred_at: datetime,
    event: EventPublished | EventUpdated | RegistrationChanged | TicketPurchased,
) -> None:
    async with sessions.begin() as session:
        processed = await session.scalar(
            insert(ProcessedEvent)
            .values(event_id=message_id)
            .on_conflict_do_nothing(index_elements=[ProcessedEvent.event_id])
            .returning(ProcessedEvent.event_id)
        )
        if processed is None:
            return
        if isinstance(event, EventPublished):
            await enqueue_publication(session, event)
        else:
            await update_reminders(session, events, event, occurred_at)
        if isinstance(event, TicketPurchased):
            await session.execute(
                insert(Notification)
                .values(
                    id=event.purchase_id,
                    user_id=event.user_id,
                    type=event.event_type,
                    payload=event.model_dump(mode="json"),
                )
                .on_conflict_do_nothing(index_elements=[Notification.id])
            )


async def enqueue_notification(
    sessions: async_sessionmaker[AsyncSession], events: EventsClient, message: dict[str, Any]
) -> None:
    envelope = parse_envelope(message)
    event = envelope.payload
    if isinstance(event, EVENT_NOTIFICATION_TYPES):
        await process_event_notification(
            sessions, events, envelope.event_id, envelope.occurred_at, event
        )
        return
    if isinstance(event, TeamInvitationSent):
        content = team_invitation(
            event.invitation_id, event_title=event.event_title, role=event.role
        )
        user_id = event.invitee_user_id
        data = {"invitation_id": str(event.invitation_id), "event_id": str(event.event_id)}
        recipient = event.invitee_email
    elif isinstance(event, FriendRequested):
        user_id = event.to_user_id
        content = EmailContent("Запрос в друзья", "Откройте Tusumba, чтобы ответить на запрос.")
        data = {"friend_request_id": str(event.friend_request_id)}
        recipient = None
    elif isinstance(event, EventInvitationSent):
        user_id = event.to_user_id
        content = EmailContent("Приглашение на мероприятие", "Друг пригласил вас на мероприятие.")
        data = {"invitation_id": str(event.invitation_id), "event_id": str(event.event_id)}
        recipient = None
    elif isinstance(event, (ApplicationApproved, ApplicationRejected)):
        user_id = event.author_user_id
        data = {"application_id": str(event.application_id)}
        recipient = None
        if isinstance(event, ApplicationApproved):
            data["result_object_id"] = str(event.result_object_id)
            data["application_type"] = event.type
            content = application_decision(
                event.application_id, application_type=event.type, decision="approved"
            )
        else:
            content = application_decision(
                event.application_id,
                application_type=event.type,
                decision="rejected",
                moderator_comment=event.moderator_comment,
            )
    else:
        logger.warning("Unsupported notification event")
        return

    async with sessions.begin() as session:
        await session.execute(
            insert(Notification)
            .values(
                id=envelope.event_id,
                user_id=user_id,
                type=event.event_type,
                payload={
                    "subject": content.subject,
                    "body": content.body,
                    "data": data,
                    "recipient": recipient,
                },
            )
            .on_conflict_do_nothing(index_elements=[Notification.id])
        )


def register_consumers(
    broker: RabbitBroker, sessions: async_sessionmaker[AsyncSession], events: EventsClient
) -> None:
    async def receive(message: dict[str, Any]) -> None:
        try:
            await enqueue_notification(sessions, events, message)
        except EventsUnavailable:
            await asyncio.sleep(1)
            raise
        except ValueError:
            logger.warning("Invalid notification event")

    for event_type in SUPPORTED_EVENTS:
        broker.subscriber(
            RabbitQueue(
                f"notifications.{event_type.routing_key}",
                durable=True,
                routing_key=event_type.routing_key,
            ),
            EVENT_EXCHANGE,
            ack_policy=AckPolicy.NACK_ON_ERROR,
        )(receive)
