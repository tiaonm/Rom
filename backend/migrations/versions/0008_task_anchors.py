"""建立版本化任务锚点。

Revision ID: 0008_task_anchors
Revises: 0007_process_launch_journal
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0008_task_anchors"
down_revision: Union[str, None] = "0007_process_launch_journal"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "task_anchors",
        sa.Column("anchor_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("frame_payload_ref", sa.String(length=64), nullable=False),
        sa.Column("contract_payload_ref", sa.String(length=64), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_task_anchors_task_anchor_version_positive"),
        sa.ForeignKeyConstraint(["contract_payload_ref"], ["task_payloads.payload_ref"], name="fk_task_anchors_contract_payload_ref_task_payloads", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["frame_payload_ref"], ["task_payloads.payload_ref"], name="fk_task_anchors_frame_payload_ref_task_payloads", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], name="fk_task_anchors_task_id_tasks", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("anchor_id", name="pk_task_anchors"),
        sa.UniqueConstraint("task_id", "idempotency_key", name="uq_task_anchors_task_idempotency"),
        sa.UniqueConstraint("task_id", "version", name="uq_task_anchors_task_version"),
    )
    op.create_index("ix_task_anchors_task_id", "task_anchors", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_task_anchors_task_id", table_name="task_anchors")
    op.drop_table("task_anchors")
