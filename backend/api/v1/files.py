"""Session-scoped file-management HTTP API.

The router owns transport concerns while path policy and audit callbacks remain
explicit dependencies of the application composition root.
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
    is_within: Callable[[Path, Path], bool],
    is_protected_system_path: Callable[[Path], bool],
    record_file_automation: Callable[[str, dict[str, Any], str, str, float], None],
) -> APIRouter:
    router = APIRouter()

    def authorized_target(session_id: str, relative_path: str = "") -> tuple[Path, Path]:
        root = file_operation_permissions.get(session_id)
        if root is None:
            raise HTTPException(status_code=403, detail="未获文件操作授权，请先在文件管理页授权目录")
        candidate = Path(relative_path or ".")
        if candidate.is_absolute() or any(part == ".." for part in candidate.parts):
            raise HTTPException(status_code=400, detail="路径必须是授权目录内的相对路径")
        target = (root / candidate).resolve(strict=False)
        if not is_within(target, root):
            raise HTTPException(status_code=403, detail="目标超出本次授权目录")
        if is_protected_system_path(target):
            raise HTTPException(status_code=403, detail="系统目录受保护，无法查看或操作")
        return root, target

    def authorized_destination(session_id: str, relative_path: str, name: str) -> tuple[Path, Path, Path]:
        root, parent = authorized_target(session_id, relative_path)
        if not parent.is_dir():
            raise HTTPException(status_code=404, detail="目标目录不存在")
        clean_name = Path(str(name or "")).name
        if not clean_name or clean_name in {".", ".."}:
            raise HTTPException(status_code=400, detail="目标名称无效")
        target = (parent / clean_name).resolve(strict=False)
        if not is_within(target, root) or is_protected_system_path(target):
            raise HTTPException(status_code=403, detail="目标超出授权范围或属于系统保护目录")
        return root, parent, target

    @router.post("/api/v1/permissions/file_operations/grant")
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

    @router.get("/api/v1/file_operations/drives")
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

    @router.get("/api/v1/file_operations/list")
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

    @router.post("/api/v1/file_operations/create_directory")
    async def create_file_manager_directory(request: dict):
        session_id = str(request.get("session_id", ""))
        name = str(request.get("name", "")).strip()
        parent_path = str(request.get("parent_path", ""))
        if not name or Path(name).name != name or name in {".", ".."}:
            raise HTTPException(status_code=400, detail="文件夹名称无效")
        root, parent = authorized_target(session_id, parent_path)
        if not parent.is_dir():
            raise HTTPException(status_code=404, detail="目标父目录不存在")
        target = (parent / name).resolve(strict=False)
        if not is_within(target, root):
            raise HTTPException(status_code=403, detail="目标超出本次授权目录")

        def create_runner():
            started_at = time.perf_counter()
            try:
                target.mkdir()
                result_message = f"已创建文件夹：{target}"
                record_file_automation(f"文件管理：创建文件夹 {name}", {"type": "create_directory", "path": str(target)}, "success", result_message, started_at)
                return {"message": result_message, "data": {"path": str(target)}}
            except FileExistsError:
                raise RuntimeError("同名文件夹已存在")
            except OSError as exc:
                raise RuntimeError(f"创建失败：{exc}")

        queued = await local_task_runtime.run_file_operation("create_directory", target, create_runner)
        return {"code": 200, "message": "创建文件夹任务已提交", "data": queued}

    @router.post("/api/v1/file_operations/upload")
    async def upload_authorized_file(session_id: str = Form(...), parent_path: str = Form(""), file: UploadFile = File(...)):
        root, parent = authorized_target(session_id, parent_path)
        if not parent.is_dir():
            raise HTTPException(status_code=404, detail="上传目录不存在")
        filename = Path(file.filename or "").name
        if not filename:
            raise HTTPException(status_code=400, detail="文件名无效")
        target = (parent / filename).resolve(strict=False)
        if not is_within(target, root):
            raise HTTPException(status_code=403, detail="目标超出本次授权目录")
        content = await file.read(10 * 1024 * 1024 + 1)
        if len(content) > 10 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="单个文件不能超过 10MB")
        if target.exists():
            raise HTTPException(status_code=409, detail="同名文件已存在，未覆盖")
        started_at = time.perf_counter()
        try:
            target.write_bytes(content)
            result_message = f"已上传文件：{target}"
            record_file_automation(f"文件管理：上传 {filename}", {"type": "upload_file", "path": str(target)}, "success", result_message, started_at)
            return {"code": 200, "message": result_message, "data": {"path": str(target)}}
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"上传失败：{exc}")

    @router.get("/api/v1/file_operations/download")
    async def download_authorized_file(session_id: str, path: str):
        _, target = authorized_target(session_id, path)
        if not target.is_file():
            raise HTTPException(status_code=404, detail="文件不存在或不能下载目录")
        return FileResponse(path=target, filename=target.name)

    @router.post("/api/v1/file_operations/delete")
    async def delete_file_manager_item(request: dict):
        session_id = str(request.get("session_id", ""))
        relative_path = str(request.get("path", ""))
        root, target = authorized_target(session_id, relative_path)
        if target == root or not target.exists():
            raise HTTPException(status_code=400, detail="删除目标无效")

        def recycle_runner():
            started_at = time.perf_counter()
            try:
                from win32com.shell import shell, shellcon
                result, aborted = shell.SHFileOperation((0, shellcon.FO_DELETE, str(target), None, shellcon.FOF_ALLOWUNDO | shellcon.FOF_NOCONFIRMATION, None, None))
                if result != 0 or aborted:
                    raise OSError(f"Windows 回收站操作未完成（代码 {result}）")
                result_message = f"已移入 Windows 回收站：{target.name}"
                record_file_automation(f"文件管理：移入回收站 {target.name}", {"type": "recycle", "path": str(target)}, "success", result_message, started_at)
                return {"message": result_message, "data": {"path": str(target), "recoverable": True}}
            except OSError as exc:
                raise RuntimeError(f"删除失败：{exc}")

        queued = await local_task_runtime.run_file_operation("recycle", target, recycle_runner)
        return {"code": 200, "message": "移入回收站任务已提交", "data": queued}

    @router.get("/api/v1/file_operations/recycle_bin")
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

    @router.post("/api/v1/file_operations/recycle_bin/restore")
    async def restore_recycle_bin_item(request: dict):
        session_id = str(request.get("session_id", ""))
        recycle_key = str(request.get("key", ""))
        root = file_operation_permissions.get(session_id)
        if not root or not recycle_key:
            raise HTTPException(status_code=403, detail="恢复请求无效或会话未授权")
        try:
            from win32com.client import Dispatch
            recycle_bin = Dispatch("Shell.Application").NameSpace(10)
            item = next((candidate for candidate in recycle_bin.Items() if str(candidate.Path) == recycle_key), None)
            if item is None:
                raise HTTPException(status_code=404, detail="回收站项目不存在或已被清空")
            deleted_from = str(item.ExtendedProperty("System.Recycle.DeletedFrom") or "")
            if not deleted_from or not is_within(Path(deleted_from), root):
                raise HTTPException(status_code=403, detail="回收站项目不在当前授权目录内")
            item.InvokeVerb("ESTORE")
            result_message = f"已请求从 Windows 回收站恢复：{item.Name}"
            security_sandbox_provider().audit_operation("file_restore", True, result_message)
            return {"code": 200, "message": result_message}
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"恢复失败：{exc}")

    @router.post("/api/v1/file_operations/copy")
    async def copy_file_manager_item(request: dict):
        session_id = str(request.get("session_id", ""))
        _, source = authorized_target(session_id, str(request.get("source_path", "")))
        if not source.exists():
            raise HTTPException(status_code=404, detail="复制源不存在")
        _, _, target = authorized_destination(session_id, str(request.get("target_parent_path", "")), request.get("target_name") or source.name)
        if target.exists():
            raise HTTPException(status_code=409, detail="目标已存在，未覆盖")
        started_at = time.perf_counter()
        try:
            shutil.copytree(source, target) if source.is_dir() else shutil.copy2(source, target)
            result_message = f"已复制：{source.name} → {target}"
            record_file_automation(f"文件管理：复制 {source.name}", {"type": "copy", "source": str(source), "target": str(target)}, "success", result_message, started_at)
            return {"code": 200, "message": result_message, "data": {"path": str(target)}}
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"复制失败：{exc}")

    @router.post("/api/v1/file_operations/move")
    async def move_file_manager_item(request: dict):
        session_id = str(request.get("session_id", ""))
        root, source = authorized_target(session_id, str(request.get("source_path", "")))
        if source == root or not source.exists():
            raise HTTPException(status_code=400, detail="移动源无效")
        _, _, target = authorized_destination(session_id, str(request.get("target_parent_path", "")), request.get("target_name") or source.name)
        if target.exists():
            raise HTTPException(status_code=409, detail="目标已存在，未覆盖")
        if source.is_dir() and is_within(target, source):
            raise HTTPException(status_code=400, detail="不能将文件夹移动到其自身或子目录")
        started_at = time.perf_counter()
        try:
            shutil.move(str(source), str(target))
            result_message = f"已移动：{source.name} → {target}"
            record_file_automation(f"文件管理：移动 {source.name}", {"type": "move", "source": str(source), "target": str(target)}, "success", result_message, started_at)
            return {"code": 200, "message": result_message, "data": {"path": str(target)}}
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"移动失败：{exc}")

    @router.post("/api/v1/file_operations/rename")
    async def rename_file_manager_item(request: dict):
        session_id = str(request.get("session_id", ""))
        root, source = authorized_target(session_id, str(request.get("path", "")))
        if source == root or not source.exists():
            raise HTTPException(status_code=400, detail="重命名目标无效")
        _, _, target = authorized_destination(session_id, str(source.parent.relative_to(root)), request.get("new_name"))
        if target.exists():
            raise HTTPException(status_code=409, detail="同名目标已存在")
        started_at = time.perf_counter()
        try:
            source.rename(target)
            result_message = f"已重命名：{source.name} → {target.name}"
            record_file_automation(f"文件管理：重命名 {source.name}", {"type": "rename", "source": str(source), "target": str(target)}, "success", result_message, started_at)
            return {"code": 200, "message": result_message, "data": {"path": str(target)}}
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"重命名失败：{exc}")

    @router.get("/api/v1/file_operations/preview")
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

    @router.post("/api/v1/permissions/network_search/grant")
    async def grant_network_search(request: dict):
        session_id = str(request.get("session_id", "")).strip()
        if not session_id:
            raise HTTPException(status_code=400, detail="会话无效")
        network_search_permissions.add(session_id)
        return {"code": 200, "message": "本次会话已获得联网搜索权限"}

    @router.get("/api/v1/permissions/session_status")
    async def get_session_permission_status(session_id: str):
        session_id = session_id.strip()
        if not session_id:
            raise HTTPException(status_code=400, detail="会话无效")
        file_root = file_operation_permissions.get(session_id)
        app_paths = session_application_permissions.get(session_id, set())
        return {"code": 200, "message": "读取本次会话授权状态成功", "data": {
            "file_operations": {"granted": file_root is not None, "root_path": str(file_root) if file_root else None},
            "network_search": {"granted": session_id in network_search_permissions},
            "application_launch": {"granted_count": len(app_paths), "pending": session_id in pending_application_permissions},
            "gui_automation": {"pending": session_id in pending_gui_actions},
            "expires": "关闭或刷新页面、重启后端后自动失效",
        }}

    @router.post("/api/v1/file_operations/delete_confirm")
    async def confirm_file_deletion(request: dict):
        session_id = str(request.get("session_id", ""))
        target = pending_file_deletions.pop(session_id, None)
        root = file_operation_permissions.get(session_id)
        if target is None or root is None:
            raise HTTPException(status_code=400, detail="没有待确认的删除操作，请重新发送删除指令")
        if not target.exists() or not is_within(target.resolve(), root):
            raise HTTPException(status_code=400, detail="删除目标无效或已发生变化")
        started_at = time.perf_counter()
        try:
            shutil.rmtree(target) if target.is_dir() else target.unlink()
            result_message = f"已删除：{target}"
            record_file_automation(f"聊天指令：删除 {target.name}", {"type": "delete", "path": str(target)}, "success", result_message, started_at)
            return {"code": 200, "message": "删除成功", "data": {"path": str(target)}}
        except OSError as exc:
            record_file_automation(f"聊天指令：删除 {target.name}", {"type": "delete", "path": str(target)}, "failed", f"删除失败：{exc}", started_at)
            raise HTTPException(status_code=500, detail=f"删除失败：{exc}")

    return router
