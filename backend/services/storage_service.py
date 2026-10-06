"""本地数据保留、清理、统计和备份服务。

本模块只处理存储策略和文件生命周期，不接触 HTTP 请求对象；删除动作必须
使用经过校验的固定目录，并由路由层完成用户确认和错误映射。
"""

import logging
import time
import urllib.parse
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict


STORAGE_RETENTION_OPTIONS = {1, 3, 7, 30, 180, 365}
DEFAULT_STORAGE_POLICY = {
    "retention_days": 365,
    "capture_retention_hours": 24,
    "network_trend_minutes": 15,
}


class StorageService:
    """封装存储策略逻辑，不依赖 FastAPI 或 ``main.py``。"""

    def __init__(
        self,
        *,
        settings: Any,
        data_access_provider: Callable[[], Any],
        security_sandbox_provider: Callable[[], Any],
        packet_capture_sessions_provider: Callable[[], Dict[str, Dict[str, Any]]],
        local_data_directory_provider: Callable[[], Path],
        captures_directory_provider: Callable[[], Path],
        application_preferences_path: Path,
        logger: logging.Logger,
    ) -> None:
        self.settings = settings
        self._data_access_provider = data_access_provider
        self._security_sandbox_provider = security_sandbox_provider
        self._packet_capture_sessions_provider = packet_capture_sessions_provider
        self._local_data_directory_provider = local_data_directory_provider
        self._captures_directory_provider = captures_directory_provider
        self.application_preferences_path = application_preferences_path
        self.logger = logger

    @property
    def data_access(self):
        return self._data_access_provider()

    def get_policy(self) -> Dict[str, int]:
        saved = self.data_access.get_settings("storage_policy") if self.data_access else {}
        retention_days = int(saved.get("retention_days", DEFAULT_STORAGE_POLICY["retention_days"]))
        capture_hours = int(saved.get("capture_retention_hours", DEFAULT_STORAGE_POLICY["capture_retention_hours"]))
        if retention_days not in STORAGE_RETENTION_OPTIONS:
            retention_days = DEFAULT_STORAGE_POLICY["retention_days"]
        if not 1 <= capture_hours <= 24 * 30:
            capture_hours = DEFAULT_STORAGE_POLICY["capture_retention_hours"]
        return {
            **DEFAULT_STORAGE_POLICY,
            "retention_days": retention_days,
            "capture_retention_hours": capture_hours,
        }

    def save_policy(self, retention_days: int, capture_retention_hours: int) -> Dict[str, int]:
        if retention_days not in STORAGE_RETENTION_OPTIONS:
            raise ValueError("不支持的记录保留期限")
        if not 1 <= capture_retention_hours <= 24 * 30:
            raise ValueError("抓包保留时间应在 1 小时到 30 天之间")
        policy = {
            **DEFAULT_STORAGE_POLICY,
            "retention_days": retention_days,
            "capture_retention_hours": capture_retention_hours,
        }
        if not self.data_access or not self.data_access.save_settings("storage_policy", policy):
            raise RuntimeError("存储策略保存失败")
        return policy

    @staticmethod
    def directory_size(path: Path) -> int:
        if not path.exists():
            return 0
        return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())

    def remove_expired_captures(self, retention_hours: int) -> int:
        cutoff = time.time() - retention_hours * 3600
        active_paths = {
            str(item.get("path"))
            for item in self._packet_capture_sessions_provider().values()
            if item.get("process") and item["process"].poll() is None
        }
        deleted = 0
        for capture in self._captures_directory_provider().glob("*.pcapng"):
            if str(capture) in active_paths or capture.stat().st_mtime >= cutoff:
                continue
            try:
                capture.unlink()
                deleted += 1
            except OSError as exc:
                self.logger.warning("Unable to remove expired capture %s: %s", capture, exc)
        return deleted

    def apply_retention(self, retention_days: int = 365, capture_retention_hours: int = 24) -> Dict[str, int]:
        if not self.data_access:
            return {
                "audit_logs": 0,
                "automation_history": 0,
                "security_events": 0,
                "captures": 0,
            }
        cutoff = datetime.utcnow() - timedelta(days=retention_days)
        deleted = self.data_access.purge_history_before(cutoff)
        deleted["captures"] = self.remove_expired_captures(capture_retention_hours)
        if any(deleted.values()):
            self.data_access.vacuum_sqlite()
        return deleted

    def summary(self) -> Dict[str, Any]:
        data_dir = self._local_data_directory_provider()
        database_path = Path(
            urllib.parse.unquote(self.settings.database_url.removeprefix("sqlite:///"))
        )
        capture_dir = self._captures_directory_provider()
        return {
            "database_path": str(database_path),
            "database_bytes": database_path.stat().st_size if database_path.exists() else 0,
            "capture_bytes": self.directory_size(capture_dir),
            "capture_files": len(list(capture_dir.glob("*.pcapng"))),
            "data_directory": str(data_dir),
            "counts": self.data_access.get_storage_counts(),
            "policy": self.get_policy(),
        }

    def cleanup(self, retention_days: int, capture_retention_hours: int) -> Dict[str, int]:
        self.save_policy(retention_days, capture_retention_hours)
        deleted = self.apply_retention(retention_days, capture_retention_hours)
        sandbox = self._security_sandbox_provider()
        if sandbox:
            sandbox.audit_operation(
                "storage_cleanup",
                True,
                f"清理过期本地数据：记录保留 {retention_days} 天，抓包保留 {capture_retention_hours} 小时",
                {
                    "audit_retention_days": retention_days,
                    "capture_retention_hours": capture_retention_hours,
                    "deleted_audit_records": deleted.get("audit_logs", 0),
                    "deleted_security_events": deleted.get("security_events", 0),
                    "deleted_capture_files": deleted.get("captures", 0),
                },
            )
        return deleted

    def create_backup(self) -> Path:
        database_path = Path(
            urllib.parse.unquote(self.settings.database_url.removeprefix("sqlite:///"))
        )
        backup_dir = self._local_data_directory_provider() / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_path = backup_dir / f"astracore-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
        with zipfile.ZipFile(backup_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            if database_path.exists():
                archive.write(database_path, arcname="chao_kong.db")
            if self.application_preferences_path.exists():
                archive.write(
                    self.application_preferences_path,
                    arcname="application_preferences.json",
                )
        return backup_path
