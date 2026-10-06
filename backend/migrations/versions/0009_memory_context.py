"""建立最小 Memory Ledger 与 Context Package。

Revision ID: 0009_memory_context
Revises: 0008_task_anchors
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0009_memory_context"
down_revision: Union[str, None] = "0008_task_anchors"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "memory_entries",
        sa.Column("memory_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("content_payload_ref", sa.String(length=64), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_ref", sa.String(length=256), nullable=True),
        sa.Column("confidence_millis", sa.Integer(), nullable=False),
        sa.Column("sensitivity", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("supersedes_memory_id", sa.String(length=64), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("deletion_idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("deletion_request_hash", sa.String(length=64), nullable=True),
        sa.CheckConstraint("kind IN ('fact', 'preference', 'decision', 'constraint', 'summary')", name="ck_memory_entries_memory_entry_kind"),
        sa.CheckConstraint("confidence_millis >= 0 AND confidence_millis <= 1000", name="ck_memory_entries_memory_entry_confidence"),
        sa.CheckConstraint("sensitivity IN ('public', 'internal', 'private', 'restricted')", name="ck_memory_entries_memory_entry_sensitivity"),
        sa.CheckConstraint("status IN ('available', 'superseded', 'deleted')", name="ck_memory_entries_memory_entry_status"),
        sa.CheckConstraint("version >= 1", name="ck_memory_entries_memory_entry_version_positive"),
        sa.ForeignKeyConstraint(["content_payload_ref"], ["task_payloads.payload_ref"], name="fk_memory_entries_content_payload_ref_task_payloads", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["supersedes_memory_id"], ["memory_entries.memory_id"], name="fk_memory_entries_supersedes_memory_id_memory_entries", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], name="fk_memory_entries_task_id_tasks", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("memory_id", name="pk_memory_entries"),
        sa.UniqueConstraint("task_id", "idempotency_key", name="uq_memory_entries_task_idempotency"),
    )
    op.create_index("ix_memory_entries_task_id", "memory_entries", ["task_id"])

    op.create_table(
        "context_packages",
        sa.Column("context_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("task_version", sa.Integer(), nullable=False),
        sa.Column("anchor_version", sa.Integer(), nullable=True),
        sa.Column("compiler_version", sa.String(length=32), nullable=False),
        sa.Column("purpose", sa.String(length=64), nullable=False),
        sa.Column("max_chars", sa.Integer(), nullable=False),
        sa.Column("actual_chars", sa.Integer(), nullable=False),
        sa.Column("memory_ids_json", sa.Text(), nullable=False),
        sa.Column("content_payload_ref", sa.String(length=64), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("task_version >= 1", name="ck_context_packages_context_package_task_version_positive"),
        sa.CheckConstraint("anchor_version IS NULL OR anchor_version >= 1", name="ck_context_packages_context_package_anchor_version_positive"),
        sa.CheckConstraint("max_chars >= 512 AND actual_chars >= 0 AND actual_chars <= max_chars", name="ck_context_packages_context_package_size"),
        sa.ForeignKeyConstraint(["content_payload_ref"], ["task_payloads.payload_ref"], name="fk_context_packages_content_payload_ref_task_payloads", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], name="fk_context_packages_task_id_tasks", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("context_id", name="pk_context_packages"),
        sa.UniqueConstraint("task_id", "idempotency_key", name="uq_context_packages_task_idempotency"),
    )
    op.create_index("ix_context_packages_task_id", "context_packages", ["task_id"])

    op.create_table(
        "memory_usage",
        sa.Column("usage_id", sa.String(length=64), nullable=False),
        sa.Column("memory_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("context_id", sa.String(length=64), nullable=False),
        sa.Column("purpose", sa.String(length=64), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["context_id"], ["context_packages.context_id"], name="fk_memory_usage_context_id_context_packages", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["memory_id"], ["memory_entries.memory_id"], name="fk_memory_usage_memory_id_memory_entries", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], name="fk_memory_usage_task_id_tasks", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("usage_id", name="pk_memory_usage"),
    )
    op.create_index("ix_memory_usage_memory_id", "memory_usage", ["memory_id"])
    op.create_index("ix_memory_usage_task_id", "memory_usage", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_memory_usage_task_id", table_name="memory_usage")
    op.drop_index("ix_memory_usage_memory_id", table_name="memory_usage")
    op.drop_table("memory_usage")
    op.drop_index("ix_context_packages_task_id", table_name="context_packages")
    op.drop_table("context_packages")
    op.drop_index("ix_memory_entries_task_id", table_name="memory_entries")
    op.drop_table("memory_entries")
