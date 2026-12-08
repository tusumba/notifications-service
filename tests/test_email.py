import asyncio
import os
import smtplib
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

import pytest
from pydantic import SecretStr, ValidationError

from app.email_templates import application_decision, team_invitation
from app.smtp import EmailDeliveryError, SmtpSettings, send_email

NOTIFICATION_ID = UUID("00000000-0000-4000-8000-000000000001")
RECIPIENT = "recipient@example.test"
SENDER = "sender@example.test"
SERVICE_DIR = Path(__file__).resolve().parents[1]


@asynccontextmanager
async def smtp_sink() -> AsyncIterator[tuple[int, list[EmailMessage]]]:
    received: list[EmailMessage] = []

    async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async def reply(data: bytes) -> None:
            writer.write(data + b"\r\n")
            await writer.drain()

        try:
            await reply(b"220 SMTP test sink")
            while line := await reader.readline():
                if line.upper() == b"DATA\r\n":
                    await reply(b"354 Send the message")
                    lines = []
                    while (part := await reader.readline()) and part != b".\r\n":
                        lines.append(part[1:] if part.startswith(b"..") else part)
                    received.append(BytesParser(policy=policy.default).parsebytes(b"".join(lines)))
                await reply(b"250 OK")
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(accept, "127.0.0.1", 0) as server:
        yield server.sockets[0].getsockname()[1], received


async def test_cli_sends_invitation_and_decision_to_smtp(tmp_path: Path) -> None:
    async with smtp_sink() as (port, received):
        env = {
            **os.environ,
            "PYTHONPATH": str(SERVICE_DIR),
            "SMTP_HOST": "127.0.0.1",
            "SMTP_PORT": str(port),
            "SMTP_SECURITY": "plain",
            "SMTP_FROM_ADDRESS": SENDER,
            "SMTP_USERNAME": "",
            "SMTP_PASSWORD": "",
            "SMTP_TIMEOUT": "3",
        }
        invitation_url = "https://example.test/team-invitations/1"
        examples = [
            [
                "invitation",
                str(NOTIFICATION_ID),
                "--event-title",
                "Турнир клуба",
                "--role",
                "editor",
                "--invitation-url",
                invitation_url,
            ],
            [
                "decision",
                str(NOTIFICATION_ID),
                "--application-type",
                "club_page",
                "--decision",
                "rejected",
                "--application-title",
                "Секция шахмат",
                "--moderator-comment",
                "Уточните расписание",
            ],
        ]
        for arguments in examples:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "app.send_test_email",
                RECIPIENT,
                *arguments,
                cwd=tmp_path,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=10)
            assert process.returncode == 0, stderr.decode()
            assert "принял тестовое письмо" in stdout.decode()

    invitation, decision = received
    assert invitation["From"] == SENDER
    assert decision["To"] == invitation["To"] == RECIPIENT
    assert "приглашение" in invitation["Subject"]
    assert "отклонена" in decision["Subject"]
    for text in ("Турнир клуба", "редактор", str(NOTIFICATION_ID), invitation_url):
        assert text in invitation.get_content()
    for text in ("страницу секции", "Секция шахмат", "Уточните расписание", str(NOTIFICATION_ID)):
        assert text in decision.get_content()


def test_approved_decision_and_required_rejection_comment() -> None:
    approved = application_decision(NOTIFICATION_ID, application_type="event", decision="approved")
    assert "заявка на мероприятие одобрена" in approved.body
    assert "Причина" not in approved.body
    with pytest.raises(ValueError, match="нужен комментарий"):
        application_decision(
            NOTIFICATION_ID, application_type="event", decision="rejected", moderator_comment=" "
        )


async def test_tls_failure_logs_only_error_type(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client = Mock()
    marker = "test-password-excluded-from-output"
    client.starttls.side_effect = smtplib.SMTPResponseException(454, marker.encode())
    monkeypatch.setattr(smtplib, "SMTP", Mock(return_value=client))
    settings = SmtpSettings(
        host="example.test", from_address=SENDER, username="mailer", password=SecretStr(marker)
    )
    with pytest.raises(EmailDeliveryError) as raised:
        await send_email(
            settings,
            RECIPIENT,
            team_invitation(NOTIFICATION_ID, event_title="Турнир", role="scanner"),
        )
    client.login.assert_not_called()
    client.send_message.assert_not_called()
    client.close.assert_called_once()
    assert "SMTPResponseException" in caplog.text
    assert marker not in str(raised.value) + caplog.text + repr(settings)


def test_credentials_require_encryption() -> None:
    with pytest.raises(ValidationError, match="требует TLS"):
        SmtpSettings(
            host="example.test",
            from_address=SENDER,
            security="plain",
            username="mailer",
            password=SecretStr("test-secret"),
        )
