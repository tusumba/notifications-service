from uuid import UUID

import httpx
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from tusumba_common import InternalClient
from tusumba_contracts import TicketPurchased

from app.email_templates import ticket_purchase
from app.events_client import EventsClient, EventsUnavailable
from app.models import NotificationSettings
from app.smtp import SmtpSettings, send_email


class PurchaseEmailUnavailable(RuntimeError):
    """Временная ошибка до передачи письма в SMTP."""


class BuyerEmail(BaseModel):
    email: str = Field(min_length=1)


class TicketCode(BaseModel):
    id: UUID
    code: str = Field(min_length=1)


TICKET_CODES = TypeAdapter(list[TicketCode])


async def get_internal(
    base_url: str, path: str, *, params: dict[str, str] | None = None
) -> httpx.Response:
    try:
        async with InternalClient(base_url=base_url) as client:
            response = await client.get(path, params=params)
    except (httpx.RequestError, RuntimeError):
        raise PurchaseEmailUnavailable("Purchase email lookup unavailable") from None
    if response.status_code == 429 or response.is_server_error:
        raise PurchaseEmailUnavailable("Purchase email lookup unavailable")
    if not response.is_success and response.status_code != 404:
        raise ValueError("Purchase email lookup rejected")
    return response


class PurchaseEmails:
    def __init__(self, events: EventsClient, identity_url: str, ticketing_url: str) -> None:
        self.events = events
        self.identity_url = identity_url
        self.ticketing_url = ticketing_url

    async def send(
        self, session: AsyncSession, smtp: SmtpSettings, purchase: TicketPurchased
    ) -> bool:
        preferences = await session.get(NotificationSettings, purchase.user_id)
        if preferences is not None and not preferences.email_enabled:
            return False

        buyer = await get_internal(self.identity_url, f"/internal/users/{purchase.user_id}/email")
        if buyer.status_code == 404:
            return False
        tickets = await get_internal(
            self.ticketing_url,
            f"/internal/purchases/{purchase.purchase_id}/ticket-codes",
            params={"user_id": str(purchase.user_id)},
        )
        if tickets.status_code == 404:
            raise ValueError("Paid purchase not found")
        try:
            email = BuyerEmail.model_validate_json(buyer.content).email
            codes = {
                ticket.id: ticket.code for ticket in TICKET_CODES.validate_json(tickets.content)
            }
        except ValidationError:
            raise ValueError("Invalid purchase email lookup response") from None
        if len(codes) != purchase.quantity or codes.keys() != set(purchase.ticket_ids):
            raise ValueError("Ticket codes do not match the purchase")

        try:
            event = await self.events.get_event(purchase.event_id)
        except EventsUnavailable:
            raise PurchaseEmailUnavailable("Purchase event lookup unavailable") from None
        content = ticket_purchase(
            purchase, event_title=event.title if event else None, ticket_codes=codes
        )
        await send_email(smtp, email, content)
        return True
