"""Durable repository control commands and shared-account task links."""
from alembic import op
import sqlalchemy as sa

revision = '0017_repository_recovery'
down_revision = '0016_repository_authorization'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('repository_control_commands',
        sa.Column('root_task_id', sa.String(64), sa.ForeignKey('repository_budget_accounts.root_task_id', ondelete='RESTRICT'), primary_key=True),
        sa.Column('user_action_id', sa.String(128), primary_key=True),
        sa.Column('kind', sa.String(32), nullable=False),
        sa.Column('request_hash', sa.String(64), nullable=False),
        sa.Column('payload_ref', sa.String(64), sa.ForeignKey('task_payloads.payload_ref', ondelete='RESTRICT'), nullable=False),
        sa.Column('result_json', sa.Text(), nullable=False),
        sa.Column('observed_at_ms', sa.Integer(), nullable=False))
    op.create_table('repository_task_links',
        sa.Column('task_id', sa.String(64), sa.ForeignKey('tasks.task_id', ondelete='RESTRICT'), primary_key=True),
        sa.Column('root_task_id', sa.String(64), sa.ForeignKey('repository_budget_accounts.root_task_id', ondelete='RESTRICT'), nullable=False),
        sa.Column('user_action_id', sa.String(128), nullable=False),
        sa.Column('created_at_ms', sa.Integer(), nullable=False),
        sa.UniqueConstraint('root_task_id', 'user_action_id', name='uq_repository_task_link_action'))


def downgrade():
    op.drop_table('repository_task_links')
    op.drop_table('repository_control_commands')
