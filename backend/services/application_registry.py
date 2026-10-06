"""本地应用索引、用户偏好与哈希绑定信任记录。

信任项绑定应用路径及文件哈希，防止原可执行文件被替换后继续沿用旧授权。
应用启动仍需由调用方经过会话确认与安全沙箱。
"""

import hashlib
import json
from pathlib import Path, PureWindowsPath
from typing import Any, Callable, Dict, Optional


class ApplicationRegistry:
    """维护可发现应用、用户别名以及可撤销的本地信任状态。"""

    def __init__(
        self,
        preferences_path: Path,
        windows_automation_provider: Callable[[], Any],
        logger: Any,
    ) -> None:
        self.preferences_path = preferences_path
        self.windows_automation_provider = windows_automation_provider
        self.logger = logger

    @staticmethod
    def _defaults() -> Dict[str, Any]:
        return {"aliases": {}, "favorites": [], "manual_apps": {}, "allowed_apps": {}}

    def load_preferences(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.preferences_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return self._defaults()
            for key, default in self._defaults().items():
                data.setdefault(key, default)
            return data
        except (OSError, json.JSONDecodeError):
            return self._defaults()

    def save_preferences(self, preferences: Dict[str, Any]) -> None:
        self.preferences_path.parent.mkdir(parents=True, exist_ok=True)
        self.preferences_path.write_text(
            json.dumps(preferences, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def get_index(self) -> Dict[str, str]:
        windows_automation = self.windows_automation_provider()
        index = dict(windows_automation.scanner._load_application_index()) if windows_automation else {}
        for name, path in self.load_preferences().get("manual_apps", {}).items():
            candidate = Path(str(path))
            if candidate.is_file() and candidate.suffix.lower() == ".exe":
                index[name] = str(candidate)
        return index

    @staticmethod
    def application_id(name: str, path: str) -> str:
        """扫描名称可含中文；以名称和 Windows 路径绑定稳定 ASCII 标识，不授予信任。"""
        identity = json.dumps([str(name).casefold(), str(PureWindowsPath(path)).casefold()],
                              ensure_ascii=False, separators=(",", ":"))
        return "app-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()

    @staticmethod
    def calculate_sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def get_allowed(self, application: str) -> Optional[Dict[str, Any]]:
        requested = str(application or "").strip()
        if not requested:
            return None
        for name, entry in self.load_preferences().get("allowed_apps", {}).items():
            if not isinstance(entry, dict):
                continue
            path = Path(str(entry.get("path", "")))
            matches = {str(name).casefold(), path.name.casefold(), str(path).casefold(),
                       self.application_id(name, str(path))}
            if requested.casefold() not in matches or not path.is_file() or path.suffix.lower() != ".exe":
                continue
            try:
                if entry.get("sha256") and self.calculate_sha256(path) != entry["sha256"]:
                    self.logger.warning("已拒绝白名单软件：文件哈希已变化 %s", path)
                    return None
            except OSError:
                return None
            return {"name": str(name), **entry, "path": str(path)}
        return None

    def is_allowed(self, application: str) -> bool:
        return self.get_allowed(application) is not None

    def resolve_allowed(self, application: str) -> str:
        entry = self.get_allowed(application)
        return entry["path"] if entry else application
