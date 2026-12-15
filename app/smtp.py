import logging
import smtplib
import ssl
from asyncio import to_thread
from contextlib import closing
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.email_templates import EmailContent

logger = logging.getLogger(__name__)
SmtpSecurity = Literal["starttls", "tls", "plain"]
SMTP_PORTS: dict[SmtpSecurity, int] = {"starttls": 587, "tls": 465, "plain": 25}


def _mailbox(value: str) -> Address:
    if "\r" in value or "\n" in value:
        raise ValueError("Ожидается один email-адрес")
    try:
        address = Address(addr_spec=value)
    except (ValueError, HeaderParseError):
        raise ValueError("Ожидается один email-адрес") from None
    if not address.username or not address.domain:
        raise ValueError("Ожидается один email-адрес")
    return address


class SmtpSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SMTP_",
        env_file=".env",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    host: str = Field(min_length=1)
    port: int | None = Field(default=None, ge=1, le=65535)
    security: SmtpSecurity = "starttls"
    from_address: str
    username: str | None = None
    password: SecretStr | None = None
    timeout: float = Field(default=10, gt=0, allow_inf_nan=False)

    @field_validator("from_address")
    @classmethod
    def _validate_from_address(cls, value: str) -> str:
        return _mailbox(value).addr_spec

    @model_validator(mode="after")
    def _validate_credentials(self) -> Self:
        if bool(self.username) != bool(self.password):
            raise ValueError("Имя пользователя и пароль SMTP задаются вместе")
        if self.username and self.security == "plain":
            raise ValueError("Аутентификация SMTP требует TLS")
        return self


class EmailDeliveryError(RuntimeError):
    """Письмо не подтверждено SMTP-сервером."""


def _deliver(settings: SmtpSettings, message: EmailMessage) -> None:
    port = settings.port or SMTP_PORTS[settings.security]
    try:
        client = (
            smtplib.SMTP_SSL(
                settings.host, port, timeout=settings.timeout, context=ssl.create_default_context()
            )
            if settings.security == "tls"
            else smtplib.SMTP(settings.host, port, timeout=settings.timeout)
        )
        # Ответ на DATA подтверждает приём. Ошибка QUIT не должна приводить к повтору письма.
        with closing(client):
            if settings.security == "starttls":
                client.starttls(context=ssl.create_default_context())
            if settings.username and settings.password:
                client.login(settings.username, settings.password.get_secret_value())
            client.send_message(message)
    except (OSError, UnicodeError) as error:
        logger.warning("SMTP send failed (%s)", type(error).__name__)
        raise EmailDeliveryError("SMTP-сервер не подтвердил приём письма") from None


async def send_email(settings: SmtpSettings, recipient: str, content: EmailContent) -> None:
    message = EmailMessage()
    message["From"] = _mailbox(settings.from_address)
    message["To"] = _mailbox(recipient)
    message["Subject"] = content.subject
    message["Date"] = formatdate(usegmt=True)
    message.set_content(content.body)
    for attachment in content.attachments:
        message.add_attachment(
            attachment.content, maintype="image", subtype="png", filename=attachment.filename
        )
    await to_thread(_deliver, settings, message)
