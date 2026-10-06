"""增加有限 Planner 的持久化编排规格。

Revision ID: 0012_trusted_orchestration
Revises: 0011_memory_candidates
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0012_trusted_orchestration"
down_revision: Union[str, None] = "0011_memory_candidates"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "orchestration_specs",
        sa.Column("orchestration_id", sa.String(length=64), primary_key=True),
        sa.Column("task_id", sa.String(length=64), sa.ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("template_id", sa.String(length=96), nullable=False),
        sa.Column("intent_payload_ref", sa.String(length=64), sa.ForeignKey("task_payloads.payload_ref", ondelete="RESTRICT"), nullable=False),
        sa.Column("intent_hash", sa.String(length=64), nullable=False),
        sa.Column("max_steps", sa.Integer(), nullable=False),
        sa.Column("max_replans", sa.Integer(), nullable=False),
        sa.Column("max_runtime_seconds", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("task_id", name="uq_orchestration_specs_task_id"),
        sa.UniqueConstraint("idempotency_key", name="uq_orchestration_specs_idempotency"),
        sa.CheckConstraint("max_steps >= 1 AND max_steps <= 8", name="orchestration_max_steps"),
        sa.CheckConstraint("max_replans >= 0 AND max_replans <= 2", name="orchestration_max_replans"),
        sa.CheckConstraint("max_runtime_seconds >= 30 AND max_runtime_seconds <= 3600", name="orchestration_runtime_budget"),
        sa.CheckConstraint("deadline_at > created_at", name="orchestration_deadline_after_create"),
    )
    op.create_index("ix_orchestration_specs_task_id", "orchestration_specs", ["task_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_orchestration_specs_task_id", table_name="orchestration_specs")
    op.drop_table("orchestration_specs")
