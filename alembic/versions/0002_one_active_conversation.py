"""one active conversation per debtor

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa

from alembic import op

revision = "0002"
down_revision = "0001"

# the terminal phases at this revision (a migration does not import live code)
ACTIVE = sa.text(
    "phase NOT IN ('agreement_closed', 'callback_scheduled', 'closed', 'human_handoff')"
)


def upgrade() -> None:
    op.create_index(
        "uq_conversations_active_debtor", "conversations", ["debtor_id"], unique=True,
        postgresql_where=ACTIVE, sqlite_where=ACTIVE,
    )  # fmt: skip


def downgrade() -> None:
    op.drop_index("uq_conversations_active_debtor", table_name="conversations")
