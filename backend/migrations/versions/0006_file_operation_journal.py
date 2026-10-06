"""建立逐文件操作日志投影。

Revision ID: 0006_file_operation_journal
Revises: 0005_verification_results

日志投影保存恢复所需的非敏感指纹；每次状态变化仍追加到 task_events，形成
不可改写的逐文件事实历史。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0006_file_operation_journal"
down_revision: Union[str, None] = "0005_verification_results"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "file_operation_journal",
        sa.Column("operation_id", sa.String(length=64), nullable=False),
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("tool_call_id", sa.String(length=64), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("source_path_hash", sa.String(length=64), nullable=False),
        sa.Column("destination_path_hash", sa.String(length=64), nullable=False),
        sa.Column("source_size", sa.Integer(), nullable=False),
        sa.Column("source_mtime_ns", sa.String(length=32), nullable=False),
        sa.Column("created_parent_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("error_code", sa.String(length=96), nullable=True),
        sa.Column("prepared_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("moved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rolled_back_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint("created_parent_count >= 0", name="ck_file_operation_journal_file_operation_created_parent_nonnegative"),
        sa.CheckConstraint("ordinal >= 0", name="ck_file_operation_journal_file_operation_ordinal_nonnegative"),
        sa.CheckConstraint("source_size >= 0", name="ck_file_operation_journal_file_operation_source_size_nonnegative"),
        sa.CheckConstraint("status IN ('prepared', 'moved', 'rolled_back', 'rollback_failed', 'needs_attention')", name="ck_file_operation_journal_file_operation_status"),
        sa.CheckConstraint("version >= 1", name="ck_file_operation_journal_file_operation_version_positive"),
        sa.ForeignKeyConstraint(["job_id"], ["execution_jobs.job_id"], name="fk_file_operation_journal_job_id_execution_jobs", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], name="fk_file_operation_journal_task_id_tasks", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tool_call_id"], ["tool_calls.tool_call_id"], name="fk_file_operation_journal_tool_call_id_tool_calls", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("operation_id", name="pk_file_operation_journal"),
        sa.UniqueConstraint("job_id", "ordinal", name="uq_file_operation_journal_job_ordinal"),
    )
    op.create_index("ix_file_operation_journal_job_id", "file_operation_journal", ["job_id"])
    op.create_index("ix_file_operation_journal_task_id", "file_operation_journal", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_file_operation_journal_task_id", table_name="file_operation_journal")
    op.drop_index("ix_file_operation_journal_job_id", table_name="file_operation_journal")
    op.drop_table("file_operation_journal")
