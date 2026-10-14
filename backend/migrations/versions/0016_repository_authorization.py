"""Versioned scope grants and one-use repository invocation permits."""
from alembic import op
import sqlalchemy as sa

revision = "0016_repository_authorization"
down_revision = "0015_repository_budget"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "repository_scope_grants",
        sa.Column("grant_id", sa.String(64), primary_key=True),
        sa.Column("root_task_id", sa.String(64), sa.ForeignKey("repository_budget_accounts.root_task_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("body_json", sa.Text(), nullable=False),
        sa.Column("body_hash", sa.String(64), nullable=False),
        sa.Column("user_action_id", sa.String(128), nullable=False),
        sa.Column("issued_at_ms", sa.Integer(), nullable=False),
        sa.Column("expires_at_ms", sa.Integer(), nullable=False),
        sa.Column("revoked_at_ms", sa.Integer(), nullable=True),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.UniqueConstraint("root_task_id", "version", name="uq_repository_scope_grants_version"),
        sa.UniqueConstraint("root_task_id", "user_action_id", name="uq_repository_scope_grants_action"),
        sa.CheckConstraint("version >= 1 AND epoch >= 1", name="ck_repository_scope_grants_repository_scope_grant_versions"),
        sa.CheckConstraint("expires_at_ms > issued_at_ms", name="ck_repository_scope_grants_repository_scope_grant_expiry"),
    )
    op.create_table(
        "repository_invocation_permits",
        sa.Column("nonce", sa.String(64), primary_key=True),
        sa.Column("root_task_id", sa.String(64), sa.ForeignKey("repository_budget_accounts.root_task_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("grant_id", sa.String(64), sa.ForeignKey("repository_scope_grants.grant_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("request_id", sa.String(128), nullable=False),
        sa.Column("body_json", sa.Text(), nullable=False),
        sa.Column("body_hash", sa.String(64), nullable=False),
        sa.Column("issued_at_ms", sa.Integer(), nullable=False),
        sa.Column("expires_at_ms", sa.Integer(), nullable=False),
        sa.Column("consumed_at_ms", sa.Integer(), nullable=True),
        sa.UniqueConstraint("root_task_id", "request_id", name="uq_repository_invocation_permits_request"),
        sa.CheckConstraint("expires_at_ms > issued_at_ms", name="ck_repository_invocation_permits_repository_invocation_permit_expiry"),
    )


def downgrade():
    op.drop_table("repository_invocation_permits")
    op.drop_table("repository_scope_grants")
