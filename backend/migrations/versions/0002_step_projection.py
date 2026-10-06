"""建立有限计划的 Step 当前状态投影。

Revision ID: 0002_step_projection
Revises: 0001_task_event_store

Step 的事实变化继续追加到 task_events；本表只保存便于查询和恢复的当前状态。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0002_step_projection"
down_revision: Union[str, None] = "0001_task_event_store"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """创建 Step 投影及任务内顺序约束。"""

    op.create_table(
        "steps",
        sa.Column("step_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=96), nullable=False),
        sa.Column("acceptance_criteria_json", sa.Text(), nullable=False),
        sa.Column("dependency_ids_json", sa.Text(), nullable=False),
        sa.Column("input_refs_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint("attempt >= 0 AND max_attempts >= 1 AND attempt <= max_attempts", name="ck_steps_step_attempt_budget"),
        sa.CheckConstraint("ordinal >= 0", name="ck_steps_step_ordinal_nonnegative"),
        sa.CheckConstraint("timeout_seconds >= 1", name="ck_steps_step_timeout_positive"),
        sa.CheckConstraint("version >= 1", name="ck_steps_step_version_positive"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], name="fk_steps_task_id_tasks", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("step_id", name="pk_steps"),
        sa.UniqueConstraint("task_id", "ordinal", name="uq_steps_task_ordinal"),
    )
    op.create_index("ix_steps_task_id", "steps", ["task_id"])


def downgrade() -> None:
    """删除 Step 投影，不触碰既有任务事件历史。"""

    op.drop_index("ix_steps_task_id", table_name="steps")
    op.drop_table("steps")
