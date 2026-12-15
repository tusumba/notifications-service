from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "notifications"
    environment: str = "local"
    log_level: str = "INFO"
    log_json: bool = True

    database_url: SecretStr
    database_pool_size: int = 5
    database_echo: bool = False
    rabbitmq_url: SecretStr | None = None
    smtp_host: str | None = None
    events_url: str = "http://events:8000"
    identity_url: str = "http://identity:8000"
    ticketing_url: str = "http://ticketing:8000"

    @field_validator("database_url")
    @classmethod
    def _require_asyncpg(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must start with postgresql+asyncpg://")
        return value
