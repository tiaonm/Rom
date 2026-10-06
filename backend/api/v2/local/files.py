"""会话级文件管理 HTTP 接口。

路由只处理传输层；路径授权策略和审计回调由应用装配根显式注入。所有目标
路径必须先限制在用户授权根目录，不能因前端传入绝对路径而绕过策略。
"""

from pathlib import Path
import shutil
import time
from typing import Any, Callable

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from runtime.permissions import (
    file_operation_permissions,
    network_search_permissions,
    pending_application_permissions,
    pending_file_deletions,
    pending_gui_actions,
    session_application_permissions,
)


class FilePermissionGrantRequest(BaseModel):
    session_id: str
    root_path: str
    allow_external_drive: bool = False


def create_file_router(
    *,
    local_task_runtime: Any,
    security_sandbox_provider: Callable[[], Any],
    file_policy: Any,
    record_file_automation: Callable[[str, dict[str, Any], str, str, float], None],
    network_permission_status: Callable[[str], dict] = lambda session: {'granted': False},
) -> APIRouter:
    """创建文件路由，并让全部读写操作共享同一会话路径策略。"""

    router = APIRouter()
    authorized_target = file_policy.authorized_target
    authorized_destination = file_policy.authorized_destination
    is_within = file_policy.is_within
    is_protected_system_path = file_policy.is_protected_system_path

    @router.post("/api/v2/permissions/file_operations/grant")
    async def grant_file_operations(request: FilePermissionGrantRequest):
        root = Path(request.root_path).expanduser().resolve(strict=False)
        user_home = Path.home().resolve()
        if not request.session_id.strip() or not root.is_dir():
            raise HTTPException(status_code=400, detail="会话或授权目录无效")
        is_drive_root = root.drive.lower() in {"c:", "d:"} and root == Path(root.anchor)
        if not is_within(root, user_home) and not (request.allow_external_drive and is_drive_root):
            raise HTTPException(status_code=403, detail="仅可授权当前用户目录；C、D 盘根目录需在文件管理页明确选择并授权")
        file_operation_permissions[request.session_id] = root
        return {"code": 200, "message": "本次会话已获得文件操作权限", "data": {"root_path": str(root)}}

    @router.get("/api/v2/file_operations/drives")
    async def get_file_manager_drives():
        drives = []
        for drive_path, label in ((Path("C:/"), "C 盘"), (Path("D:/"), "D 盘")):
            if not drive_path.is_dir():
                continue
            try:
                usage = shutil.disk_usage(drive_path)
                drives.append({"path": str(drive_path), "label": label, "total": usage.total, "used": usage.used, "free": usage.free})
            except OSError:
                continue
        return {"code": 200, "message": "读取磁盘空间成功", "data": drives}

    @router.get("/api/v2/file_operations/list")
    async def list_authorized_files(session_id: str, path: str = ""):
        root, directory = authorized_target(session_id, path)
        if not directory.is_dir():
            raise HTTPException(status_code=404, detail="目录不存在")
        try:
            entries = []
            for entry in sorted(directory.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower())):
                if is_protected_system_path(entry):
                    continue
                try:
                    stat = entry.stat()
                    entries.append({
                        "key": str(entry.relative_to(root)), "name": entry.name,
                        "is_directory": entry.is_dir(), "size": 0 if entry.is_dir() else stat.st_size,
                        "modified": stat.st_mtime,
                    })
                except OSError:
                    continue
            usage = shutil.disk_usage(directory)
            relative_directory = directory.relative_to(root)
            return {"code": 200, "message": "读取文件列表成功", "data": {
                "root_path": str(root),
                "current_path": "" if relative_directory == Path(".") else str(relative_directory),
                "entries": entries,
                "storage": {"total": usage.total, "used": usage.used, "free": usage.free},
            }}
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"读取目录失败：{exc}")



    @router.get("/api/v2/file_operations/download")
    async def download_authorized_file(session_id: str, path: str):
        _, target = authorized_target(session_id, path)
        if not target.is_file():
            raise HTTPException(status_code=404, detail="文件不存在或不能下载目录")
        return FileResponse(path=target, filename=target.name)


    @router.get("/api/v2/file_operations/recycle_bin")
    async def list_recycle_bin(session_id: str):
        root = file_operation_permissions.get(session_id)
        if not root:
            raise HTTPException(status_code=403, detail="请先授权文件管理目录")
        try:
            from win32com.client import Dispatch
            recycle_bin = Dispatch("Shell.Application").NameSpace(10)
            entries = []
            for item in recycle_bin.Items():
                deleted_from = str(item.ExtendedProperty("System.Recycle.DeletedFrom") or "")
                if not deleted_from or not is_within(Path(deleted_from), root):
                    continue
                entries.append({
                    "key": str(item.Path), "name": str(item.Name), "deleted_from": deleted_from,
                    "deleted_at": str(item.ExtendedProperty("System.Recycle.DateDeleted") or ""),
                })
            return {"code": 200, "message": "读取回收站成功", "data": entries}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"读取回收站失败：{exc}")





    @router.get("/api/v2/file_operations/preview")
    async def preview_authorized_file(session_id: str, path: str):
        _, target = authorized_target(session_id, path)
        if not target.is_file():
            raise HTTPException(status_code=404, detail="文件不存在或不能预览目录")
        text_extensions = {".txt", ".md", ".json", ".csv", ".py", ".js", ".jsx", ".css", ".html", ".xml", ".log", ".ini", ".yml", ".yaml"}
        image_extensions = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
        suffix = target.suffix.lower()
        if suffix in text_extensions:
            try:
                content = target.read_text(encoding="utf-8", errors="replace")[:200_000]
                return {"code": 200, "message": "文本预览", "data": {"kind": "text", "name": target.name, "content": content}}
            except OSError as exc:
                raise HTTPException(status_code=500, detail=f"读取预览失败：{exc}")
        if suffix in image_extensions:
            return {"code": 200, "message": "图片预览", "data": {"kind": "image", "name": target.name}}
        return {"code": 200, "message": "该文件类型不支持内嵌预览", "data": {"kind": "unsupported", "name": target.name}}


    @router.get("/api/v2/permissions/session_status")
    async def get_session_permission_status(session_id: str):
        session_id = session_id.strip()
        if not session_id:
            raise HTTPException(status_code=400, detail="会话无效")
        file_root = file_operation_permissions.get(session_id)
        app_paths = session_application_permissions.get(session_id, set())
        return {"code": 200, "message": "读取本次会话授权状态成功", "data": {
            "file_operations": {"granted": file_root is not None, "root_path": str(file_root) if file_root else None},
            "network_search": network_permission_status(session_id),
            "application_launch": {"granted_count": len(app_paths), "pending": session_id in pending_application_permissions},
            "gui_automation": {"pending": session_id in pending_gui_actions},
            "expires": "后端重启后失效；公开搜索授权另有 15 分钟期限，可主动撤销",
        }}


    return router
