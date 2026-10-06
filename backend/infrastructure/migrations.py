"""后端调用 Alembic 迁移的统一入口。"""

from pathlib import Path

from alembic import command
from alembic.config import Config


BACKEND_ROOT = Path(__file__).resolve().parents[1]


def upgrade_database(database_url: str, revision: str = "head") -> None:
    """把指定数据库升级到目标版本；测试可传入独立临时数据库。"""

    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    # Alembic 使用 ConfigParser，URL 中的百分号必须转义后再写入配置。
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    command.upgrade(config, revision)
