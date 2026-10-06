"""建立可信进程启动日志。

Revision ID: 0007_process_launch_journal
Revises: 0006_file_operation_journal

日志保存启动恢复和独立验证需要的非敏感身份信息；完整可执行路径仍只位于
可删除的工具输入载荷中。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0007_process_launch_journal"
down_revision: Union[str, None] = "0006_file_operation_journal"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "process_launch_journal",
        sa.Column("launch_id", sa.String(length=64), nullable=False),
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("tool_call_id", sa.String(length=64), nullable=False),
        sa.Column("application_id", sa.String(length=96), nullable=False),
        sa.Column("executable_path_hash", sa.String(length=64), nullable=False),
        sa.Column("executable_sha256", sa.String(length=64), nullable=False),
        sa.Column("arguments_hash", sa.String(length=64), nullable=False),
        sa.Column("baseline_pids_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("pid", sa.Integer(), nullable=True),
        sa.Column("process_create_time", sa.String(length=32), nullable=True),
        sa.Column("error_code", sa.String(length=96), nullable=True),
        sa.Column("prepared_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint("pid IS NULL OR pid > 0", name="ck_process_launch_journal_process_launch_pid_positive"),
        sa.CheckConstraint("status IN ('prepared', 'started', 'start_failed', 'needs_attention')", name="ck_process_launch_journal_process_launch_status"),
        sa.CheckConstraint("version >= 1", name="ck_process_launch_journal_process_launch_version_positive"),
        sa.ForeignKeyConstraint(["job_id"], ["execution_jobs.job_id"], name="fk_process_launch_journal_job_id_execution_jobs", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], name="fk_process_launch_journal_task_id_tasks", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tool_call_id"], ["tool_calls.tool_call_id"], name="fk_process_launch_journal_tool_call_id_tool_calls", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("launch_id", name="pk_process_launch_journal"),
        sa.UniqueConstraint("job_id", name="uq_process_launch_journal_job_id"),
        sa.UniqueConstraint("tool_call_id", name="uq_process_launch_journal_tool_call_id"),
    )
    op.create_index("ix_process_launch_journal_job_id", "process_launch_journal", ["job_id"])
    op.create_index("ix_process_launch_journal_task_id", "process_launch_journal", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_process_launch_journal_task_id", table_name="process_launch_journal")
    op.drop_index("ix_process_launch_journal_job_id", table_name="process_launch_journal")
    op.drop_table("process_launch_journal")
