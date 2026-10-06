"""建立 ToolCall 与一次性 Approval 当前状态投影。

Revision ID: 0003_tool_calls_and_approvals
Revises: 0002_step_projection

工具输入正文继续存入 task_payloads；投影只保存引用、哈希与授权绑定字段。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0003_tool_calls_and_approvals"
down_revision: Union[str, None] = "0002_step_projection"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """先创建 ToolCall，再创建引用它的 Approval。"""

    op.create_table(
        "tool_calls",
        sa.Column("tool_call_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("step_id", sa.String(length=64), nullable=False),
        sa.Column("tool_id", sa.String(length=96), nullable=False),
        sa.Column("tool_version", sa.String(length=32), nullable=False),
        sa.Column("input_schema_version", sa.Integer(), nullable=False),
        sa.Column("input_payload_ref", sa.String(length=64), nullable=False),
        sa.Column("parameter_hash", sa.String(length=64), nullable=False),
        sa.Column("resource_scope_json", sa.Text(), nullable=False),
        sa.Column("risk_level", sa.String(length=16), nullable=False),
        sa.Column("dry_run", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("worker_profile", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("task_version", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("approval_id", sa.String(length=64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("output_payload_ref", sa.String(length=64), nullable=True),
        sa.Column("error_code", sa.String(length=96), nullable=True),
        sa.CheckConstraint("dry_run IN (0, 1)", name="ck_tool_calls_tool_call_dry_run_boolean"),
        sa.CheckConstraint("input_schema_version >= 1", name="ck_tool_calls_tool_call_schema_version_positive"),
        sa.CheckConstraint("timeout_seconds >= 1", name="ck_tool_calls_tool_call_timeout_positive"),
        sa.CheckConstraint("task_version >= 1 AND version >= 1", name="ck_tool_calls_tool_call_versions_positive"),
        sa.ForeignKeyConstraint(["input_payload_ref"], ["task_payloads.payload_ref"], name="fk_tool_calls_input_payload_ref_task_payloads", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["step_id"], ["steps.step_id"], name="fk_tool_calls_step_id_steps", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], name="fk_tool_calls_task_id_tasks", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("tool_call_id", name="pk_tool_calls"),
        sa.UniqueConstraint("task_id", "idempotency_key", name="uq_tool_calls_task_idempotency"),
    )
    op.create_index("ix_tool_calls_task_id", "tool_calls", ["task_id"])
    op.create_index("ix_tool_calls_step_id", "tool_calls", ["step_id"])

    op.create_table(
        "approvals",
        sa.Column("approval_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("step_id", sa.String(length=64), nullable=False),
        sa.Column("tool_call_id", sa.String(length=64), nullable=False),
        sa.Column("tool_version", sa.String(length=32), nullable=False),
        sa.Column("task_version", sa.Integer(), nullable=False),
        sa.Column("parameter_hash", sa.String(length=64), nullable=False),
        sa.Column("resource_scope_hash", sa.String(length=64), nullable=False),
        sa.Column("risk_level", sa.String(length=16), nullable=False),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("issued_by", sa.String(length=128), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("nonce", sa.String(length=128), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.CheckConstraint("expires_at > issued_at", name="ck_approvals_approval_expiry_after_issue"),
        sa.CheckConstraint("task_version >= 1 AND version >= 1", name="ck_approvals_approval_versions_positive"),
        sa.ForeignKeyConstraint(["step_id"], ["steps.step_id"], name="fk_approvals_step_id_steps", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], name="fk_approvals_task_id_tasks", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tool_call_id"], ["tool_calls.tool_call_id"], name="fk_approvals_tool_call_id_tool_calls", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("approval_id", name="pk_approvals"),
        sa.UniqueConstraint("nonce", name="uq_approvals_nonce"),
        sa.UniqueConstraint("tool_call_id", name="uq_approvals_tool_call_id"),
    )
    op.create_index("ix_approvals_task_id", "approvals", ["task_id"])


def downgrade() -> None:
    """按外键依赖逆序删除授权与工具调用投影。"""

    op.drop_index("ix_approvals_task_id", table_name="approvals")
    op.drop_table("approvals")
    op.drop_index("ix_tool_calls_step_id", table_name="tool_calls")
    op.drop_index("ix_tool_calls_task_id", table_name="tool_calls")
    op.drop_table("tool_calls")
