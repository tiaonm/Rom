"""会话级文件路径授权策略。

所有文件 API 与聊天文件命令共享同一套路径解析规则，防止 ``..``、符号链接
或未经确认的外部盘符越过用户授予的根目录。
"""

from pathlib import Path

from fastapi import HTTPException

from runtime.permissions import file_operation_permissions


PROTECTED_SYSTEM_DIRECTORIES = {
    "windows", "program files", "program files (x86)", "programdata",
    "$recycle.bin", "system volume information", "recovery", "boot",
    "perflogs", "documents and settings", "msocache",
}
PROTECTED_SYSTEM_FILES = {"pagefile.sys", "hiberfil.sys", "swapfile.sys"}


class FileAccessPolicy:
    """解析并校验会话授权目录内的文件目标。"""

    @staticmethod
    def is_within(path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            return False

    @staticmethod
    def is_protected_system_path(path: Path) -> bool:
        if path.drive.lower() != "c:":
            return False
        try:
            parts = path.resolve(strict=False).relative_to(Path(path.anchor)).parts
        except ValueError:
            return True
        protected = PROTECTED_SYSTEM_DIRECTORIES.union(PROTECTED_SYSTEM_FILES)
        return bool(parts) and parts[0].casefold() in protected

    def authorized_target(self, session_id: str, relative_path: str = "") -> tuple[Path, Path]:
        root = file_operation_permissions.get(session_id)
        if root is None:
            raise HTTPException(status_code=403, detail="未获文件操作授权，请先在文件管理页授权目录")
        candidate = Path(relative_path or ".")
        if candidate.is_absolute() or any(part == ".." for part in candidate.parts):
            raise HTTPException(status_code=400, detail="路径必须是授权目录内的相对路径")
        target = (root / candidate).resolve(strict=False)
        if not self.is_within(target, root):
            raise HTTPException(status_code=403, detail="目标超出本次授权目录")
        if self.is_protected_system_path(target):
            raise HTTPException(status_code=403, detail="系统目录受保护，无法查看或操作")
        return root, target

    def authorized_destination(self, session_id: str, relative_path: str, name: str) -> tuple[Path, Path, Path]:
        root, parent = self.authorized_target(session_id, relative_path)
        if not parent.is_dir():
            raise HTTPException(status_code=404, detail="目标目录不存在")
        clean_name = Path(str(name or "")).name
        if not clean_name or clean_name in {".", ".."}:
            raise HTTPException(status_code=400, detail="目标名称无效")
        target = (parent / clean_name).resolve(strict=False)
        if not self.is_within(target, root) or self.is_protected_system_path(target):
            raise HTTPException(status_code=403, detail="目标超出授权范围或属于系统保护目录")
        return root, parent, target
