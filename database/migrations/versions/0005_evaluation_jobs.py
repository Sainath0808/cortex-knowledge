"""Track background evaluation jobs.

Revision ID: 0005_evaluation_jobs
Revises: 0004_conversation_knowledge_base
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_evaluation_jobs"
down_revision = "0004_conversation_knowledge_base"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "eval_runs",
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id"),
            nullable=True,
        ),
    )
    op.add_column(
        "eval_runs",
        sa.Column("status", sa.String(16), nullable=False, server_default="completed"),
    )
    op.add_column("eval_runs", sa.Column("error", sa.Text(), nullable=True))
    op.create_index(
        "uq_eval_runs_active_owner",
        "eval_runs",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )


def downgrade() -> None:
    op.drop_index("uq_eval_runs_active_owner", table_name="eval_runs")
    op.drop_column("eval_runs", "error")
    op.drop_column("eval_runs", "status")
    op.drop_column("eval_runs", "owner_id")
