"""Durable repository budget accounts and operations; no dispatch endpoint."""
from alembic import op
import sqlalchemy as sa

revision = "0015_repository_budget"
down_revision = "0014_task_acceptance_result"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "repository_budget_accounts",
        sa.Column("root_task_id", sa.String(64), sa.ForeignKey("tasks.task_id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("limits_json", sa.Text(), nullable=False),
        sa.Column("currency", sa.String(16), nullable=False),
        sa.Column("created_request_hash", sa.String(64), nullable=False),
        sa.Column("started_at_ms", sa.Integer(), nullable=False),
        sa.Column("deadline_ms", sa.Integer(), nullable=False),
        sa.Column("last_observed_ms", sa.Integer(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("blocked_reason", sa.String(64), nullable=True),
        sa.CheckConstraint("version >= 1 AND epoch >= 1", name="ck_repository_budget_accounts_repository_budget_versions"),
        sa.CheckConstraint("deadline_ms > started_at_ms", name="ck_repository_budget_accounts_repository_budget_deadline"),
    )
    op.create_table(
        "repository_budget_operations",
        sa.Column("root_task_id", sa.String(64), sa.ForeignKey("repository_budget_accounts.root_task_id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("request_id", sa.String(128), primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("binding_json", sa.Text(), nullable=False),
        sa.Column("reserved_json", sa.Text(), nullable=False),
        sa.Column("actual_json", sa.Text(), nullable=True),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("timeout_ms", sa.Integer(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("resolution_hash", sa.String(64), nullable=True),
        sa.Column("actual_unknown", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("state IN ('reserved', 'dispatched', 'unknown', 'released', 'settled', 'abandoned')", name="ck_repository_budget_operations_repository_budget_operation_state"),
        sa.CheckConstraint("timeout_ms > 0 AND epoch >= 1", name="ck_repository_budget_operations_repository_budget_operation_bounds"),
        sa.CheckConstraint("actual_unknown IN (0, 1)", name="ck_repository_budget_operations_repository_budget_actual_unknown"),
    )
    # Even a second writer bypassing the Python service cannot create two active actions.
    op.create_index("uq_repository_budget_active", "repository_budget_operations", ["root_task_id"],
                    unique=True, sqlite_where=sa.text("state IN ('reserved', 'dispatched', 'unknown')"))


def downgrade():
    op.drop_table("repository_budget_operations")
    op.drop_table("repository_budget_accounts")
