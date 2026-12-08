import logging
from typing import Any

from faststream import AckPolicy
from faststream.rabbit import ExchangeType, RabbitBroker, RabbitExchange, RabbitQueue
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tusumba_contracts import (
    EXCHANGE,
    ApplicationApproved,
    ApplicationRejected,
    TeamInvitationSent,
    parse_envelope,
)

from app.email_templates import application_decision, team_invitation
from app.models.delivery import Notification

logger = logging.getLogger(__name__)
EVENT_EXCHANGE = RabbitExchange(EXCHANGE, type=ExchangeType.TOPIC, durable=True)
SUPPORTED_EVENTS = (TeamInvitationSent, ApplicationApproved, ApplicationRejected)


async def enqueue_notification(
    sessions: async_sessionmaker[AsyncSession], message: dict[str, Any]
) -> None:
    envelope = parse_envelope(message)
    event = envelope.payload
    if isinstance(event, TeamInvitationSent):
        content = team_invitation(
            event.invitation_id, event_title=event.event_title, role=event.role
        )
        user_id = event.invitee_user_id
        data = {"invitation_id": str(event.invitation_id), "event_id": str(event.event_id)}
        recipient = event.invitee_email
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


def register_consumers(broker: RabbitBroker, sessions: async_sessionmaker[AsyncSession]) -> None:
    async def receive(message: dict[str, Any]) -> None:
        try:
            await enqueue_notification(sessions, message)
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
