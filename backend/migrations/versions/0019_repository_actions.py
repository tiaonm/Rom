"""Dynamic append-only action identities and single executor claim."""
from alembic import op
import sqlalchemy as sa

revision = '0019_repository_actions'
down_revision = '0018_repository_lifecycle'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('repository_actions',
        sa.Column('root_task_id', sa.String(64), sa.ForeignKey('repository_budget_accounts.root_task_id', ondelete='RESTRICT'), primary_key=True),
        sa.Column('request_id', sa.String(128), primary_key=True),
        sa.Column('step_id', sa.String(64), sa.ForeignKey('steps.step_id', ondelete='RESTRICT'), nullable=False, unique=True),
        sa.Column('tool_call_id', sa.String(64), sa.ForeignKey('tool_calls.tool_call_id', ondelete='RESTRICT'), nullable=True, unique=True),
        sa.Column('kind', sa.String(32), nullable=False),
        sa.Column('executor_claimed_at_ms', sa.Integer(), nullable=True))


def downgrade():
    op.drop_table('repository_actions')
