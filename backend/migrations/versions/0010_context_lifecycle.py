"""为 Context Package 增加来源清单、保留期限和删除状态。

Revision ID: 0010_context_lifecycle
Revises: 0009_memory_context
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0010_context_lifecycle"
down_revision: Union[str, None] = "0009_memory_context"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # SQLite 的 ALTER TABLE 支持新增列；使用固定默认值兼容已经生成的 0009 数据。
    with op.batch_alter_table("context_packages") as batch:
        batch.add_column(sa.Column("source_manifest_json", sa.Text(), nullable=False, server_default="[]"))
        batch.add_column(sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("status", sa.String(length=24), nullable=False, server_default="available"))
        batch.add_column(sa.Column("deletion_idempotency_key", sa.String(length=128), nullable=True))
        batch.add_column(sa.Column("deletion_request_hash", sa.String(length=64), nullable=True))
    # 旧上下文按迁移时点保留 24 小时；后续新记录始终显式写入期限。
    op.execute("UPDATE context_packages SET expires_at = datetime(created_at, '+24 hours') WHERE expires_at IS NULL")
    with op.batch_alter_table("context_packages") as batch:
        batch.alter_column("expires_at", existing_type=sa.DateTime(timezone=True), nullable=False)
        batch.create_check_constraint("ck_context_packages_context_package_status", "status IN ('available', 'deleted', 'expired')")
        batch.create_check_constraint("ck_context_packages_context_package_expiry", "expires_at > created_at")


def downgrade() -> None:
    with op.batch_alter_table("context_packages") as batch:
        batch.drop_constraint("ck_context_packages_context_package_expiry", type_="check")
        batch.drop_constraint("ck_context_packages_context_package_status", type_="check")
        batch.drop_column("deletion_request_hash")
        batch.drop_column("deletion_idempotency_key")
        batch.drop_column("status")
        batch.drop_column("deleted_at")
        batch.drop_column("expires_at")
        batch.drop_column("source_manifest_json")
