"""board discovery: when a company's public job board was checked and when it was found

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("companies", sa.Column("board_checked_at", sa.DateTime(timezone=True)))
    op.add_column("companies", sa.Column("board_discovered_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("companies", "board_discovered_at")
    op.drop_column("companies", "board_checked_at")
