from dataclasses import dataclass
from io import BytesIO
from typing import Literal
from uuid import UUID

import segno
from tusumba_contracts import TicketPurchased

TeamRole = Literal["owner", "admin", "editor", "scanner"]
ApplicationType = Literal["event", "club_page"]
Decision = Literal["approved", "rejected"]

TEAM_ROLES: dict[TeamRole, str] = {
    "owner": "владелец",
    "admin": "администратор",
    "editor": "редактор",
    "scanner": "контролёр",
}
APPLICATION_TYPES: dict[ApplicationType, str] = {
    "event": "на мероприятие",
    "club_page": "на страницу секции",
}


@dataclass(frozen=True)
class PngAttachment:
    filename: str
    content: bytes


@dataclass(frozen=True)
class EmailContent:
    subject: str
    body: str
    attachments: tuple[PngAttachment, ...] = ()


def ticket_purchase(
    purchase: TicketPurchased, *, event_title: str | None, ticket_codes: dict[UUID, str]
) -> EmailContent:
    rubles, kopecks = divmod(purchase.total.amount, 100)
    attachments = []
    for ticket_id in purchase.ticket_ids:
        png = BytesIO()
        segno.make_qr(ticket_codes[ticket_id]).save(png, kind="png", scale=8)
        attachments.append(PngAttachment(f"ticket-{ticket_id}.png", png.getvalue()))
    return EmailContent(
        subject="Tusumba — покупка билетов подтверждена",
        body=(
            "Оплата прошла.\n"
            f"Мероприятие: {event_title or purchase.event_id}\n"
            f"Номер покупки: {purchase.purchase_id}\n"
            f"Билетов: {purchase.quantity}\n"
            f"Оплачено: {rubles},{kopecks:02} ₽\n\n"
            "Покажите QR-код из вложения на входе. У каждого билета свой код."
        ),
        attachments=tuple(attachments),
    )


def team_invitation(
    invitation_id: UUID,
    *,
    event_title: str,
    role: TeamRole,
    invitation_url: str | None = None,
) -> EmailContent:
    title = event_title.strip()
    if not title:
        raise ValueError("Название мероприятия обязательно")
    next_step = (
        f"Открыть приглашение: {invitation_url}"
        if invitation_url
        else "Откройте раздел приглашений в Tusumba, чтобы ответить."
    )
    return EmailContent(
        subject="Tusumba — приглашение в команду мероприятия",
        body=(
            f"Вас пригласили в команду мероприятия «{title}».\n"
            f"Роль: {TEAM_ROLES[role]}.\n"
            f"Номер приглашения: {invitation_id}.\n\n"
            f"{next_step}"
        ),
    )


def application_decision(
    application_id: UUID,
    *,
    application_type: ApplicationType,
    decision: Decision,
    application_title: str | None = None,
    moderator_comment: str | None = None,
) -> EmailContent:
    comment = (moderator_comment or "").strip()
    if decision == "rejected" and not comment:
        raise ValueError("При отказе нужен комментарий модератора")
    result = "одобрена" if decision == "approved" else "отклонена"
    lines = [
        f"Ваша заявка {APPLICATION_TYPES[application_type]} {result}.",
        f"Номер заявки: {application_id}.",
    ]
    if application_title and application_title.strip():
        lines.append(f"Название: {application_title.strip()}.")
    if decision == "rejected":
        lines.append(f"Причина отказа: {comment}")
    return EmailContent(subject=f"Tusumba — заявка {result}", body="\n".join(lines))
