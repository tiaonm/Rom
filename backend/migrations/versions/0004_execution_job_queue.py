"""建立可恢复的 Worker 执行任务队列。

Revision ID: 0004_execution_job_queue
Revises: 0003_tool_calls_and_approvals

租约令牌只保存 SHA-256；队列不保存工具输入正文，也不直接执行副作用。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0004_execution_job_queue"
down_revision: Union[str, None] = "0003_tool_calls_and_approvals"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """创建带租约、重试预算和恢复时间的执行队列。"""

    op.create_table(
        "execution_jobs",
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("step_id", sa.String(length=64), nullable=False),
        sa.Column("tool_call_id", sa.String(length=64), nullable=False),
        sa.Column("worker_profile", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("leased_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token_hash", sa.String(length=64), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("last_error_code", sa.String(length=96), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("attempt >= 0 AND max_attempts >= 1 AND attempt <= max_attempts", name="ck_execution_jobs_execution_job_attempt_budget"),
        sa.CheckConstraint("version >= 1", name="ck_execution_jobs_execution_job_version_positive"),
        sa.ForeignKeyConstraint(["step_id"], ["steps.step_id"], name="fk_execution_jobs_step_id_steps", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], name="fk_execution_jobs_task_id_tasks", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tool_call_id"], ["tool_calls.tool_call_id"], name="fk_execution_jobs_tool_call_id_tool_calls", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("job_id", name="pk_execution_jobs"),
        sa.UniqueConstraint("tool_call_id", name="uq_execution_jobs_tool_call_id"),
    )
    op.create_index("ix_execution_jobs_task_id", "execution_jobs", ["task_id"])
    op.create_index("ix_execution_jobs_worker_profile", "execution_jobs", ["worker_profile"])


def downgrade() -> None:
    """删除执行队列，不修改既有任务事件。"""

    op.drop_index("ix_execution_jobs_worker_profile", table_name="execution_jobs")
    op.drop_index("ix_execution_jobs_task_id", table_name="execution_jobs")
    op.drop_table("execution_jobs")
