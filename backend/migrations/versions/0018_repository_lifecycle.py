"""Repository profile projection; legacy task status semantics are unchanged."""
from alembic import op
import sqlalchemy as sa

revision = '0018_repository_lifecycle'
down_revision = '0017_repository_recovery'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('repository_task_projections',
        sa.Column('task_id', sa.String(64), sa.ForeignKey('tasks.task_id', ondelete='RESTRICT'), primary_key=True),
        sa.Column('root_account_id', sa.String(64), sa.ForeignKey('repository_budget_accounts.root_task_id', ondelete='RESTRICT'), nullable=False),
        sa.Column('state', sa.String(32), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('checkpoint_id', sa.String(64), nullable=False),
        sa.Column('cancel_requested', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('reason_code', sa.String(96), nullable=True),
        sa.Column('updated_at_ms', sa.Integer(), nullable=False),
        sa.CheckConstraint('version >= 1', name='ck_repository_task_projections_repository_projection_version'),
        sa.CheckConstraint('cancel_requested IN (0, 1)', name='ck_repository_task_projections_repository_projection_cancel'))


def downgrade():
    op.drop_table('repository_task_projections')
