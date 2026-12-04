"""job likeness (how much a job resembles my applications) and careers-page links on companies

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "job_likeness",
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("score", sa.Numeric(5, 1), nullable=False),
        sa.Column("like_job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="SET NULL")),
        sa.Column("reasons", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("score >= 0 AND score <= 100", name=op.f("ck_job_likeness_score_range")),
    )
    op.create_index("ix_job_likeness_score", "job_likeness", ["score"])
    op.add_column("companies", sa.Column("early_careers_url", sa.Text()))
    op.add_column("companies", sa.Column("careers_note", sa.Text()))
    op.add_column("companies", sa.Column("careers_checked_at", sa.Date()))


def downgrade() -> None:
    op.drop_column("companies", "careers_checked_at")
    op.drop_column("companies", "careers_note")
    op.drop_column("companies", "early_careers_url")
    op.drop_index("ix_job_likeness_score", table_name="job_likeness")
    op.drop_table("job_likeness")
