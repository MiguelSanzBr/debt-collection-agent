"""identity pieces that already matched, as flags (never the values)

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    for name in ("birth_confirmed", "cpf_confirmed"):
        op.add_column(
            "conversations",
            sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    with op.batch_alter_table("conversations") as batch:  # SQLite cannot drop columns in place
        batch.drop_column("cpf_confirmed")
        batch.drop_column("birth_confirmed")
