"""增加记忆主题键、候选区和人工冲突审查记录。

Revision ID: 0011_memory_candidates
Revises: 0010_context_lifecycle
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0011_memory_candidates"
down_revision: Union[str, None] = "0010_context_lifecycle"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("memory_entries") as batch:
        batch.add_column(sa.Column("subject_key", sa.String(length=96), nullable=True))
        batch.create_index("ix_memory_entries_subject_key", ["subject_key"], unique=False)
    op.create_table(
        "memory_candidates",
        sa.Column("candidate_id", sa.String(length=64), primary_key=True),
        sa.Column("task_id", sa.String(length=64), sa.ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("subject_key", sa.String(length=96), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("content_payload_ref", sa.String(length=64), sa.ForeignKey("task_payloads.payload_ref", ondelete="RESTRICT"), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_ref", sa.String(length=256), nullable=True),
        sa.Column("confidence_millis", sa.Integer(), nullable=False),
        sa.Column("sensitivity", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("conflict_memory_ids_json", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("proposed_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewed_by", sa.String(length=128), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision", sa.String(length=32), nullable=True),
        sa.Column("decision_reason", sa.String(length=512), nullable=True),
        sa.Column("accepted_memory_id", sa.String(length=64), sa.ForeignKey("memory_entries.memory_id", ondelete="RESTRICT"), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("review_idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("review_request_hash", sa.String(length=64), nullable=True),
        sa.UniqueConstraint("task_id", "idempotency_key", name="uq_memory_candidates_task_idempotency"),
        sa.CheckConstraint("kind IN ('fact', 'preference', 'decision', 'constraint', 'summary')", name="memory_candidate_kind"),
        sa.CheckConstraint("confidence_millis >= 0 AND confidence_millis <= 1000", name="memory_candidate_confidence"),
        sa.CheckConstraint("sensitivity IN ('public', 'internal', 'private', 'restricted')", name="memory_candidate_sensitivity"),
        sa.CheckConstraint("status IN ('pending', 'accepted', 'rejected', 'expired')", name="memory_candidate_status"),
        sa.CheckConstraint("version >= 1", name="memory_candidate_version_positive"),
        sa.CheckConstraint("expires_at > created_at", name="memory_candidate_expiry"),
    )
    op.create_index("ix_memory_candidates_task_id", "memory_candidates", ["task_id"], unique=False)
    op.create_index("ix_memory_candidates_subject_key", "memory_candidates", ["subject_key"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_memory_candidates_subject_key", table_name="memory_candidates")
    op.drop_index("ix_memory_candidates_task_id", table_name="memory_candidates")
    op.drop_table("memory_candidates")
    with op.batch_alter_table("memory_entries") as batch:
        batch.drop_index("ix_memory_entries_subject_key")
        batch.drop_column("subject_key")
