"""增加任务级验收结果，避免用单个工具成功冒充任务完成。

Revision ID: 0014_task_acceptance_result
Revises: 0013_orchestration_contract_binding
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0014_task_acceptance_result"
down_revision: Union[str, None] = "0013_orchestration_contract_binding"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "task_acceptance_results",
        sa.Column("acceptance_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("anchor_version", sa.Integer(), nullable=True),
        sa.Column("anchor_hash", sa.String(length=64), nullable=True),
        sa.Column("policy_version", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("result_payload_ref", sa.String(length=64), nullable=False),
        sa.Column("result_hash", sa.String(length=64), nullable=False),
        sa.Column("confirmed_by", sa.String(length=128), nullable=False),
        sa.Column("confirmation_source", sa.String(length=24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.CheckConstraint("status IN ('passed', 'failed', 'inconclusive')", name="ck_task_acceptance_results_task_acceptance_status"),
        sa.CheckConstraint("confirmation_source IN ('machine', 'human')", name="ck_task_acceptance_results_task_acceptance_source"),
        sa.ForeignKeyConstraint(["result_payload_ref"], ["task_payloads.payload_ref"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("acceptance_id"),
        sa.UniqueConstraint("task_id", name="uq_task_acceptance_results_task_id"),
    )


def downgrade() -> None:
    op.drop_table("task_acceptance_results")
