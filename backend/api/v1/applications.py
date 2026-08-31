"""Application discovery, launch, and trust-management HTTP API."""

import asyncio
import os
from pathlib import Path
import secrets
import time
from typing import Any, Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from runtime.permissions import (
    pending_application_permissions,
    pending_application_whitelist_changes,
    session_application_permissions,
)


class ApplicationPermissionRequest(BaseModel):
    session_id: str


def create_application_router(
    *,
    local_task_runtime: Any,
    windows_automation_provider: Callable[[], Any],
    security_sandbox_provider: Callable[[], Any],
    get_saved_application_index: Callable[[], dict[str, str]],
    load_application_preferences: Callable[[], dict[str, Any]],
    save_application_preferences: Callable[[dict[str, Any]], None],
    get_persistently_allowed_application: Callable[[str], Any],
    calculate_file_sha256: Callable[[Path], str],
    record_chat_automation: Callable[[dict[str, Any]], None],
    timestamp_provider: Callable[[], str],
    logger: Any,
) -> APIRouter:
    router = APIRouter()

    @router.post("/api/v1/permissions/applications/allow_once")
    async def allow_application_once(request: ApplicationPermissionRequest):
        app_path = pending_application_permissions.pop(request.session_id, None)
        if not app_path or not os.path.isfile(app_path):
            raise HTTPException(status_code=400, detail="没有待确认的应用程序，或路径已失效")
        session_application_permissions.setdefault(request.session_id, set()).add(app_path.lower())
        started_at = time.perf_counter()
        result = windows_automation_provider().launch_app(app_path, [])
        if result.get("status") != "running":
            record_chat_automation({
                "type": "launch_app", "app_name": Path(app_path).stem, "app_path": app_path,
                "automation_history": {
                    "status": "failed", "message": result.get("error", "启动失败"),
                    "execution_time": time.perf_counter() - started_at,
                },
            })
            raise HTTPException(status_code=500, detail=f"启动失败：{result.get('error', '未知错误')}")
        record_chat_automation({
            "type": "launch_app", "app_name": Path(app_path).stem, "app_path": app_path,
            "automation_history": {
                "status": "success", "message": f"已启动 {Path(app_path).stem}（本次授权）",
                "execution_time": time.perf_counter() - started_at,
            },
        })
        return {"code": 200, "message": "本次会话已允许并启动应用", "data": {"path": app_path, "process_id": result.get("process_id")}}

    @router.get("/api/v1/runtime/tasks/{task_id}")
    async def get_runtime_task(task_id: str):
        task = local_task_runtime.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在或已过期")
        return {"code": 200, "message": "任务状态读取成功", "data": task}

    @router.post("/api/v1/runtime/application_launches")
    async def queue_application_launch(request: dict):
        app_name = str(request.get("app_name", "")).strip()
        if not app_name:
            raise HTTPException(status_code=400, detail="软件名称不能为空")
        applications = get_saved_application_index()
        app_path = applications.get(app_name)
        if not app_path or not Path(app_path).is_file() or Path(app_path).suffix.lower() != ".exe":
            raise HTTPException(status_code=404, detail="软件不在当前软件库中或路径已失效")
        if request.get("confirmed") is not True:
            raise HTTPException(status_code=403, detail="启动软件需要用户本次确认")
        queued = await local_task_runtime.run_application_launch(app_name, app_path)
        return {"code": 200, "message": "软件启动任务已提交", "data": queued}

    @router.post("/api/v1/applications/launch")
    async def launch_application(request: dict):
        try:
            app_path = request.get("app_path")
            args = request.get("arguments", [])
            if not app_path:
                raise HTTPException(status_code=400, detail="应用程序路径/名称不能为空")
            security_sandbox = security_sandbox_provider()
            if not security_sandbox.check_application_safety(app_path):
                raise HTTPException(status_code=403, detail=f"应用程序不在白名单中：{app_path}")
            result = windows_automation_provider().launch_app(app_path, args)
            security_sandbox.audit_operation(
                "application_launch", result["status"] == "running",
                f"启动应用程序：{os.path.basename(app_path)}，进程 ID：{result.get('process_id')}",
                {"application_name": os.path.basename(app_path), "process_id": result.get("process_id"), "launch_status": result.get("status")},
            )
            return {
                "code": 200 if result["status"] == "running" else 500,
                "message": "应用程序启动成功" if result["status"] == "running" else "应用程序启动失败",
                "data": result, "timestamp": timestamp_provider(),
            }
        except HTTPException:
            raise
        except Exception as exc:
            logger.error(f"启动应用程序失败: {exc}", exc_info=True)
            raise HTTPException(status_code=500, detail=f"启动应用程序失败: {str(exc)}")

    @router.post("/api/v1/applications/kill")
    async def kill_application(request: dict):
        try:
            process_id = request.get("process_id")
            if not process_id:
                raise HTTPException(status_code=400, detail="进程ID不能为空")
            result = windows_automation_provider().kill_app(process_id)
            security_sandbox_provider().audit_operation(
                "application_kill", result["status"] == "success", f"终止应用程序，进程 ID：{process_id}",
                {"process_id": process_id, "operation_status": result.get("status")},
            )
            return {
                "code": 200 if result["status"] == "success" else 500,
                "message": "应用程序终止成功" if result["status"] == "success" else "应用程序终止失败",
                "data": result, "timestamp": timestamp_provider(),
            }
        except Exception as exc:
            logger.error(f"终止应用程序失败: {exc}", exc_info=True)
            raise HTTPException(status_code=500, detail=f"终止应用程序失败: {str(exc)}")

    @router.post("/api/v1/system/software_scans")
    async def queue_software_scan(request: dict):
        queued = await local_task_runtime.run_software_scan(bool(request.get("deep_scan_d_drive", False)))
        return {"code": 200, "message": "软件扫描任务已创建", "data": queued, "timestamp": timestamp_provider()}

    @router.get("/api/v1/system/scan_software")
    async def scan_software(keywords: str = None, refresh: bool = False, deep_scan_d_drive: bool = False):
        try:
            keyword_list = [item.strip() for item in keywords.split(",")] if keywords else []
            result = await asyncio.to_thread(windows_automation_provider().scan_software, keyword_list, refresh, deep_scan_d_drive)
            return {
                "code": 200 if result["status"] == "success" else 500,
                "message": "软件扫描成功" if result["status"] == "success" else "软件扫描失败",
                "data": result, "timestamp": timestamp_provider(),
            }
        except Exception as exc:
            logger.error(f"扫描软件失败: {exc}", exc_info=True)
            raise HTTPException(status_code=500, detail=f"扫描软件失败: {str(exc)}")

    @router.get("/api/v1/system/applications")
    async def list_saved_applications():
        applications = get_saved_application_index()
        preferences = load_application_preferences()
        favorites = set(preferences.get("favorites", []))
        aliases = preferences.get("aliases", {})
        manual_names = set(preferences.get("manual_apps", {}))
        allowed_names = set(preferences.get("allowed_apps", {}))
        data = [
            {"name": name, "path": path, "favorite": name in favorites,
             "source": "manual" if name in manual_names else "scan",
             "whitelisted": name in allowed_names and get_persistently_allowed_application(name) is not None,
             "aliases": [alias for alias, target in aliases.items() if target == name]}
            for name, path in sorted(applications.items())
        ]
        return {"code": 200, "message": "读取软件索引成功", "data": data}

    @router.post("/api/v1/system/applications/preferences")
    async def save_application_preference(request: dict):
        app_name = str(request.get("app_name", "")).strip()
        applications = get_saved_application_index()
        if app_name not in applications:
            raise HTTPException(status_code=404, detail="软件不在当前扫描索引中")
        preferences = load_application_preferences()
        preferences.setdefault("aliases", {})
        preferences.setdefault("favorites", [])
        if "favorite" in request:
            if bool(request["favorite"]) and app_name not in preferences["favorites"]:
                preferences["favorites"].append(app_name)
            if not bool(request["favorite"]):
                preferences["favorites"] = [item for item in preferences["favorites"] if item != app_name]
        if "alias" in request:
            alias = str(request["alias"]).strip().casefold()
            if not alias or len(alias) > 40:
                raise HTTPException(status_code=400, detail="别名长度应为 1 到 40 个字符")
            if bool(request.get("remove_alias")):
                if preferences["aliases"].get(alias) == app_name:
                    preferences["aliases"].pop(alias, None)
            else:
                preferences["aliases"][alias] = app_name
        save_application_preferences(preferences)
        return {"code": 200, "message": "软件偏好已保存", "data": {"app_name": app_name}}

    @router.post("/api/v1/system/applications/verify")
    async def verify_saved_application(request: dict):
        app_name = str(request.get("app_name", "")).strip()
        applications = get_saved_application_index()
        path = applications.get(app_name)
        if not path:
            raise HTTPException(status_code=404, detail="软件不在当前软件库中")
        candidate = Path(path)
        verification = windows_automation_provider().scanner.get_application_verification(app_name, path)
        return {"code": 200, "message": "软件路径验证完成", "data": {
            "app_name": app_name, "path": path, "exists": candidate.is_file(), "verification": verification,
        }}

    @router.get("/api/v1/security/application_whitelist")
    async def list_application_whitelist():
        entries = []
        for name, entry in load_application_preferences().get("allowed_apps", {}).items():
            entries.append({
                "name": name, "path": str((entry or {}).get("path", "")), "sha256": str((entry or {}).get("sha256", "")),
                "added_at": (entry or {}).get("added_at"), "verified": bool(get_persistently_allowed_application(name)),
            })
        return {"code": 200, "message": "已读取本地软件白名单", "data": entries}

    @router.post("/api/v1/security/application_whitelist/prepare")
    async def prepare_application_whitelist_change(request: dict):
        app_name = str(request.get("app_name", "")).strip()
        operation = str(request.get("operation", "add")).strip().lower()
        if operation not in {"add", "remove"}:
            raise HTTPException(status_code=400, detail="白名单操作仅支持 add 或 remove")
        preferences = load_application_preferences()
        allowed_apps = preferences.get("allowed_apps", {})
        if operation == "remove":
            entry = allowed_apps.get(app_name)
            if not entry:
                raise HTTPException(status_code=404, detail="该软件不在持久白名单中")
            details = {"name": app_name, "path": entry.get("path", ""), "operation": operation}
        else:
            applications = get_saved_application_index()
            candidate = Path(str(applications.get(app_name) or ""))
            if not candidate.is_file() or candidate.suffix.lower() != ".exe":
                raise HTTPException(status_code=404, detail="只能将已扫描或手动登记的本地 EXE 加入白名单")
            verification = windows_automation_provider().scanner.get_application_verification(app_name, str(candidate))
            if verification.get("status") == "rejected":
                raise HTTPException(status_code=400, detail=verification.get("reason", "软件静态验证失败"))
            details = {
                "name": app_name, "path": str(candidate.resolve()), "sha256": calculate_file_sha256(candidate),
                "verification": verification, "operation": operation,
            }
        token = secrets.token_urlsafe(24)
        pending_application_whitelist_changes[token] = {"expires": time.time() + 300, "details": details}
        return {"code": 200, "message": "请核对软件信息后确认", "data": {"confirmation_token": token, **details}}

    @router.post("/api/v1/security/application_whitelist/confirm")
    async def confirm_application_whitelist_change(request: dict):
        token = str(request.get("confirmation_token", ""))
        pending = pending_application_whitelist_changes.pop(token, None)
        if not pending or pending["expires"] < time.time():
            raise HTTPException(status_code=404, detail="白名单确认已失效，请重新发起操作")
        details = pending["details"]
        preferences = load_application_preferences()
        allowed_apps = preferences.setdefault("allowed_apps", {})
        if details["operation"] == "remove":
            allowed_apps.pop(details["name"], None)
            action = "移除"
        else:
            candidate = Path(details["path"])
            if not candidate.is_file() or calculate_file_sha256(candidate) != details["sha256"]:
                raise HTTPException(status_code=409, detail="确认前软件文件已变化，已拒绝加入白名单")
            allowed_apps[details["name"]] = {
                "path": details["path"], "sha256": details["sha256"], "added_at": timestamp_provider(),
                "verification": details.get("verification", {}),
            }
            action = "加入"
        save_application_preferences(preferences)
        security_sandbox_provider().audit_operation(
            "application_whitelist", True, f"已{action}软件白名单：{details['name']}",
            {"application": details["name"], "operation": details["operation"]},
        )
        return {"code": 200, "message": f"已{action}持久软件白名单", "data": {"name": details["name"], "operation": details["operation"]}}

    @router.post("/api/v1/system/applications/manual")
    async def save_manual_application(request: dict):
        app_name = str(request.get("app_name", "")).strip()
        raw_path = str(request.get("path", "")).strip().strip('"')
        if not app_name or len(app_name) > 80:
            raise HTTPException(status_code=400, detail="软件名称长度应为 1 到 80 个字符")
        candidate = Path(raw_path).expanduser()
        if not candidate.is_file() or candidate.suffix.lower() != ".exe":
            raise HTTPException(status_code=400, detail="请选择本机存在的 .exe 可执行文件")
        preferences = load_application_preferences()
        preferences.setdefault("manual_apps", {})
        preferences["manual_apps"][app_name] = str(candidate.resolve())
        save_application_preferences(preferences)
        security_sandbox_provider().audit_operation("application_index", True, f"手动添加软件路径：{app_name}")
        return {"code": 200, "message": "软件路径已保存；首次启动仍需按权限策略确认", "data": {"app_name": app_name, "path": str(candidate.resolve())}}

    @router.delete("/api/v1/system/applications/manual/{app_name}")
    async def remove_manual_application(app_name: str):
        preferences = load_application_preferences()
        manual_apps = preferences.setdefault("manual_apps", {})
        if app_name not in manual_apps:
            raise HTTPException(status_code=404, detail="未找到手动添加的软件")
        manual_apps.pop(app_name)
        preferences["favorites"] = [item for item in preferences.get("favorites", []) if item != app_name]
        preferences["aliases"] = {key: value for key, value in preferences.get("aliases", {}).items() if value != app_name}
        save_application_preferences(preferences)
        security_sandbox_provider().audit_operation("application_index", True, f"移除手动软件路径：{app_name}")
        return {"code": 200, "message": "已从软件库移除，不影响原软件文件"}

    return router
