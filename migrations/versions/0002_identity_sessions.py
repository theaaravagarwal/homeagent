"""Bind access tokens to revocable sessions and registered trusted devices.

Revision ID: 0002_identity_sessions
Revises: 0001_initial
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision: str = "0002_identity_sessions"
down_revision: str | Sequence[str] | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "trusted_devices",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("household_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["household_id"], ["households.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_trusted_devices_household_id"), "trusted_devices", ["household_id"])
    op.create_index(op.f("ix_trusted_devices_user_id"), "trusted_devices", ["user_id"])

    with op.batch_alter_table("sessions") as batch_op:
        batch_op.add_column(
            sa.Column("client_label", sa.String(length=100), server_default="", nullable=False)
        )
        batch_op.add_column(
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("CURRENT_TIMESTAMP"),
                nullable=False,
            )
        )
        batch_op.add_column(sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("trusted_device_id", sa.String(length=36), nullable=True))
        batch_op.create_foreign_key(
            "fk_sessions_trusted_device_id", "trusted_devices", ["trusted_device_id"], ["id"]
        )
        batch_op.create_index(
            op.f("ix_sessions_trusted_device_id"), ["trusted_device_id"], unique=False
        )

    with op.batch_alter_table("auth_tokens") as batch_op:
        batch_op.add_column(sa.Column("session_id", sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column("trusted_device_id", sa.String(length=36), nullable=True))
        batch_op.add_column(
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("CURRENT_TIMESTAMP"),
                nullable=False,
            )
        )
        batch_op.add_column(sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_foreign_key("fk_auth_tokens_session_id", "sessions", ["session_id"], ["id"])
        batch_op.create_foreign_key(
            "fk_auth_tokens_trusted_device_id",
            "trusted_devices",
            ["trusted_device_id"],
            ["id"],
        )
        batch_op.create_index(op.f("ix_auth_tokens_session_id"), ["session_id"], unique=False)
        batch_op.create_index(
            op.f("ix_auth_tokens_trusted_device_id"), ["trusted_device_id"], unique=False
        )

    # Preserve existing local credentials while converting their claimed assurance into a real
    # session/device binding. No bearer material exists in this migration: only stored digests.
    connection = op.get_bind()
    tokens = connection.execute(
        sa.text(
            "SELECT id, household_id, user_id, assurance, expires_at "
            "FROM auth_tokens WHERE session_id IS NULL"
        )
    ).mappings()
    now = datetime.now(UTC).isoformat()
    for token in tokens:
        session_id = str(uuid4())
        trusted_device_id = None
        if token["assurance"] == "trusted_device" and token["user_id"] is not None:
            trusted_device_id = str(uuid4())
            connection.execute(
                sa.text(
                    "INSERT INTO trusted_devices "
                    "(id, household_id, user_id, label, created_at, last_seen_at, revoked_at) "
                    "VALUES (:id, :household_id, :user_id, :label, :created_at, NULL, NULL)"
                ),
                {
                    "id": trusted_device_id,
                    "household_id": token["household_id"],
                    "user_id": token["user_id"],
                    "label": "Migrated local credential",
                    "created_at": now,
                },
            )
        connection.execute(
            sa.text(
                "INSERT INTO sessions "
                "(id, household_id, user_id, assurance, source, expires_at, client_label, "
                "created_at, last_seen_at, revoked_at, trusted_device_id) "
                "VALUES (:id, :household_id, :user_id, :assurance, :source, :expires_at, "
                ":client_label, :created_at, NULL, NULL, :trusted_device_id)"
            ),
            {
                "id": session_id,
                "household_id": token["household_id"],
                "user_id": token["user_id"],
                "assurance": token["assurance"],
                "source": "migration_0002",
                "expires_at": token["expires_at"],
                "client_label": "Migrated local credential",
                "created_at": now,
                "trusted_device_id": trusted_device_id,
            },
        )
        connection.execute(
            sa.text(
                "UPDATE auth_tokens SET session_id = :session_id, "
                "trusted_device_id = :trusted_device_id WHERE id = :token_id"
            ),
            {
                "session_id": session_id,
                "trusted_device_id": trusted_device_id,
                "token_id": token["id"],
            },
        )


def downgrade() -> None:
    with op.batch_alter_table("auth_tokens") as batch_op:
        batch_op.drop_index(op.f("ix_auth_tokens_trusted_device_id"))
        batch_op.drop_index(op.f("ix_auth_tokens_session_id"))
        batch_op.drop_constraint("fk_auth_tokens_trusted_device_id", type_="foreignkey")
        batch_op.drop_constraint("fk_auth_tokens_session_id", type_="foreignkey")
        batch_op.drop_column("last_used_at")
        batch_op.drop_column("created_at")
        batch_op.drop_column("trusted_device_id")
        batch_op.drop_column("session_id")

    with op.batch_alter_table("sessions") as batch_op:
        batch_op.drop_index(op.f("ix_sessions_trusted_device_id"))
        batch_op.drop_constraint("fk_sessions_trusted_device_id", type_="foreignkey")
        batch_op.drop_column("trusted_device_id")
        batch_op.drop_column("revoked_at")
        batch_op.drop_column("last_seen_at")
        batch_op.drop_column("created_at")
        batch_op.drop_column("client_label")

    op.drop_index(op.f("ix_trusted_devices_user_id"), table_name="trusted_devices")
    op.drop_index(op.f("ix_trusted_devices_household_id"), table_name="trusted_devices")
    op.drop_table("trusted_devices")
