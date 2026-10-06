"""旧版 API 使用的进程内后台任务协调器。

它只负责已验证任务的去重、状态和协程生命周期，不是可信任务内核，
也不能执行任意 shell。后续接入持久化 TaskEventStore 时应逐步替换本模块。
"""

from runtime.execution_policy import deny_legacy_action
import asyncio
import secrets
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional


class LocalTaskRuntime:
    """协调有边界、可去重的本地工作，但不提供通用命令执行能力。"""

    def __init__(
        self,
        security_status_provider: Callable[[int], Awaitable[Dict[str, Any]]],
        windows_automation_provider: Callable[[], Any],
        security_sandbox_provider: Callable[[], Any],
    ) -> None:
        self._security_status_provider = security_status_provider
        self._windows_automation_provider = windows_automation_provider
        self._security_sandbox_provider = security_sandbox_provider
        self.tasks: Dict[str, Dict[str, Any]] = {}
        self.active_keys: Dict[str, str] = {}
        self.security_snapshots: Dict[int, Dict[str, Any]] = {}

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        task = self.tasks.get(task_id)
        return dict(task) if task else None

    def get_snapshot(self, days: int) -> Optional[Dict[str, Any]]:
        snapshot = self.security_snapshots.get(days)
        return dict(snapshot) if snapshot else None

    def create_external_task(
        self,
        task_type: str,
        dedupe_key: str,
        message: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Register a validated process whose lifecycle is managed elsewhere."""
        existing_id = self.active_keys.get(dedupe_key)
        active_statuses = {"queued", "running", "capturing", "analysing"}
        if existing_id and self.tasks.get(existing_id, {}).get("status") in active_statuses:
            return {"task": self.get_task(existing_id), "deduplicated": True}
        task_id = secrets.token_urlsafe(12)
        task = {
            "task_id": task_id,
            "type": task_type,
            "status": "queued",
            "created_at": time.time(),
            "started_at": None,
            "finished_at": None,
            "message": message,
            "error": None,
            "result": None,
            "metadata": dict(metadata or {}),
        }
        self.tasks[task_id] = task
        self.active_keys[dedupe_key] = task_id
        return {"task": self.get_task(task_id), "deduplicated": False}

    def update_external_task(
        self,
        task_id: str,
        status: str,
        message: str,
        *,
        result: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Advance one registered external task and release its dedupe key."""
        task = self.tasks.get(task_id)
        if not task:
            return None
        update: Dict[str, Any] = {"status": status, "message": message}
        if status in {"running", "capturing", "analysing"} and not task.get("started_at"):
            update["started_at"] = time.time()
        if result is not None:
            update["result"] = result
        if error:
            update["error"] = error[:300]
        if status in {"completed", "failed", "cancelled"}:
            update["finished_at"] = time.time()
            for key, value in list(self.active_keys.items()):
                if value == task_id:
                    self.active_keys.pop(key, None)
        task.update(update)
        return self.get_task(task_id)

    async def run_security_check(self, days: int, force: bool = False) -> Dict[str, Any]:
        dedupe_key = f"security_status:{days}"
        existing_id = self.active_keys.get(dedupe_key)
        if existing_id and self.tasks.get(existing_id, {}).get("status") in {"queued", "running"}:
            return {"task": self.get_task(existing_id), "deduplicated": True}
        if not force:
            snapshot = self.security_snapshots.get(days)
            if snapshot and time.time() - snapshot["cached_at"] < 300:
                return {"task": None, "snapshot": dict(snapshot), "deduplicated": True}

        task_id = secrets.token_urlsafe(12)
        task = {
            "task_id": task_id,
            "type": "security_status_check",
            "status": "queued",
            "created_at": time.time(),
            "started_at": None,
            "finished_at": None,
            "days": days,
            "message": "安全检查已排队",
            "error": None,
        }
        self.tasks[task_id] = task
        self.active_keys[dedupe_key] = task_id
        asyncio.create_task(self._execute_security_check(task_id, dedupe_key, days))
        return {"task": self.get_task(task_id), "deduplicated": False}

    async def _execute_security_check(self, task_id: str, dedupe_key: str, days: int) -> None:
        task = self.tasks[task_id]
        task.update({"status": "running", "started_at": time.time(), "message": "正在读取本机安全状态"})
        try:
            payload = await asyncio.wait_for(
                asyncio.to_thread(lambda: asyncio.run(self._security_status_provider(days))),
                timeout=90,
            )
            if payload.get("code") != 200:
                raise RuntimeError(payload.get("message", "安全状态读取失败"))
            snapshot = {"data": payload["data"], "cached_at": time.time(), "days": days}
            self.security_snapshots[days] = snapshot
            task.update({"status": "completed", "finished_at": time.time(), "message": "安全检查完成"})
        except Exception as exc:
            task.update({"status": "failed", "finished_at": time.time(), "message": "安全检查失败", "error": str(exc)[:300]})
        finally:
            self.active_keys.pop(dedupe_key, None)
            if len(self.tasks) > 100:
                finished = sorted(self.tasks.values(), key=lambda item: item["created_at"])
                for old_task in finished[: len(self.tasks) - 100]:
                    if old_task["status"] in {"completed", "failed", "cancelled"}:
                        self.tasks.pop(old_task["task_id"], None)

    @deny_legacy_action
    async def run_application_launch(self, app_name: str, app_path: str) -> Dict[str, Any]:
        """Queue one explicit, already allow-listed application launch."""
        dedupe_key = f"application_launch:{app_path.casefold()}"
        existing_id = self.active_keys.get(dedupe_key)
        if existing_id and self.tasks.get(existing_id, {}).get("status") in {"queued", "running"}:
            return {"task": self.get_task(existing_id), "deduplicated": True}
        task_id = secrets.token_urlsafe(12)
        task = {
            "task_id": task_id,
            "type": "application_launch",
            "status": "queued",
            "created_at": time.time(),
            "started_at": None,
            "finished_at": None,
            "app_name": app_name,
            "app_path": app_path,
            "message": "软件启动任务已排队",
            "error": None,
            "result": None,
        }
        self.tasks[task_id] = task
        self.active_keys[dedupe_key] = task_id
        asyncio.create_task(self._execute_application_launch(task_id, dedupe_key, app_name, app_path))
        return {"task": self.get_task(task_id), "deduplicated": False}

    @deny_legacy_action
    async def _execute_application_launch(self, task_id: str, dedupe_key: str, app_name: str, app_path: str) -> None:
        task = self.tasks[task_id]
        task.update({"status": "running", "started_at": time.time(), "message": "正在启动已授权软件"})
        try:
            automation = self._windows_automation_provider()
            if automation is None:
                raise RuntimeError("Windows 自动化服务尚未初始化")
            result = await asyncio.wait_for(asyncio.to_thread(automation.launch_app, app_path, []), timeout=30)
            if result.get("status") != "running":
                raise RuntimeError(result.get("error", "软件未能启动"))
            safe_result = {"process_id": result.get("process_id"), "app_path": app_path}
            task.update({"status": "completed", "finished_at": time.time(), "message": f"已启动 {app_name}", "result": safe_result})
            sandbox = self._security_sandbox_provider()
            if sandbox:
                sandbox.audit_operation(
                    "application_launch",
                    True,
                    f"通过受控任务启动应用程序：{app_name}",
                    {"application_name": app_name, "process_id": result.get("process_id"), "launch_status": "running"},
                )
        except Exception as exc:
            task.update({"status": "failed", "finished_at": time.time(), "message": "软件启动失败", "error": str(exc)[:300]})
            sandbox = self._security_sandbox_provider()
            if sandbox:
                sandbox.audit_operation(
                    "application_launch",
                    False,
                    f"受控任务启动失败：{app_name}",
                    {"application_name": app_name, "error_type": type(exc).__name__},
                )
        finally:
            self.active_keys.pop(dedupe_key, None)
    @deny_legacy_action
    async def run_file_operation(self, operation: str, target_path: Path, runner: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
        """Queue a pre-authorized file operation without accepting raw paths later."""
        dedupe_key = f"file:{operation}:{str(target_path).casefold()}"
        existing_id = self.active_keys.get(dedupe_key)
        if existing_id and self.tasks.get(existing_id, {}).get("status") in {"queued", "running"}:
            return {"task": self.get_task(existing_id), "deduplicated": True}
        task_id = secrets.token_urlsafe(12)
        task = {
            "task_id": task_id,
            "type": f"file_{operation}",
            "status": "queued",
            "created_at": time.time(),
            "started_at": None,
            "finished_at": None,
            "target_name": target_path.name,
            "message": "文件操作任务已排队",
            "error": None,
            "result": None,
        }
        self.tasks[task_id] = task
        self.active_keys[dedupe_key] = task_id
        asyncio.create_task(self._execute_file_operation(task_id, dedupe_key, operation, runner))
        return {"task": self.get_task(task_id), "deduplicated": False}

    @deny_legacy_action
    async def _execute_file_operation(
        self,
        task_id: str,
        dedupe_key: str,
        operation: str,
        runner: Callable[[], Dict[str, Any]],
    ) -> None:
        task = self.tasks[task_id]
        task.update({"status": "running", "started_at": time.time(), "message": "正在执行已授权文件操作"})
        try:
            result = await asyncio.wait_for(asyncio.to_thread(runner), timeout=60)
            task.update({"status": "completed", "finished_at": time.time(), "message": result.get("message", "文件操作完成"), "result": result.get("data")})
        except Exception as exc:
            task.update({"status": "failed", "finished_at": time.time(), "message": "文件操作失败", "error": str(exc)[:300]})
        finally:
            self.active_keys.pop(dedupe_key, None)

    async def run_software_scan(self, deep_scan_d_drive: bool = False) -> Dict[str, Any]:
        """Queue a read-only software index scan and expose bounded progress."""
        dedupe_key = f"software_scan:{'deep_d' if deep_scan_d_drive else 'standard'}"
        existing_id = self.active_keys.get(dedupe_key)
        if existing_id and self.tasks.get(existing_id, {}).get("status") in {"queued", "running"}:
            return {"task": self.get_task(existing_id), "deduplicated": True}
        task_id = secrets.token_urlsafe(12)
        task = {
            "task_id": task_id,
            "type": "software_scan",
            "status": "queued",
            "created_at": time.time(),
            "started_at": None,
            "finished_at": None,
            "message": "D 盘深度扫描已排队" if deep_scan_d_drive else "软件扫描已排队",
            "progress": 0,
            "stage": "等待扫描器",
            "current_path": "",
            "completed_steps": 0,
            "total_steps": 0,
            "eta_seconds": None,
            "items": [],
            "error": None,
            "result": None,
            "metadata": {"deep_scan_d_drive": bool(deep_scan_d_drive)},
        }
        self.tasks[task_id] = task
        self.active_keys[dedupe_key] = task_id
        asyncio.create_task(self._execute_software_scan(task_id, dedupe_key, deep_scan_d_drive))
        return {"task": self.get_task(task_id), "deduplicated": False}

    async def _execute_software_scan(self, task_id: str, dedupe_key: str, deep_scan_d_drive: bool) -> None:
        task = self.tasks[task_id]
        started_at = time.time()
        task.update({"status": "running", "started_at": started_at, "message": "正在扫描本机软件"})

        def receive_progress(update: Dict[str, Any]) -> None:
            progress = max(0, min(100, int(update.get("progress", 0))))
            elapsed = max(0.1, time.time() - started_at)
            eta = round((elapsed / progress) * (100 - progress)) if 0 < progress < 100 else 0
            software = update.get("software") or {}
            task.update(
                {
                    "progress": progress,
                    "stage": str(update.get("stage") or "正在扫描"),
                    "message": str(update.get("stage") or "正在扫描本机软件"),
                    "current_path": str(update.get("current_path") or ""),
                    "completed_steps": int(update.get("completed_steps") or 0),
                    "total_steps": int(update.get("total_steps") or 0),
                    "eta_seconds": eta,
                    "items": [
                        {"name": name, "path": path, "status": "discovered"}
                        for name, path in list(software.items())[-12:]
                    ],
                }
            )

        try:
            automation = self._windows_automation_provider()
            if automation is None:
                raise RuntimeError("Windows 自动化服务尚未初始化")
            result = await asyncio.to_thread(
                automation.scan_software,
                None,
                True,
                deep_scan_d_drive,
                receive_progress,
            )
            if result.get("status") != "success":
                raise RuntimeError(result.get("error", "软件扫描失败"))
            software = result.get("software") or {}
            verification = result.get("verification") or {}
            task.update(
                {
                    "status": "completed",
                    "finished_at": time.time(),
                    "progress": 100,
                    "stage": "软件扫描完成",
                    "message": f"扫描完成，发现 {len(software)} 个可启动软件",
                    "eta_seconds": 0,
                    "items": [
                        {
                            "name": name,
                            "path": path,
                            "status": (verification.get(name) or {}).get("status", "discovered"),
                        }
                        for name, path in list(software.items())[-12:]
                    ],
                    "result": result,
                }
            )
            sandbox = self._security_sandbox_provider()
            if sandbox:
                sandbox.audit_operation(
                    "software_scan",
                    True,
                    f"完成{'D盘深度' if deep_scan_d_drive else '常规'}软件扫描，发现 {len(software)} 项",
                    {"operation_status": "completed", "deep_scan_d_drive": bool(deep_scan_d_drive)},
                )
        except Exception as exc:
            task.update(
                {
                    "status": "failed",
                    "finished_at": time.time(),
                    "stage": "扫描失败",
                    "message": "软件扫描失败",
                    "error": str(exc)[:300],
                    "eta_seconds": 0,
                }
            )
            sandbox = self._security_sandbox_provider()
            if sandbox:
                sandbox.audit_operation("software_scan", False, "软件扫描失败", {"error_type": type(exc).__name__})
        finally:
            self.active_keys.pop(dedupe_key, None)
