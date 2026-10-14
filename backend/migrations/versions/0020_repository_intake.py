"""Persist local project intake bindings; source bodies stay in deletable payloads."""
from alembic import op
import sqlalchemy as sa

revision = '0020_repository_intake'
down_revision = '0019_repository_actions'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('repository_intakes',
        sa.Column('root_task_id', sa.String(64), sa.ForeignKey('repository_budget_accounts.root_task_id', ondelete='RESTRICT'), primary_key=True),
        sa.Column('payload_ref', sa.String(64), sa.ForeignKey('task_payloads.payload_ref', ondelete='RESTRICT'), nullable=False),
        sa.Column('manifest_sha256', sa.String(64), nullable=False),
        sa.Column('acceptance_sha256', sa.String(64), nullable=False),
        sa.Column('completed_at_ms', sa.Integer(), nullable=False))


def downgrade():
    op.drop_table('repository_intakes')
