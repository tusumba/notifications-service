from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "notifications"


def upgrade() -> None:
    op.add_column("reminders", sa.Column("retry_at", sa.DateTime(timezone=True)), schema=SCHEMA)
    op.add_column(
        "reminders",
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        schema=SCHEMA,
    )
    op.add_column("reminders", sa.Column("retry_device_ids", ARRAY(sa.Uuid())), schema=SCHEMA)


def downgrade() -> None:
    for column in ("retry_device_ids", "retry_count", "retry_at"):
        op.drop_column("reminders", column, schema=SCHEMA)
