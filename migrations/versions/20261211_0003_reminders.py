from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "notifications"


def upgrade() -> None:
    op.add_column(
        "notifications", sa.Column("expires_at", sa.DateTime(timezone=True)), schema=SCHEMA
    )
    op.create_table(
        "reminders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("registered", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("has_ticket", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("registration_changed_at", sa.DateTime(timezone=True)),
        sa.Column("remind_at", sa.DateTime(timezone=True)),
        sa.Column("handled_at", sa.DateTime(timezone=True)),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("user_id", "event_id", name=op.f("uq_reminders_user_id_event_id")),
        schema=SCHEMA,
    )
    op.create_index(op.f("ix_reminders_event_id"), "reminders", ["event_id"], schema=SCHEMA)
    op.create_index("ix_reminders_due", "reminders", ["remind_at"], schema=SCHEMA)
    op.create_table(
        "processed_events", sa.Column("event_id", sa.Uuid(), primary_key=True), schema=SCHEMA
    )


def downgrade() -> None:
    op.drop_table("processed_events", schema=SCHEMA)
    op.drop_table("reminders", schema=SCHEMA)
    op.drop_column("notifications", "expires_at", schema=SCHEMA)
