"""Initial modular-monolith schema.

Revision ID: 0001_initial
Revises: none
"""

from alembic import op

from household_agent.persistence.database import Base

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The first revision mirrors the complete initial metadata. Subsequent revisions must use
    # explicit Alembic operations so upgrades preserve household data.
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind())
