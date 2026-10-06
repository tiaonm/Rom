"""为可信编排绑定任务锚点和确定性规则。

Revision ID: 0013_orchestration_contract_binding
Revises: 0012_trusted_orchestration
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0013_orchestration_contract_binding"
down_revision: Union[str, None] = "0012_trusted_orchestration"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 新字段允许 NULL，确保已存在的 0012 规格可以平滑升级；
    # 新建规格由应用层强制写入 policy_version/rules_hash。
    op.add_column("orchestration_specs", sa.Column("anchor_version", sa.Integer(), nullable=True))
    op.add_column("orchestration_specs", sa.Column("anchor_hash", sa.String(length=64), nullable=True))
    op.add_column("orchestration_specs", sa.Column("policy_version", sa.String(length=32), nullable=True))
    op.add_column("orchestration_specs", sa.Column("rules_hash", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("orchestration_specs", "rules_hash")
    op.drop_column("orchestration_specs", "policy_version")
    op.drop_column("orchestration_specs", "anchor_hash")
    op.drop_column("orchestration_specs", "anchor_version")
