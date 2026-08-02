"""Add encrypted-record versions and revocable credential lifecycle.

Revision ID: 0003_operational_lifecycle
Revises: 0002_identity_sessions
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_operational_lifecycle"
down_revision: str | Sequence[str] | None = "0002_identity_sessions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("oauth_states") as batch_op:
        batch_op.add_column(
            sa.Column("manifest_digest", sa.String(length=64), server_default="", nullable=False)
        )
        batch_op.add_column(
            sa.Column(
                "key_version", sa.String(length=40), server_default="local-v1", nullable=False
            )
        )
    with op.batch_alter_table("credentials") as batch_op:
        batch_op.add_column(
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("CURRENT_TIMESTAMP"),
                nullable=False,
            )
        )
        batch_op.add_column(sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("credentials") as batch_op:
        batch_op.drop_column("revoked_at")
        batch_op.drop_column("updated_at")
    with op.batch_alter_table("oauth_states") as batch_op:
        batch_op.drop_column("key_version")
        batch_op.drop_column("manifest_digest")
