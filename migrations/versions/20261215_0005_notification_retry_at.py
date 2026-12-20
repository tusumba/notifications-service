from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "notifications", sa.Column("retry_at", sa.DateTime(timezone=True)), schema="notifications"
    )


def downgrade() -> None:
    op.drop_column("notifications", "retry_at", schema="notifications")
