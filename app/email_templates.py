from dataclasses import dataclass
from typing import Literal
from uuid import UUID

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
class EmailContent:
    subject: str
    body: str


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
