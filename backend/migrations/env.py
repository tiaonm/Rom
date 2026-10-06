"""Alembic 版本化迁移运行环境。"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from infrastructure.task_kernel_schema import metadata


config = context.config
if config.config_file_name is not None:
    # 嵌入后端时不能关闭 Uvicorn 与业务日志，否则启动失败没有可见原因。
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# 提供 metadata 后，未来可以使用 Alembic 的结构差异检查辅助生成迁移。
target_metadata = metadata


def run_migrations_offline() -> None:
    """离线生成 SQL，不建立真实数据库连接。"""

    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """连接数据库执行迁移，也支持测试注入已有连接。"""

    connectable = config.attributes.get("connection")
    owns_connection = connectable is None
    if connectable is None:
        connectable = engine_from_config(
            config.get_section(config.config_ini_section, {}),
            prefix="sqlalchemy.",
            poolclass=pool.NullPool,
        )

    if owns_connection:
        with connectable.connect() as connection:
            context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
            with context.begin_transaction():
                context.run_migrations()
    else:
        # 外部连接的生命周期由调用方负责，迁移环境不能擅自关闭。
        context.configure(connection=connectable, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
