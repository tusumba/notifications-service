from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Index, UniqueConstraint, Uuid, false
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Reminder(Base):
    __tablename__ = "reminders"
    __table_args__ = (
        UniqueConstraint("user_id", "event_id"),
        Index("ix_reminders_due", "remind_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID]
    event_id: Mapped[UUID] = mapped_column(index=True)
    registered: Mapped[bool] = mapped_column(server_default=false())
    has_ticket: Mapped[bool] = mapped_column(server_default=false())
    registration_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    remind_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_count: Mapped[int] = mapped_column(server_default="0")
    retry_device_ids: Mapped[list[UUID] | None] = mapped_column(ARRAY(Uuid()))


class ProcessedEvent(Base):
    __tablename__ = "processed_events"

    event_id: Mapped[UUID] = mapped_column(primary_key=True)
