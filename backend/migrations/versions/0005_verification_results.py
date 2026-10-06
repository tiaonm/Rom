"""建立独立验证结果和 Evidence Package 引用。

Revision ID: 0005_verification_results
Revises: 0004_execution_job_queue

验证元数据不可修改；可能含敏感信息的证据正文存放在 task_payloads，因而可以
按隐私删除策略擦除而不改写审计事实。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0005_verification_results"
down_revision: Union[str, None] = "0004_execution_job_queue"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """创建验证投影，并用 SQLite 触发器保证记录只能追加。"""

    op.create_table(
        "verification_results",
        sa.Column("verification_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("step_id", sa.String(length=64), nullable=False),
        sa.Column("tool_call_id", sa.String(length=64), nullable=False),
        sa.Column("verifier_id", sa.String(length=96), nullable=False),
        sa.Column("verifier_version", sa.String(length=32), nullable=False),
        sa.Column("criteria_version", sa.Integer(), nullable=False),
        sa.Column("verdict", sa.String(length=24), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observations_json", sa.Text(), nullable=False),
        sa.Column("evidence_refs_json", sa.Text(), nullable=False),
        sa.Column("failure_codes_json", sa.Text(), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.CheckConstraint("criteria_version >= 1", name="ck_verification_results_verification_criteria_version_positive"),
        sa.CheckConstraint("verdict IN ('passed', 'failed', 'inconclusive')", name="ck_verification_results_verification_verdict"),
        sa.ForeignKeyConstraint(["step_id"], ["steps.step_id"], name="fk_verification_results_step_id_steps", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], name="fk_verification_results_task_id_tasks", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tool_call_id"], ["tool_calls.tool_call_id"], name="fk_verification_results_tool_call_id_tool_calls", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("verification_id", name="pk_verification_results"),
        sa.UniqueConstraint("tool_call_id", name="uq_verification_results_tool_call_id"),
    )
    op.create_index("ix_verification_results_task_id", "verification_results", ["task_id"])
    op.execute(
        "CREATE TRIGGER verification_results_no_update BEFORE UPDATE ON verification_results "
        "BEGIN SELECT RAISE(ABORT, 'verification results are append-only'); END"
    )
    op.execute(
        "CREATE TRIGGER verification_results_no_delete BEFORE DELETE ON verification_results "
        "BEGIN SELECT RAISE(ABORT, 'verification results are append-only'); END"
    )


def downgrade() -> None:
    """删除验证投影；不会主动删除共享载荷层中的证据墓碑。"""

    op.execute("DROP TRIGGER IF EXISTS verification_results_no_delete")
    op.execute("DROP TRIGGER IF EXISTS verification_results_no_update")
    op.drop_index("ix_verification_results_task_id", table_name="verification_results")
    op.drop_table("verification_results")
