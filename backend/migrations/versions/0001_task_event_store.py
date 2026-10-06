"""建立任务状态投影、不可变事件和可删除载荷。

Revision ID: 0001_task_event_store
Revises: None

迁移顺序不可随意调整：载荷先于任务创建，任务先于事件创建，最后才可
建立引用事件的幂等记录。SQLite 触发器负责在数据库层阻止事件改写。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0001_task_event_store"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """创建最小任务持久化结构及 append-only 防护。"""

    # 敏感内容与事件信封分离，允许删除内容而不破坏审计链。
    op.create_table(
        "task_payloads",
        sa.Column("payload_ref", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=True),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="available", nullable=False),
        sa.Column("sensitivity", sa.String(length=24), server_default="private", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('available', 'deleted', 'expired')", name="ck_task_payloads_payload_status"),
        sa.PrimaryKeyConstraint("payload_ref", name="pk_task_payloads"),
    )
    op.create_index("ix_task_payloads_task_id", "task_payloads", ["task_id"])

    # tasks 是当前状态投影；last_event_* 指向投影已消费的事件位置。
    op.create_table(
        "tasks",
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("goal_payload_ref", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("contract_version", sa.Integer(), nullable=False),
        sa.Column("current_step_id", sa.String(length=64), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("last_event_sequence", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_event_hash", sa.String(length=64), nullable=True),
        sa.CheckConstraint("last_event_sequence >= 0", name="ck_tasks_task_event_sequence_nonnegative"),
        sa.CheckConstraint("version >= 1", name="ck_tasks_task_version_positive"),
        sa.ForeignKeyConstraint(["goal_payload_ref"], ["task_payloads.payload_ref"], name="fk_tasks_goal_payload_ref_task_payloads", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("task_id", name="pk_tasks"),
    )

    # task_events 保存事实历史，任务内 sequence 唯一且必须从 1 开始。
    op.create_table(
        "task_events",
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=96), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_type", sa.String(length=32), nullable=False),
        sa.Column("actor_id", sa.String(length=128), nullable=False),
        sa.Column("correlation_id", sa.String(length=64), nullable=False),
        sa.Column("causation_id", sa.String(length=64), nullable=True),
        sa.Column("previous_hash", sa.String(length=64), nullable=True),
        sa.Column("payload_hash", sa.String(length=64), nullable=True),
        sa.Column("payload_ref", sa.String(length=64), nullable=True),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("envelope_hash", sa.String(length=64), nullable=False),
        sa.CheckConstraint("schema_version >= 1", name="ck_task_events_event_schema_version_positive"),
        sa.CheckConstraint("sequence >= 1", name="ck_task_events_event_sequence_positive"),
        sa.ForeignKeyConstraint(["payload_ref"], ["task_payloads.payload_ref"], name="fk_task_events_payload_ref_task_payloads", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], name="fk_task_events_task_id_tasks", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("event_id", name="pk_task_events"),
        sa.UniqueConstraint("task_id", "sequence", name="uq_task_events_task_sequence"),
    )
    op.create_index("ix_task_events_correlation_id", "task_events", ["correlation_id"])
    op.create_index("ix_task_events_task_id", "task_events", ["task_id"])

    # 幂等表保留首次执行快照，重试时不重新触发业务副作用。
    op.create_table(
        "idempotency_records",
        sa.Column("scope", sa.String(length=96), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("result_event_id", sa.String(length=64), nullable=False),
        sa.Column("result_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["result_event_id"], ["task_events.event_id"], name="fk_idempotency_records_result_event_id_task_events", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], name="fk_idempotency_records_task_id_tasks", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("scope", "idempotency_key", name="pk_idempotency_records"),
    )

    # 应用层只能 INSERT；即使绕开 TaskEventStore，数据库仍拒绝 UPDATE/DELETE。
    op.execute(
        "CREATE TRIGGER task_events_no_update BEFORE UPDATE ON task_events "
        "BEGIN SELECT RAISE(ABORT, 'task_events are append-only'); END"
    )
    op.execute(
        "CREATE TRIGGER task_events_no_delete BEFORE DELETE ON task_events "
        "BEGIN SELECT RAISE(ABORT, 'task_events are append-only'); END"
    )


def downgrade() -> None:
    """按外键依赖的逆序拆除本迁移创建的对象。"""

    # 先移除触发器，否则后续删除事件表时会遇到对象依赖。
    op.execute("DROP TRIGGER IF EXISTS task_events_no_delete")
    op.execute("DROP TRIGGER IF EXISTS task_events_no_update")
    op.drop_table("idempotency_records")
    op.drop_index("ix_task_events_task_id", table_name="task_events")
    op.drop_index("ix_task_events_correlation_id", table_name="task_events")
    op.drop_table("task_events")
    op.drop_table("tasks")
    op.drop_index("ix_task_payloads_task_id", table_name="task_payloads")
    op.drop_table("task_payloads")
