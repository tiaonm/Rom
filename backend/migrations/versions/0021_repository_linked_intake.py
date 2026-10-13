"""Intake belongs to a task, which can reuse a stopped task's root account."""
from alembic import op

revision = '0021_repository_linked_intake'
down_revision = '0020_repository_intake'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('repository_intakes', naming_convention={
            'fk': 'fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s'}) as batch:
        batch.drop_constraint('fk_repository_intakes_root_task_id_repository_budget_accounts', type_='foreignkey')
        batch.create_foreign_key('fk_repository_intakes_root_task_id_tasks', 'tasks', ['root_task_id'], ['task_id'], ondelete='RESTRICT')


def downgrade():
    # Linked intakes cannot be downgraded into fresh accounts; the old FK
    # correctly refuses downgrade while such task rows remain.
    with op.batch_alter_table('repository_intakes') as batch:
        batch.drop_constraint('fk_repository_intakes_root_task_id_tasks', type_='foreignkey')
        batch.create_foreign_key('fk_repository_intakes_root_task_id_repository_budget_accounts',
            'repository_budget_accounts', ['root_task_id'], ['root_task_id'], ondelete='RESTRICT')
