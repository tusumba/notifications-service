import argparse
import asyncio
from uuid import UUID

from app.email_templates import APPLICATION_TYPES, TEAM_ROLES, application_decision, team_invitation
from app.smtp import EmailDeliveryError, SmtpSettings, send_email


def main() -> int:
    parser = argparse.ArgumentParser(description="Отправить тестовое письмо Tusumba")
    parser.add_argument("recipient")
    templates = parser.add_subparsers(dest="template", required=True)

    invitation = templates.add_parser("invitation")
    invitation.add_argument("id", type=UUID)
    invitation.add_argument("--event-title", required=True)
    invitation.add_argument("--role", choices=TEAM_ROLES, required=True)
    invitation.add_argument("--invitation-url")

    decision = templates.add_parser("decision")
    decision.add_argument("id", type=UUID)
    decision.add_argument("--application-type", choices=APPLICATION_TYPES, required=True)
    decision.add_argument("--decision", choices=("approved", "rejected"), required=True)
    decision.add_argument("--application-title")
    decision.add_argument("--moderator-comment")

    args = parser.parse_args()
    try:
        settings = SmtpSettings()
        if args.template == "invitation":
            content = team_invitation(
                args.id,
                event_title=args.event_title,
                role=args.role,
                invitation_url=args.invitation_url,
            )
        else:
            content = application_decision(
                args.id,
                application_type=args.application_type,
                decision=args.decision,
                application_title=args.application_title,
                moderator_comment=args.moderator_comment,
            )
        asyncio.run(send_email(settings, args.recipient, content))
    except EmailDeliveryError:
        parser.exit(1, "SMTP-сервер не подтвердил приём тестового письма.\n")
    except ValueError:
        parser.exit(1, "Проверьте параметры письма и настройки SMTP.\n")

    print("SMTP-сервер принял тестовое письмо.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
