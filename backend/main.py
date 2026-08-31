#!/usr/bin/env python3
"""
超控项目 - 后端主程序
基于FastAPI的智能助手后端服务
提供AI对话、Windows自动化、安全沙箱、系统监控等API接口
"""

import asyncio
import base64
import logging
import os
import sys
import time
import socket
from datetime import datetime, timezone, timedelta
import shlex
import re
import json
import csv
import io
import ipaddress
import hashlib
import ctypes
import secrets
import shutil
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET
import webbrowser
import zipfile
from contextlib import asynccontextmanager
from typing import Optional, Dict, Any, List
from pathlib import Path
from collections import Counter, deque

import uvicorn
import requests
from fastapi import FastAPI, HTTPException, Request, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import settings
from database.data_access import DataAccess
from services.automation_skills import compile_supported_workflow, list_skills, list_workflow_templates, normalize_application_name

# ========== 关键修改1：添加路径，导入真实的Windows自动化模块 ==========
# 添加项目根目录到Python路径
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

# 导入真实的Windows自动化模块（替换模拟类）
try:
    # 直接从services目录导入（因为当前在backend目录下）
    from services.windows_automation import (
        WindowsAutomation as RealWindowsAutomation,
        FileScanner,
        is_admin,
        run_as_admin
    )
    # 导入psutil和pywinauto（确保已安装：pip install psutil pywinauto）
    import psutil
    import pywinauto
except ImportError as e:
    print(f"导入自动化模块失败: {e}")
    print("请安装依赖：pip install psutil pywinauto")
    sys.exit(1)

# ========== 修复：提前定义SecurityConfig和SecuritySandbox类 ==========
class SecurityConfig:
    def __init__(self, config):
        self.__dict__.update(config)

class SecuritySandbox:
    def __init__(self, config):
        self.config = config
        # Keep a bounded in-memory fallback. Persistent audit storage remains
        # authoritative, while this prevents a long-running desktop session
        # from consuming memory indefinitely.
        self.audit_log = deque(maxlen=1000)
        
    def check_command_safety(self, command):
        """Allow only one explicitly configured executable without shell syntax."""
        if not isinstance(command, str) or not command.strip():
            return False
        if any(character in command for character in ("&", "|", ";", ">", "<", "\n", "\r", "`")):
            return False
        try:
            executable = os.path.basename(shlex.split(command, posix=False)[0]).lower()
        except ValueError:
            return False
        return executable in {item.lower() for item in self.config.allowed_commands}

    def check_application_safety(self, application):
        """Validate a launch target against defaults or user-confirmed local entries."""
        if not isinstance(application, str) or not application.strip():
            return False
        executable = os.path.basename(application).lower()
        allowed = {item.lower() for item in self.config.allowed_commands}
        allowed_stems = {os.path.splitext(item)[0] for item in allowed}
        return executable in allowed or executable in allowed_stems or is_persistently_allowed_application(application)
    
    def audit_operation(self, op_type: str, success: bool, message: str, details: Optional[Dict[str, Any]] = None):
        """Persist an auditable, deliberately de-sensitised operation record.

        ``details`` may contain only metadata needed to reproduce an operation
        (such as HTTP status, duration or a process id).  Callers must never
        pass chat text, passwords, tokens, Cookie values, uploaded contents or
        captured network payloads.
        """
        event = {
            "type": op_type,
            "success": success,
            "message": message,
            "timestamp": time.time()
        }
        technical_details = {
            "schema_version": 1,
            "timestamp": event["timestamp"],
        }
        if details:
            # Keep the data shape shallow and predictable for the audit UI.
            # Individual callers only supply allow-listed, non-sensitive metadata.
            technical_details.update({key: value for key, value in details.items() if value is not None})
        self.audit_log.append(event)
        if data_access:
            data_access.save_audit_log({
                "event_type": op_type,
                "event_category": "application",
                "action": message,
                "result": "success" if success else "failed",
                "risk_level": 1 if success else 2,
                "details": technical_details,
            })
    
    def get_security_status(self):
        return {
            "sandbox_enabled": self.config.sandbox_enabled,
            "audit_enabled": True,
            "audit_log_count": len(self.audit_log),
            "allowed_commands": self.config.allowed_commands
        }


class DeepSeekClient:
    """Small server-side client for DeepSeek's OpenAI-compatible chat API."""

    def __init__(self, api_key: str, base_url: str, model: str, timeout_seconds: int):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds

    def chat(self, messages: List[Dict[str, Any]], local_context: str = "") -> str:
        safe_messages = [
            {"role": message["role"], "content": message["content"]}
            for message in messages
            if message.get("role") in {"system", "user", "assistant"}
            and isinstance(message.get("content"), str)
        ]
        if not safe_messages:
            raise ValueError("没有可发送给 DeepSeek 的消息")

        response = requests.post(
            f"{self.base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.model,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "你是超控助手。用简洁中文回答；不要声称已执行任何未实际执行的系统操作。\n"
                            "你不能访问用户电脑、文件、进程、浏览器页面或实时互联网，除非服务端在消息中"
                            "明确提供了对应结果。遇到最新资讯、实时状态、软件是否已完成、账号状态等无法核实"
                            "的内容，必须明确说明“未核实”，不得编造来源、数据、执行结果或引用。\n"
                            f"{get_current_time_context()}\n"
                            "涉及今天、日期、相对时间或当前时间时，必须以以上服务端时间为准，"
                            "不要使用训练数据中的日期或自行猜测时间。\n"
                            + (local_context if local_context else "")
                        ),
                    },
                    *safe_messages,
                ],
                "thinking": {"type": "disabled"},
                "temperature": settings.ai_config.temperature,
                "max_tokens": settings.ai_config.max_tokens,
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        content = payload.get("choices", [{}])[0].get("message", {}).get("content")
        if not content:
            raise RuntimeError("DeepSeek 返回了空响应")
        return content


class OllamaClient:
    """Local-only Ollama chat client.  It never sends a prompt to the internet."""

    def __init__(self, base_url: str, model: str, timeout_seconds: int = 90):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds

    def chat(self, messages: List[Dict[str, Any]], local_context: str = "") -> str:
        safe_messages = []
        for message in messages:
            if message.get("role") not in {"system", "user", "assistant"} or not isinstance(message.get("content"), str):
                continue
            safe_message = {"role": message["role"], "content": message["content"]}
            # Ollama accepts base64 images only for local vision-capable models.
            if isinstance(message.get("images"), list):
                safe_message["images"] = [item for item in message["images"] if isinstance(item, str)][:4]
            safe_messages.append(safe_message)
        if not safe_messages:
            raise ValueError("没有可发送给本地模型的消息")
        system_context = (
            "你是超控助手。用简洁中文回答；不要声称已执行任何未实际执行的本机操作。\n"
            "你只能依据当前对话与服务端提供的本地资料回答。未知或无法验证的内容必须明确说明“未核实”。\n"
            f"{get_current_time_context()}\n{local_context}"
        )
        response = requests.post(
            f"{self.base_url}/api/chat",
            json={"model": self.model, "messages": [{"role": "system", "content": system_context}, *safe_messages], "stream": False,
                  "options": {"temperature": settings.ai_config.temperature, "num_predict": settings.ai_config.max_tokens}},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        content = payload.get("message", {}).get("content")
        if not content:
            raise RuntimeError("本地 Ollama 模型返回了空响应")
        return content


# 会话级权限只存在内存中：刷新浏览器或重启后端后会自动失效。
# 这样即使网页长期打开，也不会把磁盘、联网或应用启动权限永久交给前端。
file_operation_permissions: Dict[str, Path] = {}
pending_file_deletions: Dict[str, Path] = {}
network_search_permissions: set[str] = set()
pending_application_permissions: Dict[str, str] = {}
session_application_permissions: Dict[str, set[str]] = {}
pending_gui_actions: Dict[str, Dict[str, str]] = {}
# 多步骤计划只在内存中短暂保存，确认后立即移除，避免浏览器刷新后仍可执行旧计划。
pending_automation_plans: Dict[str, Dict[str, Any]] = {}
# Controls are intentionally memory-only and tied to a currently running task.
# They disappear after completion/restart, so a stale browser request cannot
# pause or cancel a future task with the same id.
active_automation_controls: Dict[int, Dict[str, Any]] = {}
pending_software_downloads: Dict[str, Dict[str, Any]] = {}
packet_capture_sessions: Dict[str, Dict[str, Any]] = {}
# 网易云搜索词和候选结果只在当前会话内短暂保留；不写入审计日志或数据库。
pending_music_searches: Dict[str, Dict[str, Any]] = {}
pending_music_results: Dict[str, Dict[str, Any]] = {}
pending_application_whitelist_changes: Dict[str, Dict[str, Any]] = {}

# 每次后端启动生成的本地控制令牌。它不写入数据库、日志或磁盘；重启后即失效。
# 令牌用于阻止其他网页借浏览器调用本机的“写入/执行”接口。它不是 Windows
# 账户凭据，也不应被当作管理员授权使用。
LOCAL_CONTROL_TOKEN = secrets.token_urlsafe(48)
# 由服务端签发的会话标识，用于替代前端自行拼出的 session_id。它同样仅
# 存在于当前后端进程，重启后所有目录、联网和应用启动授权都会自然失效。
LOCAL_CONTROL_SESSION_ID = secrets.token_urlsafe(24)
LOCAL_FRONTEND_ORIGINS = {
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:32685",
    "http://127.0.0.1:32685",
    "http://tauri.localhost",
    "https://tauri.localhost",
}


def _is_loopback_request(request: Request) -> bool:
    """Return whether the TCP peer is the local computer, including IPv6 loopback."""
    client_host = (request.client.host if request.client else "").split("%", 1)[0]
    return client_host in {"127.0.0.1", "::1", "localhost"}


def _is_allowed_frontend_origin(request: Request) -> bool:
    """Only the bundled/dev local UI may bootstrap an in-memory control token."""
    return (request.headers.get("origin") or "").rstrip("/").lower() in LOCAL_FRONTEND_ORIGINS


class LocalTaskRuntime:
    """Small in-process task runtime for safe, deduplicated local checks.

    It is intentionally not a general shell executor. Each supported task type
    is registered by a dedicated endpoint and has its own validation, timeout
    and audit path. The runtime only manages state, cancellation boundaries and
    cached results.
    """
    def __init__(self) -> None:
        self.tasks: Dict[str, Dict[str, Any]] = {}
        self.active_keys: Dict[str, str] = {}
        self.security_snapshots: Dict[int, Dict[str, Any]] = {}

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        task = self.tasks.get(task_id)
        return dict(task) if task else None

    def get_snapshot(self, days: int) -> Optional[Dict[str, Any]]:
        snapshot = self.security_snapshots.get(days)
        return dict(snapshot) if snapshot else None

    def create_external_task(self, task_type: str, dedupe_key: str, message: str, metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Register a validated process whose lifecycle is managed elsewhere.

        Packet capture is driven by TShark directly because it needs a live
        process handle for cancellation.  This helper gives it the same task
        state, deduplication and UI contract as the in-runtime task types,
        without turning the runtime into an arbitrary command executor.
        """
        existing_id = self.active_keys.get(dedupe_key)
        active_statuses = {"queued", "running", "capturing", "analysing"}
        if existing_id and self.tasks.get(existing_id, {}).get("status") in active_statuses:
            return {"task": self.get_task(existing_id), "deduplicated": True}
        task_id = secrets.token_urlsafe(12)
        task = {
            "task_id": task_id, "type": task_type, "status": "queued",
            "created_at": time.time(), "started_at": None, "finished_at": None,
            "message": message, "error": None, "result": None,
            "metadata": dict(metadata or {}),
        }
        self.tasks[task_id] = task
        self.active_keys[dedupe_key] = task_id
        return {"task": self.get_task(task_id), "deduplicated": False}

    def update_external_task(self, task_id: str, status: str, message: str, *, result: Optional[Dict[str, Any]] = None, error: Optional[str] = None) -> Optional[Dict[str, Any]]:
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
            # PowerShell/Defender queries are blocking on Windows. Run them in
            # a worker thread so the API keeps serving cached UI requests.
            payload = await asyncio.wait_for(
                asyncio.to_thread(lambda: asyncio.run(get_real_security_status(days))), timeout=90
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
            # Retain only recent task states; snapshots remain separately cached.
            if len(self.tasks) > 100:
                finished = sorted(self.tasks.values(), key=lambda item: item["created_at"])
                for old_task in finished[:len(self.tasks) - 100]:
                    if old_task["status"] in {"completed", "failed", "cancelled"}:
                        self.tasks.pop(old_task["task_id"], None)

    async def run_application_launch(self, app_name: str, app_path: str) -> Dict[str, Any]:
        """Queue one explicit, allow-listed application launch.

        A task can only be created for a path that the caller has already
        validated against the local software index.  This runtime never accepts
        command-line text or arbitrary shell expressions.
        """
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

    async def _execute_application_launch(self, task_id: str, dedupe_key: str, app_name: str, app_path: str) -> None:
        task = self.tasks[task_id]
        task.update({"status": "running", "started_at": time.time(), "message": "正在启动已授权软件"})
        try:
            result = await asyncio.wait_for(asyncio.to_thread(windows_automation.launch_app, app_path, []), timeout=30)
            if result.get("status") != "running":
                raise RuntimeError(result.get("error", "软件未能启动"))
            safe_result = {"process_id": result.get("process_id"), "app_path": app_path}
            task.update({"status": "completed", "finished_at": time.time(), "message": f"已启动 {app_name}", "result": safe_result})
            if security_sandbox:
                security_sandbox.audit_operation(
                    "application_launch", True, f"通过受控任务启动应用程序：{app_name}",
                    {"application_name": app_name, "process_id": result.get("process_id"), "launch_status": "running"},
                )
        except Exception as exc:
            task.update({"status": "failed", "finished_at": time.time(), "message": "软件启动失败", "error": str(exc)[:300]})
            if security_sandbox:
                security_sandbox.audit_operation("application_launch", False, f"受控任务启动失败：{app_name}", {"application_name": app_name, "error_type": type(exc).__name__})
        finally:
            self.active_keys.pop(dedupe_key, None)

    async def run_file_operation(self, operation: str, target_path: Path, runner) -> Dict[str, Any]:
        """Queue a pre-authorized file operation without accepting raw paths later."""
        dedupe_key = f"file:{operation}:{str(target_path).casefold()}"
        existing_id = self.active_keys.get(dedupe_key)
        if existing_id and self.tasks.get(existing_id, {}).get("status") in {"queued", "running"}:
            return {"task": self.get_task(existing_id), "deduplicated": True}
        task_id = secrets.token_urlsafe(12)
        task = {
            "task_id": task_id, "type": f"file_{operation}", "status": "queued",
            "created_at": time.time(), "started_at": None, "finished_at": None,
            "target_name": target_path.name, "message": "文件操作任务已排队", "error": None, "result": None,
        }
        self.tasks[task_id] = task
        self.active_keys[dedupe_key] = task_id
        asyncio.create_task(self._execute_file_operation(task_id, dedupe_key, operation, runner))
        return {"task": self.get_task(task_id), "deduplicated": False}

    async def _execute_file_operation(self, task_id: str, dedupe_key: str, operation: str, runner) -> None:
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
            "task_id": task_id, "type": "software_scan", "status": "queued",
            "created_at": time.time(), "started_at": None, "finished_at": None,
            "message": "D 盘深度扫描已排队" if deep_scan_d_drive else "软件扫描已排队",
            "progress": 0, "stage": "等待扫描器", "current_path": "",
            "completed_steps": 0, "total_steps": 0, "eta_seconds": None,
            "items": [], "error": None, "result": None,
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
            task.update({
                "progress": progress,
                "stage": str(update.get("stage") or "正在扫描"),
                "message": str(update.get("stage") or "正在扫描本机软件"),
                "current_path": str(update.get("current_path") or ""),
                "completed_steps": int(update.get("completed_steps") or 0),
                "total_steps": int(update.get("total_steps") or 0),
                "eta_seconds": eta,
                "items": [{"name": name, "path": path, "status": "discovered"} for name, path in list(software.items())[-12:]],
            })

        try:
            result = await asyncio.to_thread(
                windows_automation.scan_software, None, True, deep_scan_d_drive, receive_progress
            )
            if result.get("status") != "success":
                raise RuntimeError(result.get("error", "软件扫描失败"))
            software = result.get("software") or {}
            verification = result.get("verification") or {}
            task.update({
                "status": "completed", "finished_at": time.time(), "progress": 100,
                "stage": "软件扫描完成", "message": f"扫描完成，发现 {len(software)} 个可启动软件",
                "eta_seconds": 0,
                "items": [{
                    "name": name, "path": path,
                    "status": (verification.get(name) or {}).get("status", "discovered"),
                } for name, path in list(software.items())[-12:]],
                "result": result,
            })
            if security_sandbox:
                security_sandbox.audit_operation(
                    "software_scan", True, f"完成{'D盘深度' if deep_scan_d_drive else '常规'}软件扫描，发现 {len(software)} 项",
                    {"operation_status": "completed", "deep_scan_d_drive": bool(deep_scan_d_drive)},
                )
        except Exception as exc:
            task.update({
                "status": "failed", "finished_at": time.time(), "stage": "扫描失败",
                "message": "软件扫描失败", "error": str(exc)[:300], "eta_seconds": 0,
            })
            if security_sandbox:
                security_sandbox.audit_operation("software_scan", False, "软件扫描失败", {"error_type": type(exc).__name__})
        finally:
            self.active_keys.pop(dedupe_key, None)


local_task_runtime = LocalTaskRuntime()


def local_data_directory() -> Path:
    """Use the SQLite directory as the single writable runtime-data location."""
    database_url = settings.database_url
    if database_url.startswith("sqlite:///"):
        return Path(urllib.parse.unquote(database_url.removeprefix("sqlite:///"))).parent
    return Path(__file__).resolve().parent / "data"


def captures_directory() -> Path:
    directory = local_data_directory() / "captures"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def chat_uploads_directory() -> Path:
    """Keep user-attached chat images in local application data, never cloud storage."""
    directory = local_data_directory() / "chat_uploads"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def local_tessdata_directory() -> Path:
    """Return an ASCII-only OCR language directory for Windows Tesseract."""
    # Some Windows Tesseract builds crash when --tessdata-dir contains non-ASCII
    # characters. Prefer the stable ASCII data directory and only retain the
    # project directory as a development fallback.
    configured = os.environ.get("ASTRA_TESSDATA_DIR", r"C:\\AstraControlData\\tessdata")
    directory = Path(configured)
    if directory.is_dir():
        return directory
    fallback = local_data_directory() / "tessdata"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def configure_local_tesseract(pytesseract_module):
    """Locate the Windows OCR executable and keep language data inside app data."""
    executable_candidates = [
        shutil.which("tesseract"),
        r"C:\\Program Files\\Tesseract-OCR\\tesseract.exe",
        r"C:\\Program Files (x86)\\Tesseract-OCR\\tesseract.exe",
    ]
    executable = next((item for item in executable_candidates if item and Path(item).is_file()), None)
    if not executable:
        raise pytesseract_module.TesseractNotFoundError("Tesseract executable was not found")
    pytesseract_module.pytesseract.tesseract_cmd = str(executable)
    tessdata = local_tessdata_directory()
    if not (tessdata / "eng.traineddata").is_file():
        raise RuntimeError("项目 OCR 语言数据不完整，缺少 eng.traineddata")
    # Avoid passing --tessdata-dir through pytesseract's Windows argument
    # serializer. An environment variable is more reliable for paths with
    # spaces and keeps all subprocesses on the project-managed language data.
    os.environ["TESSDATA_PREFIX"] = str(tessdata) + os.sep
    return tessdata


def prepare_chat_image_for_ocr(source_image):
    """Create an in-memory, OCR-friendly copy without changing the original upload."""
    from PIL import ImageOps

    image = ImageOps.exif_transpose(source_image).convert("L")
    # Small screenshots and mobile photos benefit most from one controlled
    # upscale. Keep large images unchanged to avoid slow, memory-heavy OCR.
    if max(image.size) < 1800:
        image = image.resize((image.width * 2, image.height * 2), resample=image.Resampling.LANCZOS)
    return ImageOps.autocontrast(image, cutoff=1)


def load_local_chat_vision_images(attachments: Any) -> List[str]:
    """Load only explicitly pasted image attachments for a local vision model."""
    if not isinstance(attachments, list):
        return []
    image_payloads: List[str] = []
    for attachment in attachments[:4]:
        if not isinstance(attachment, dict) or attachment.get("input_mode") != "vision":
            continue
        attachment_id = str(attachment.get("attachment_id", ""))
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", attachment_id):
            continue
        matches = list(chat_uploads_directory().glob(f"*-{attachment_id}.*"))
        if len(matches) != 1 or not matches[0].is_file() or matches[0].stat().st_size > 8 * 1024 * 1024:
            continue
        image_payloads.append(base64.b64encode(matches[0].read_bytes()).decode("ascii"))
    return image_payloads


application_preferences_path = local_data_directory() / "application_preferences.json"
# 网络监控仅保留上一轮网卡计数器，用于计算速率；15 分钟未访问会自动过期，
# 不保存报文、通信内容或长期流量历史。
network_monitor_snapshot: Optional[Dict[str, float]] = None
NETWORK_MONITOR_CACHE_TTL_SECONDS = 15 * 60
# 最多保留 30 个 30 秒采样点（约 15 分钟），用于仅在内存中的流量趋势展示。
network_monitor_history = deque(maxlen=30)
# Keys are retained briefly only to avoid repeated audit entries while a
# connection remains active. A timestamp map can be pruned unlike an unbounded
# set of every remote address ever seen.
network_monitor_alert_signatures: Dict[str, float] = {}


def find_tshark() -> Optional[str]:
    """定位 Wireshark 的命令行工具；未安装时返回 None。"""
    candidates = [
        shutil.which("tshark"),
        r"C:\Program Files\Wireshark\tshark.exe",
        r"C:\Program Files (x86)\Wireshark\tshark.exe",
    ]
    return next((candidate for candidate in candidates if candidate and Path(candidate).is_file()), None)


def find_colasoft_capsa() -> Optional[str]:
    """Locate the locally installed Colasoft Capsa/CSNAS desktop application.

    Capsa is intentionally launched as its own trusted desktop application.  The
    technical edition does not expose a documented headless capture API, so this
    platform must not pretend it can read live packets from Capsa.
    """
    candidates = [
        r"D:\科来网络分析系统\CSNAS\Csnas.exe",
        r"C:\Program Files\科来网络分析系统\CSNAS\Csnas.exe",
        r"C:\Program Files (x86)\科来网络分析系统\CSNAS\Csnas.exe",
    ]
    return next((candidate for candidate in candidates if Path(candidate).is_file()), None)

# 第一版仅提供经过人工确认的官方来源；不接受前端传入任意下载 URL。
OFFICIAL_SOFTWARE_CATALOG = {
    "vscode": {
        "name": "Visual Studio Code（Windows 用户安装包）",
        "publisher": "Microsoft",
        "url": "https://update.code.visualstudio.com/latest/win32-x64-user/stable",
        "filename": "VSCodeUserSetup.exe",
    },
}


def load_application_preferences() -> Dict[str, Any]:
    """读取用户维护的软件别名和收藏状态；仅保存名称与路径元数据。"""
    try:
        data = json.loads(application_preferences_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("aliases", {})
            data.setdefault("favorites", [])
            data.setdefault("manual_apps", {})
            data.setdefault("allowed_apps", {})
            return data
        return {"aliases": {}, "favorites": [], "manual_apps": {}, "allowed_apps": {}}
    except (OSError, json.JSONDecodeError):
        return {"aliases": {}, "favorites": [], "manual_apps": {}, "allowed_apps": {}}


def save_application_preferences(preferences: Dict[str, Any]) -> None:
    application_preferences_path.parent.mkdir(parents=True, exist_ok=True)
    application_preferences_path.write_text(json.dumps(preferences, ensure_ascii=False, indent=2), encoding="utf-8")


def get_saved_application_index() -> Dict[str, str]:
    """合并扫描结果与用户手动确认的软件路径。

    手动路径不会被自动扫描覆盖，且在加入时已验证为本机存在的可执行文件。
    """
    index = dict(windows_automation.scanner._load_application_index()) if windows_automation else {}
    manual_apps = load_application_preferences().get("manual_apps", {})
    for name, path in manual_apps.items():
        candidate = Path(str(path))
        if candidate.is_file() and candidate.suffix.lower() == ".exe":
            index[name] = str(candidate)
    return index


def calculate_file_sha256(path: Path) -> str:
    """Calculate a bounded-memory hash for a locally selected executable."""
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def get_persistently_allowed_application(application: str) -> Optional[Dict[str, Any]]:
    """Return a whitelist entry only while its original EXE and hash still match."""
    requested = str(application or "").strip()
    if not requested:
        return None
    preferences = load_application_preferences()
    for name, entry in preferences.get("allowed_apps", {}).items():
        if not isinstance(entry, dict):
            continue
        path = Path(str(entry.get("path", "")))
        matches = {
            str(name).casefold(),
            path.name.casefold(),
            str(path).casefold(),
        }
        if requested.casefold() not in matches or not path.is_file() or path.suffix.lower() != ".exe":
            continue
        try:
            if entry.get("sha256") and calculate_file_sha256(path) != entry["sha256"]:
                logger.warning("已拒绝白名单软件：文件哈希已变化 %s", path)
                return None
        except OSError:
            return None
        return {"name": str(name), **entry, "path": str(path)}
    return None


def is_persistently_allowed_application(application: str) -> bool:
    return get_persistently_allowed_application(application) is not None


def resolve_persistently_allowed_application(application: str) -> str:
    """Use the stored exact path after a hash-verified whitelist lookup."""
    entry = get_persistently_allowed_application(application)
    return entry["path"] if entry else application


class FilePermissionGrantRequest(BaseModel):
    session_id: str
    root_path: str
    allow_external_drive: bool = False


class ApplicationPermissionRequest(BaseModel):
    session_id: str


class GuiPermissionRequest(BaseModel):
    session_id: str


class AutomationPlanPrepareRequest(BaseModel):
    """前端提交的多步骤计划；服务端会先校验，不能直接执行。"""
    session_id: str
    name: str
    actions: List[Dict[str, Any]]


class AutomationPlanConfirmRequest(BaseModel):
    session_id: str
    confirmation_token: str


class SkillWorkflowPrepareRequest(BaseModel):
    """A template request is data-only; it is compiled server-side into safe actions."""
    session_id: str
    template_id: str
    name: Optional[str] = None
    inputs: Dict[str, Any] = {}


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


PROTECTED_SYSTEM_DIRECTORIES = {
    "windows", "program files", "program files (x86)", "programdata",
    "$recycle.bin", "system volume information", "recovery", "boot",
    "perflogs", "documents and settings", "msocache",
}
PROTECTED_SYSTEM_FILES = {"pagefile.sys", "hiberfil.sys", "swapfile.sys"}


def is_protected_system_path(path: Path) -> bool:
    """Keep the file manager out of Windows system locations on C:."""
    if path.drive.lower() != "c:":
        return False
    try:
        parts = path.resolve(strict=False).relative_to(Path(path.anchor)).parts
    except ValueError:
        return True
    return bool(parts) and parts[0].casefold() in PROTECTED_SYSTEM_DIRECTORIES.union(PROTECTED_SYSTEM_FILES)


def record_file_automation(task_name: str, action: Dict[str, Any], status: str, message: str, started_at: float) -> None:
    """将实际文件操作写入自动化历史；仅记录路径和结果，不记录文件内容。"""
    if not data_access:
        return
    try:
        task = data_access.create_automation_task({
            "task_name": task_name,
            "actions": [action],
            "status": "completed" if status == "success" else "failed",
        })
        data_access.save_automation_history(task["task_id"], {
            "status": status,
            "message": message,
            "execution_time": time.perf_counter() - started_at,
        })
    except Exception:
        logger.warning("无法保存文件操作自动化历史", exc_info=True)


def create_authorized_directory(session_id: str, message: str) -> Optional[str]:
    """解析中文创建目录指令。

    此函数只执行受控文件操作：目标必须落在已授权目录中，
    且桌面关键字会被转换为 Windows 实际 Desktop 路径，而非中文显示名称。
    """
    if not re.search(r"(?:创建|新建).{0,30}(?:文件夹|目录)", message):
        return None
    started_at = time.perf_counter()
    root = file_operation_permissions.get(session_id)
    if root is None:
        return "未获文件操作授权。请先点击“授权文件”，选择允许操作的根目录后再试。"

    name_match = re.search(r"(?:名为|名称为|叫)\s*[“\"']?([^“”\"'，。；;]+)", message)
    direct_match = re.search(r"(?:创建|新建)\s*(?:一个)?\s*(?:文件夹|目录)\s+([^，。；;]+)", message)
    folder_name = (name_match or direct_match)
    folder_name = folder_name.group(1).strip() if folder_name else "新建文件夹"
    folder_name = re.sub(r"(?:的)?(?:文件夹|目录)$", "", folder_name).strip()
    if not folder_name or any(part in {".", ".."} for part in Path(folder_name).parts):
        return "文件夹名称无效，请提供一个简单名称，例如：创建名为 项目资料 的文件夹。"

    base_directory = root
    if "桌面" in message:
        desktop_candidates = [Path.home() / "Desktop"]
        one_drive = os.environ.get("OneDrive")
        if one_drive:
            desktop_candidates.append(Path(one_drive) / "Desktop")
        base_directory = next((path for path in desktop_candidates if path.is_dir()), Path.home() / "Desktop")

    target = (base_directory / folder_name).resolve(strict=False)
    target = target.resolve(strict=False)
    if not _is_within(target, root):
        return "拒绝创建：目标路径超出本次授权的根目录。"
    try:
        target.mkdir(parents=True, exist_ok=False)
        result_message = f"已实际创建文件夹：{target}"
        record_file_automation(
            f"聊天指令：创建文件夹 {target.name}",
            {"type": "create_directory", "path": str(target)},
            "success",
            result_message,
            started_at,
        )
        return result_message
    except FileExistsError:
        result_message = f"未创建：同名文件夹已存在：{target}"
        record_file_automation(
            f"聊天指令：创建文件夹 {target.name}",
            {"type": "create_directory", "path": str(target)},
            "failed",
            result_message,
            started_at,
        )
        return result_message
    except OSError as exc:
        result_message = f"创建文件夹失败：{exc}"
        record_file_automation(
            f"聊天指令：创建文件夹 {target.name}",
            {"type": "create_directory", "path": str(target)},
            "failed",
            result_message,
            started_at,
        )
        return result_message


def create_authorized_react_login_project(session_id: str, message: str) -> Optional[str]:
    """Generate a small React login-page project and optionally open VS Code."""
    text = message.lower()
    if not ("react" in text and ("登录" in message or "login" in text) and ("创建" in message or "生成" in message)):
        return None
    root = file_operation_permissions.get(session_id)
    if root is None:
        return "未获文件操作授权。请先点击“授权文件”后，再创建项目。"

    project = root / "react-login-page"
    if project.exists():
        return f"未创建：项目目录已存在，为避免覆盖文件，请先更换名称或处理该目录：{project}"
    try:
        (project / "src").mkdir(parents=True)
        files = {
            "package.json": json.dumps({"name": "react-login-page", "private": True, "version": "1.0.0", "scripts": {"dev": "vite", "build": "vite build"}, "dependencies": {"@vitejs/plugin-react": "latest", "vite": "latest", "react": "latest", "react-dom": "latest"}, "devDependencies": {}}, ensure_ascii=False, indent=2),
            "index.html": '<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8"/><meta name="viewport" content="width=device-width, initial-scale=1.0"/><title>登录</title></head><body><div id="root"></div><script type="module" src="/src/main.jsx"></script></body></html>',
            "src/main.jsx": "import React from 'react';\nimport { createRoot } from 'react-dom/client';\nimport App from './App';\nimport './styles.css';\n\ncreateRoot(document.getElementById('root')).render(<App />);\n",
            "src/App.jsx": "import { useState } from 'react';\n\nexport default function App() {\n  const [email, setEmail] = useState('');\n  const [password, setPassword] = useState('');\n  const [notice, setNotice] = useState('');\n  const submit = (event) => { event.preventDefault(); setNotice(`欢迎，${email || '用户'}！`); };\n  return <main className=\"page\"><form className=\"card\" onSubmit={submit}><h1>欢迎回来</h1><p>登录以继续使用服务</p><label>邮箱<input value={email} onChange={(e) => setEmail(e.target.value)} type=\"email\" required placeholder=\"you@example.com\" /></label><label>密码<input value={password} onChange={(e) => setPassword(e.target.value)} type=\"password\" required placeholder=\"请输入密码\" /></label><button type=\"submit\">登录</button>{notice && <output>{notice}</output>}</form></main>;\n}\n",
            "src/styles.css": "*{box-sizing:border-box}body{margin:0;font-family:Segoe UI,Arial,sans-serif;background:#f3f7ff}.page{min-height:100vh;display:grid;place-items:center;padding:24px}.card{width:min(100%,380px);padding:32px;border-radius:16px;background:#fff;box-shadow:0 16px 40px #1e3a6a22}.card h1{margin:0 0 8px}.card p{color:#667085}.card label{display:grid;gap:7px;margin:18px 0;color:#344054}.card input{padding:12px;border:1px solid #d0d5dd;border-radius:8px;font:inherit}.card button{width:100%;padding:12px;border:0;border-radius:8px;background:#1677ff;color:#fff;font:inherit;font-weight:700;cursor:pointer}.card output{display:block;margin-top:16px;color:#067647}"
        }
        for relative_path, content in files.items():
            (project / relative_path).write_text(content, encoding="utf-8")
    except OSError as exc:
        return f"创建 React 项目失败：{exc}"

    code_candidates = [
        shutil.which("code"),
        os.path.expandvars(r"%LOCALAPPDATA%\\Programs\\Microsoft VS Code\\Code.exe"),
        r"C:\\Program Files\\Microsoft VS Code\\Code.exe",
    ]
    code_executable = next((candidate for candidate in code_candidates if candidate and os.path.isfile(candidate)), None)
    if code_executable and ("vs code" in text or "vscode" in text or "visual studio code" in text):
        try:
            subprocess.Popen([code_executable, str(project)], cwd=str(project), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return f"已创建 React 登录页项目：{project}\n已打开 VS Code。下一步可在该目录运行 npm install 和 npm run dev。"
        except OSError as exc:
            return f"已创建 React 登录页项目：{project}\n打开 VS Code 失败：{exc}"
    return f"已创建 React 登录页项目：{project}\n未检测到 VS Code，项目未被自动打开。"


def request_authorized_deletion(session_id: str, message: str) -> Optional[str]:
    # 删除永远不在解析指令时执行；这里只保存待删目标并返回确认标记，
    # 前端确认后才会调用 delete_confirm 接口真正删除。
    if not any(term in message for term in ("删除", "移除")):
        return None
    root = file_operation_permissions.get(session_id)
    if root is None:
        return "未获文件操作授权。请先点击“授权文件”后，再请求删除。"
    if "react" in message.lower() and ("登录" in message or "login" in message.lower()):
        target = root / "react-login-page"
    else:
        name_match = re.search(r"(?:名为|名称为|叫)\s*[“\"']?([^“”\"'，。；;]+)", message)
        direct_match = re.search(r"(?:删除|移除)\s*(?:文件夹|目录|项目)\s+([^，。；;]+)", message)
        target_name_match = name_match or direct_match
        if not target_name_match or not target_name_match.group(1).strip():
            return "请说明要删除的文件夹或项目名称。"
        target_name = target_name_match.group(1).strip()
        target_name = re.sub(r"(?:的)?(?:文件夹|目录|项目)$", "", target_name).strip()
        if not target_name or Path(target_name).name != target_name:
            return "删除目标名称无效，请只提供文件夹或项目名称。"
        base_directory = root
        if "桌面" in message:
            desktop_candidates = [Path.home() / "Desktop"]
            one_drive = os.environ.get("OneDrive")
            if one_drive:
                desktop_candidates.append(Path(one_drive) / "Desktop")
            base_directory = next((path for path in desktop_candidates if path.is_dir()), Path.home() / "Desktop")
        target = base_directory / target_name
    target = target.resolve(strict=False)
    if not _is_within(target, root) or target == root or is_protected_system_path(target):
        return "拒绝删除：目标必须位于本次授权目录内，且不能是授权根目录本身。"
    if not target.exists():
        return f"未找到要删除的目标：{target}"
    pending_file_deletions[session_id] = target
    return f"__DELETE_CONFIRM__:{target}"


def _normalise_news_query(message: str) -> str:
    """Remove conversational prefixes without altering the user's actual topic."""
    query = re.sub(
        r"^(?:帮我|请|麻烦|给我|我要|我想|现在)?\\s*(?:搜索|搜一下|查找|获取|查看|了解)?\\s*",
        "",
        message,
    ).strip()
    return query or message.strip()


def _fetch_news_items(query: str) -> tuple[List[Dict[str, str]], List[str]]:
    """Read public RSS feeds with source fallback and keep only verifiable fields.

    Search results are intentionally not generated by the language model.  Every
    displayed item carries an original title, source, publication time and link,
    so a user can open the source to verify it independently.
    """
    sources = [
        ("Google 新闻", "https://news.google.com/rss/search?" + urllib.parse.urlencode({
            "q": query, "hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans",
        })),
        ("Bing 新闻", "https://www.bing.com/news/search?" + urllib.parse.urlencode({
            "q": query, "format": "rss", "mkt": "zh-CN",
        })),
    ]
    headers = {"User-Agent": "ChaokongAssistant/1.0 (+local-news-reader)"}
    errors: List[str] = []
    collected: List[Dict[str, str]] = []
    seen_links: set[str] = set()

    for source_name, rss_url in sources:
        try:
            response = requests.get(rss_url, timeout=12, headers=headers)
            response.raise_for_status()
            root = ET.fromstring(response.content)
            items = root.findall("./channel/item")
            if not items:
                errors.append(f"{source_name}未返回可读取的 RSS 条目")
                continue
            for item in items:
                link = (item.findtext("link") or "").strip()
                title = (item.findtext("title") or "无标题").strip()
                if not link or link in seen_links:
                    continue
                seen_links.add(link)
                collected.append({
                    "title": title,
                    "link": link,
                    "published": (item.findtext("pubDate") or "未提供发布时间").strip(),
                    "source": (item.findtext("source") or source_name).strip(),
                    "provider": source_name,
                })
                if len(collected) >= 5:
                    return collected, errors
        except (requests.RequestException, ET.ParseError) as exc:
            logger.info("新闻源不可用: %s: %s", source_name, exc)
            errors.append(f"{source_name}不可用（{type(exc).__name__}）")
    return collected, errors


def run_authorized_web_search(session_id: str, message: str) -> Optional[str]:
    if not any(term in message for term in ("搜索", "搜一下", "新闻", "查找")):
        return None
    if session_id not in network_search_permissions:
        return "未获本次会话的联网搜索授权。请先点击“授权联网”，再发送搜索指令。"
    query = _normalise_news_query(message)
    saved_settings = data_access.get_settings("default") if data_access else {}
    search_mode = str(saved_settings.get("newsSearchMode", "domestic_browser")).strip()
    domestic_engine = str(saved_settings.get("domesticSearchEngine", "baidu")).strip().lower()
    domestic_engines = {
        "baidu": ("百度新闻", "https://news.baidu.com/ns?"),
        "sogou": ("搜狗新闻", "https://news.sogou.com/news?"),
        "360": ("360 新闻", "https://news.so.com/ns?"),
    }
    if search_mode == "domestic_browser":
        engine_name, base_url = domestic_engines.get(domestic_engine, domestic_engines["baidu"])
        parameter = {"word": query, "tn": "news", "cl": "2", "rn": "20"} if domestic_engine == "baidu" else {"query" if domestic_engine == "sogou" else "q": query}
        url = base_url + urllib.parse.urlencode(parameter)
        try:
            # ``os.startfile`` delegates to the user's Windows default browser.
            # It therefore never hard-codes Chrome, Edge or a foreign browser.
            os.startfile(url)
            task = data_access.create_automation_task({"task_name": f"国内新闻搜索：{query}", "actions": [{"type": "domestic_news_search", "query": query, "engine": engine_name, "url": url}], "status": "completed"})
            data_access.save_automation_history(task["task_id"], {"status": "success", "message": f"已在默认浏览器中打开 {engine_name}", "execution_time": 0})
            return f"已在你的默认浏览器中打开 {engine_name} 搜索：{query}\n{url}\n浏览器中的搜索结果由该平台实时提供；本程序不会伪造或读取你的登录信息。"
        except OSError as exc:
            return f"无法调用默认浏览器打开 {engine_name}：{exc}。请确认 Windows 已设置默认浏览器后重试。"

    items, source_errors = _fetch_news_items(query)
    if not items:
        detail = "；".join(source_errors) or "所有已配置新闻源均未返回数据"
        return f"搜索任务未获得可验证的公开新闻结果。原因：{detail}。请检查网络/代理后重试，或换一个更具体的关键词。"

    lines = [f"已检索到可验证的公开新闻：{query}", "以下内容来自 RSS 原文，不由模型生成；请打开链接核验全文。"]
    for index, item in enumerate(items, 1):
        lines.append(f"{index}. {item['title']}\n来源：{item['source']}｜发布时间：{item['published']}｜检索源：{item['provider']}\n{item['link']}")
    if source_errors:
        lines.append("部分新闻源不可用：" + "；".join(source_errors))
    result = "\n\n".join(lines)
    try:
        task = data_access.create_automation_task({"task_name": f"网页搜索：{query}", "actions": [{"type": "web_search", "query": query, "sources": [item["provider"] for item in items]}], "status": "completed"})
        data_access.save_automation_history(task["task_id"], {"status": "success", "message": f"网页搜索完成，获得 {len(items)} 条可验证结果", "execution_time": 0})
    except Exception:
        logger.warning("无法记录网页搜索自动化历史", exc_info=True)
    return result


def open_authorized_website(session_id: str, message: str) -> Optional[str]:
    # 网站打开在“启动本地同名软件”之前处理，例如“打开 QQ 官网”不能启动 QQ 客户端。
    if not any(term in message for term in ("打开", "访问")):
        return None
    websites = {
        "知网": ("https://www.cnki.net", "中国知网"),
        "中国知网": ("https://www.cnki.net", "中国知网"),
        "广西城市职业大学": ("https://www.gxcc.edu.cn", "广西城市职业大学官网"),
        "qq官网": ("https://im.qq.com", "QQ官网"),
        "qq的官网": ("https://im.qq.com", "QQ官网"),
        "腾讯qq官网": ("https://im.qq.com", "QQ官网"),
        "微信官网": ("https://weixin.qq.com/", "微信官网"),
        "微信的官网": ("https://weixin.qq.com/", "微信官网"),
    }
    target = next((value for name, value in websites.items() if name in message.lower()), None)
    if target is None:
        return None
    if session_id not in network_search_permissions:
        return "未获本次会话的联网授权。请先点击“授权联网”，再打开网站。"
    url, name = target
    try:
        browser_candidates = [
            r"C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\\Microsoft\\Edge\\Application\\msedge.exe"),
            r"C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
        ]
        browser = next((path for path in browser_candidates if os.path.isfile(path)), None)
        if browser:
            # Edge's launcher normally exits after forwarding the URL to an
            # existing Edge process.  That is successful, not a failure.
            subprocess.Popen([browser, "--new-window", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return f"已交给 Microsoft Edge 打开{name}：{url}"
        if webbrowser.open(url, new=2):
            return f"已请求默认浏览器打开{name}：{url}"
        return f"无法调用浏览器打开{name}。"
    except Exception as exc:
        return f"打开{name}失败：{exc}"

# ========== AI引擎类（支持任意软件识别+执行） ==========
class AIEngine:
    def __init__(self, model_path, config):
        self.model_path = model_path
        self.config = config
        # 初始化文件扫描器（用于查找应用路径）
        self.scanner = FileScanner()
        # 初始化自动化服务（后续由外部注入）
        self.automation_service = None  # 新增：自动化服务实例
        
    def set_automation_service(self, service):
        """新增：注入自动化服务实例（关键）"""
        self.automation_service = service
        
    def load_model(self):
        pass
    
    def parse_intent(self, user_message):
        """核心：解析用户指令的意图（支持任意软件）"""
        user_msg = user_message.lower().strip()
        intent = {
            "type": "unknown",
            "action": None,
            "app_name": None,
            "app_path": None,
            "message": "无法识别的指令"
        }

        # 只有明确的祈使句才允许进入自动化。诸如“为什么打不开微信”、
        # “能否打开设置”是咨询而非执行请求，不能因包含“打开”就触发本机操作。
        question_markers = ("为什么", "为何", "怎么", "如何", "能否", "是否", "可不可以", "无法", "打不开", "不能", "失败", "原因", "问题")
        command_pattern = r"^(?:帮我|请|麻烦|给我|我要|我想|现在)?\s*(?:打开|启动|运行|关闭|退出|终止|扫描软件|显示系统信息|查看系统信息|获取系统信息)"
        narrative_markers = ("以后", "之后", "的时候", "时会", "卡住", "闪退", "无响应")
        if any(marker in user_msg for marker in question_markers + narrative_markers) or not re.match(command_pattern, user_msg):
            return intent

        # 定义「软件名称-关键词」映射（可自定义添加）
        app_keywords = {
            "notepad": ["记事本", "notepad"],
            "chrome": ["谷歌浏览器", "chrome", "浏览器"],
            "edge": ["edge", "微软浏览器", "edge浏览器"],
            "calc": ["计算器", "calc"],
            "word": ["word", "文字", "文档"],
            "excel": ["excel", "表格"],
            "ppt": ["ppt", "演示文稿"],
            "settings": ["设置", "系统设置", "windows 设置"],
            "cmd": ["cmd", "命令提示符", "命令行"],
            "powershell": ["powershell", "电源外壳"],
            "paint": ["画图", "paint"],
            "winrar": ["winrar", "压缩包", "解压"],
            "cloudmusic": ["网易云音乐", "网易云"],  # 修正关键词为cloudmusic
            "netease-cloud-music": ["网易云音乐", "网易云"],
            "wechat": ["微信", "微信电脑版"],  # 新增：微信关键词
            "qq": ["QQ", "腾讯QQ", "扣扣"],    # 新增：QQ关键词
            "huorong": ["火绒", "火绒安全", "火绒杀毒"]  # 新增：火绒关键词
        }

        # 1. 识别「打开应用」意图
        if any(key in user_msg for key in ["打开", "启动", "运行"]):
            # 匹配软件名称
            target_app = None
            for app_name, keywords in app_keywords.items():
                if any(kw.lower() in user_msg for kw in keywords):
                    target_app = app_name
                    break

            # Also recognize applications saved by an explicit scan.  This
            # lets users open software that was not hard-coded in app_keywords.
            discovered_apps = get_saved_application_index()
            if not target_app:
                preferences = load_application_preferences()
                for alias, app_name in preferences.get("aliases", {}).items():
                    if alias.casefold() in user_msg and app_name in discovered_apps:
                        target_app = app_name
                        break
            if not target_app:
                for app_name, app_path in discovered_apps.items():
                    aliases = {app_name.lower(), Path(app_path).stem.lower()}
                    if any(alias and alias in user_msg for alias in aliases):
                        target_app = app_name
                        break
            
            if not target_app:
                intent["action"] = "launch"
                intent["message"] = "未识别到具体软件名称，请说明要打开的软件（如：打开浏览器、打开Word）"
                return intent

            # Mark this as a local automation request even when the executable
            # is not installed, so it does not fall through to the chat model.
            intent["action"] = "launch"
            intent["app_name"] = target_app

            if target_app == "settings":
                intent["type"] = "launch_app"
                intent["app_path"] = "settings"
                intent["message"] = "识别到指令：打开 Windows 设置"
                return intent
            
            # 扫描该软件的路径
            # 优先使用已扫描/手动确认的索引，避免每次“打开软件”都重新遍历磁盘。
            software_paths = dict(discovered_apps)
            if target_app not in software_paths:
                software_paths = self.scanner.scan_installed_software(keywords=[target_app])
            if target_app not in software_paths:
                # 兼容cloudmusic和netease-cloud-music
                if target_app == "netease-cloud-music" and "cloudmusic" in software_paths:
                    target_app = "cloudmusic"
                else:
                    intent["message"] = f"未找到「{target_app}」软件，请确认是否安装"
                    return intent
            
            # 构造意图（显示友好名称）
            friendly_name = next((kw for kw in app_keywords.get(target_app, []) if not kw.islower()), target_app)
            # 网易云已登录时，“打开并播放”可通过 Windows 的媒体播放键
            # 恢复当前队列；不涉及账号、搜索关键词或音乐内容。
            play_requested = target_app in {"cloudmusic", "netease-cloud-music"} and any(
                word in user_msg for word in ("播放", "放歌", "听歌")
            )
            intent["type"] = "launch_and_play_media" if play_requested else "launch_app"
            intent["action"] = "launch_and_play" if play_requested else "launch"
            intent["app_name"] = target_app
            intent["app_path"] = software_paths[target_app]
            intent["message"] = (
                f"识别到指令：打开「{friendly_name}」并播放当前音乐队列"
                if play_requested else f"识别到指令：打开「{friendly_name}」，路径：{software_paths[target_app]}"
            )
            return intent

        # 2. 识别「关闭应用」意图
        elif any(key in user_msg for key in ["关闭", "退出", "终止"]):
            # 匹配软件名称
            target_app = None
            for app_name, keywords in app_keywords.items():
                if any(kw.lower() in user_msg for kw in keywords):
                    target_app = app_name
                    break
            
            if not target_app:
                intent["message"] = "未识别到具体软件名称，请说明要关闭的软件（如：关闭记事本、关闭浏览器）"
                return intent
            
            intent["type"] = "kill_app"
            intent["action"] = "kill"
            intent["app_name"] = target_app
            friendly_name = next(kw for kw in app_keywords[target_app] if not kw.islower())
            intent["message"] = f"识别到指令：关闭「{friendly_name}」"
            return intent

        # 3. 识别「系统信息」意图
        elif any(key in user_msg for key in ["系统信息", "cpu", "内存", "状态"]):
            intent["type"] = "system_info"
            intent["action"] = "system_info"
            intent["message"] = "识别到指令：获取系统信息"
            return intent
        
        # 4. 识别「扫描软件」意图
        elif "扫描软件" in user_msg:
            intent["type"] = "scan_software"
            intent["action"] = "scan_software"
            intent["message"] = "识别到指令：扫描已安装软件"
            return intent

        return intent
    
    def manage_dialog(self, session_id, user_message, intent=None):
        """增强版：识别意图 + 执行操作 + 返回结果（核心）"""
        # 1. 解析意图。调用方可传入已解析的 intent，避免权限检查后重复解析。
        intent = intent or self.parse_intent(user_message)
        started_at = time.perf_counter()
        history_status = None
        history_message = ""
        
        # 2. 执行操作（如果有自动化服务）
        execution_result = ""
        if self.automation_service and intent["type"] != "unknown":
            try:
                if intent["type"] in {"launch_app", "launch_and_play_media"}:
                    # 执行：打开应用
                    result = self.automation_service.launch_app(
                        app_path=intent["app_path"],
                        args=[]
                    )
                    if result["status"] == "running":
                        # 创建进程是可验证的事实；它不代表窗口已加载完成或
                        # 软件内部任务已完成，因此不能把它表述成“全部完成”。
                        intent["execution_evidence"] = [{
                            "label": "进程标识",
                            "value": str(result.get("process_id") or "系统协议启动（未返回 PID）"),
                        }]
                        if intent["type"] == "launch_and_play_media":
                            # Give the application a short, bounded time to restore its
                            # already-signed-in main window, then send the system media
                            # key.  This resumes the existing queue without inspecting UI.
                            time.sleep(2)
                            playback = self.automation_service.play_media()
                            if playback["status"] == "success":
                                execution_result = f"\n✅ 操作结果：已打开「{intent['app_name']}」并发送播放指令"
                                history_status = "success"
                                history_message = f"已启动 {intent['app_name']} 并播放当前队列"
                            else:
                                execution_result = f"\n⚠️ 已打开「{intent['app_name']}」，但播放指令未发送：{playback['error']}"
                                history_status = "failed"
                                history_message = playback["error"]
                        else:
                            execution_result = f"\n✅ 操作结果：成功打开「{intent['app_name']}」，进程ID：{result['process_id']}"
                            history_status = "success"
                            history_message = f"已启动 {intent['app_name']}"
                    else:
                        execution_result = f"\n❌ 操作结果：打开失败，原因：{result['error']}"
                        history_status = "failed"
                        history_message = result.get("error", "启动失败")
                
                elif intent["type"] == "kill_app":
                    # 执行：关闭应用（先找进程ID）
                    processes = self.automation_service.automation.list_processes()
                    target_pid = None
                    app_name = intent["app_name"]
                    # 兼容cloudmusic进程名
                    if app_name == "netease-cloud-music":
                        app_name = "cloudmusic"
                    
                    for proc in processes:
                        if proc.get("name") and app_name in proc.get("name").lower():
                            target_pid = proc.get("pid")
                            break
                    
                    if target_pid:
                        result = self.automation_service.kill_app(target_pid)
                        if result["status"] == "success":
                            execution_result = f"\n✅ 操作结果：成功关闭「{intent['app_name']}」，进程ID：{target_pid}"
                            history_status = "success"
                            history_message = f"已关闭 {intent['app_name']}"
                        else:
                            execution_result = f"\n❌ 操作结果：关闭失败，原因：{result['error']}"
                            history_status = "failed"
                            history_message = result.get("error", "关闭失败")
                    else:
                        execution_result = f"\n❌ 操作结果：未找到「{intent['app_name']}」的运行进程"
                        history_status = "failed"
                        history_message = f"未找到 {intent['app_name']} 的运行进程"
                
                elif intent["type"] == "system_info":
                    # 执行：获取系统信息
                    sys_info = self.automation_service.get_system_info()
                    execution_result = f"\n✅ 系统信息：\nCPU使用率：{sys_info.get('cpu_usage', 0)}%\n内存使用率：{sys_info.get('memory_usage', {}).get('percent', 0)}%\n系统：{sys_info.get('os', 'Windows')}"
                    history_status = "success"
                    history_message = "系统信息读取完成"
                
                elif intent["type"] == "scan_software":
                    # 执行：扫描软件
                    scan_result = self.automation_service.scan_software()
                    if scan_result["status"] == "success":
                        software_list = "\n".join([f"- {name}: {path}" for name, path in scan_result["software"].items()])
                        execution_result = f"\n✅ 扫描结果：\n{software_list}"
                        history_status = "success"
                        history_message = f"扫描到 {len(scan_result['software'])} 个软件"
                    else:
                        execution_result = f"\n❌ 扫描失败：{scan_result['error']}"
                        history_status = "failed"
                        history_message = scan_result.get("error", "扫描失败")
            
            except Exception as e:
                execution_result = f"\n❌ 操作执行失败：{str(e)}"
                history_status = "failed"
                history_message = str(e)
        
        # 3. 拼接回复（意图说明 + 操作结果）
        final_response = intent["message"] + execution_result
        if history_status:
            intent["automation_history"] = {
                "status": history_status,
                "message": history_message,
                "execution_time": time.perf_counter() - started_at,
            }
            execution_type = intent.get("type")
            if history_status == "success" and execution_type in {"launch_app", "launch_and_play_media"}:
                # A launched process can still be on a login/loading screen.
                intent["execution_report"] = {
                    "state": "process_started",
                    "verified": False,
                    "verification": "已确认本机启动调用返回运行状态；尚未验证窗口可交互或软件内部任务完成。",
                }
            elif history_status == "success":
                intent["execution_report"] = {
                    "state": "completed",
                    "verified": True,
                    "verification": "本机接口已返回成功结果。",
                }
            else:
                intent["execution_report"] = {
                    "state": "failed",
                    "verified": True,
                    "verification": "本机接口已返回失败结果，未将操作标记为完成。",
                }
        return final_response

# ========== 关键修改2：封装真实的Windows自动化服务 ==========
class WindowsAutomationService:
    def __init__(self, sandbox):
        self.sandbox = sandbox
        self.automation = RealWindowsAutomation()
        self.scanner = FileScanner()
        
    def execute_command(self, command, timeout):
        """执行系统命令（调用真实实现）"""
        try:
            result = self.automation.execute_command(command, timeout)
            return result
        except Exception as e:
            # 兼容模拟返回格式
            return type('obj', (object,), {
                "exit_code": -1,
                "stdout": "",
                "stderr": str(e),
                "execution_time": 0
            })
    
    def launch_app(self, app_path, args):
        """启动应用程序（调用真实实现）。

        这里不通过窗口标题判断成功，以避免不同软件版本窗口类名不同导致
        “软件已启动但页面报失败”的误判。
        """
        try:
            if app_path == "settings":
                os.startfile("ms-settings:")
                return {"status": "running", "process_id": None, "app_path": "ms-settings:"}
            # 如果传入的是应用名（如notepad），自动扫描路径
            if not os.path.exists(app_path):
                software_paths = self.scanner.scan_installed_software(keywords=[app_path])
                if app_path in software_paths:
                    app_path = software_paths[app_path]
                else:
                    # 兼容cloudmusic
                    if app_path == "netease-cloud-music" and "cloudmusic" in software_paths:
                        app_path = software_paths["cloudmusic"]
                    else:
                        return {
                            "status": "failed",
                            "error": f"未找到应用程序：{app_path}"
                        }
            
            # 启动应用（优先用类名）
            window_class = None
            if "notepad" in app_path.lower():
                window_class = "Notepad"
            elif "cloudmusic" in app_path.lower():
                window_class = "Chrome_WidgetWin_0"  # 网易云音乐窗口类名
            elif "wechat" in app_path.lower():
                window_class = "WeChatMainWndForPC"  # 新增：微信窗口类名
            elif "qq" in app_path.lower():
                window_class = "TXGuiFoundation"     # 新增：QQ窗口类名
            elif "huorong" in app_path.lower():
                window_class = "HuorongMainFrame"    # 新增：火绒窗口类名
            
            result = self.automation.launch_app(
                app_path=app_path,
                args=args,
                # A process remaining alive is the reliable cross-application
                # launch signal.  Window class names vary by version and a
                # mismatch must not terminate a successfully launched program.
                wait_for_window=False,
                window_class=None,
                timeout=15
            )
            return result
        except Exception as e:
            return {
                "status": "failed",
                "error": str(e),
                "process_id": None,
                "app_path": app_path
            }

    def play_media(self) -> Dict[str, Any]:
        """Send the Windows media-play key without reading or controlling app UI."""
        try:
            # VK_MEDIA_PLAY_PAUSE is handled by Windows' media session.  It is
            # intentionally limited to playback and cannot type into a window.
            media_play_pause = 0xB3
            key_up = 0x0002
            ctypes.windll.user32.keybd_event(media_play_pause, 0, 0, 0)
            ctypes.windll.user32.keybd_event(media_play_pause, 0, key_up, 0)
            return {"status": "success", "message": "已发送 Windows 媒体播放指令"}
        except Exception as exc:
            logger.error("发送媒体播放指令失败: %s", exc)
            return {"status": "failed", "error": str(exc)}
    
    def get_system_info(self):
        """获取系统信息（调用真实实现）"""
        try:
            return self.automation.get_system_info()
        except Exception as e:
            # 降级返回基础信息
            return {
                "cpu_usage": psutil.cpu_percent(interval=1),
                "memory_usage": psutil.virtual_memory().percent,
                "os": "Windows 10/11",
                "python_version": sys.version,
                "error": str(e)
            }
    
    def scan_software(self, keywords=None, refresh: bool = False, deep_scan_d_drive: bool = False, progress_callback=None):
        """新增：扫描已安装软件"""
        try:
            if not keywords:
                keywords = ["notepad", "chrome", "word", "excel", "ppt", "edge", "cloudmusic", "wechat", "qq", "huorong"]
            software_paths = self.scanner.scan_installed_software(keywords=keywords, refresh=refresh, deep_scan_d_drive=deep_scan_d_drive, progress_callback=progress_callback)
            verification = {}
            software_items = list(software_paths.items())
            for item_index, (name, path) in enumerate(software_items, start=1):
                verification[name] = self.scanner.get_application_verification(name, path)
                if progress_callback:
                    progress_callback({
                        "progress": 94 + round((item_index / max(1, len(software_items))) * 5),
                        "stage": "正在静态验证软件路径",
                        "current_path": path,
                        "completed_steps": item_index,
                        "total_steps": len(software_items),
                        "software": dict(software_paths),
                    })
            return {
                "status": "success",
                "software": software_paths,
                "verification": verification
            }
        except Exception as e:
            return {
                "status": "failed",
                "error": str(e)
            }
    
    def kill_app(self, process_id):
        """终止应用程序"""
        try:
            success = self.automation.kill_process(process_id)
            return {
                "status": "success" if success else "failed",
                "process_id": process_id
            }
        except Exception as e:
            return {
                "status": "failed",
                "error": str(e),
                "process_id": process_id
            }

# ========== 新增：自动化任务模型 ==========
class AutomationTask(BaseModel):
    task_name: str
    actions: List[Dict]  # 操作列表（如[{"type":"launch_app", "app_name":"notepad"}]）
    cron: str = "* * * * *"  # 定时规则（默认每分钟）
    status: str = "pending"

class TaskRunRequest(BaseModel):
    task_id: int
    session_id: str = "default"


class DashboardAutomationRequest(BaseModel):
    type: str
    name: str
    parameters: Optional[str] = None

# Create the log directory before opening the file handler.
os.makedirs("logs", exist_ok=True)

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('logs/app.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# 全局服务实例
data_access: Optional[DataAccess] = None
ai_engine: Optional[AIEngine] = None
windows_automation: Optional[WindowsAutomationService] = None
security_sandbox: Optional[SecuritySandbox] = None
deepseek_client: Optional[DeepSeekClient] = None


# 工具函数：生成当前时间戳
def get_current_timestamp() -> str:
    """生成ISO格式的当前时间戳"""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def get_current_time_context() -> str:
    """Return the server clock for every model request in a stable, explicit format."""
    now_utc = datetime.now(timezone.utc)
    local_time = now_utc.astimezone()
    return (
        "服务端当前真实时间（来自运行服务的操作系统时钟）："
        f"UTC {now_utc.isoformat(timespec='seconds')}；"
        f"本地 {local_time.isoformat(timespec='seconds')}。"
    )


def read_powershell_json(command: str) -> Optional[Any]:
    """Run a fixed, read-only PowerShell query and decode its JSON output."""
    try:
        # Windows PowerShell follows the active console code page by default.
        # Force UTF-8 so Chinese Defender/Event Log messages cannot break JSON decoding.
        utf8_command = "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); " + command
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", utf8_command],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            check=False,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return None
        return json.loads(result.stdout.strip())
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None


def upsert_local_security_events(candidates: List[Dict[str, Any]]) -> None:
    """Persist only de-duplicated, non-sensitive investigation summaries."""
    if not data_access:
        return
    for candidate in candidates:
        try:
            data_access.upsert_security_event(candidate)
        except Exception as exc:
            logger.warning("写入安全事件失败: %s", exc)


def get_security_alert_policy() -> Dict[str, Any]:
    """Return persisted, bounded alert thresholds used by real collectors."""
    defaults = {
        "connection_warning_threshold": 20,
        "signature_stale_days": 7,
        "pending_updates_warning_threshold": 1,
        "monitor_defender_events": True,
        "monitor_connection_count": True,
        "monitor_sensitive_ports": True,
    }
    if not data_access:
        return defaults
    saved = data_access.get_settings("security_alert_policy") or {}
    return {**defaults, **{key: saved[key] for key in defaults if key in saved}}


def validate_security_alert_policy(raw_policy: Dict[str, Any]) -> Dict[str, Any]:
    """Validate alert thresholds before they affect background monitoring."""
    policy = get_security_alert_policy()
    policy.update({key: value for key, value in raw_policy.items() if key in policy})
    policy["connection_warning_threshold"] = int(policy["connection_warning_threshold"])
    policy["signature_stale_days"] = int(policy["signature_stale_days"])
    policy["pending_updates_warning_threshold"] = int(policy["pending_updates_warning_threshold"])
    if not 1 <= policy["connection_warning_threshold"] <= 500:
        raise ValueError("单进程连接告警阈值应在 1 到 500 之间")
    if not 1 <= policy["signature_stale_days"] <= 60:
        raise ValueError("病毒库过期天数应在 1 到 60 之间")
    if not 1 <= policy["pending_updates_warning_threshold"] <= 100:
        raise ValueError("待更新告警阈值应在 1 到 100 之间")
    for key in ("monitor_defender_events", "monitor_connection_count", "monitor_sensitive_ports"):
        policy[key] = bool(policy[key])
    return policy


def parse_windows_timestamp(value: Any) -> Optional[datetime]:
    """Best-effort parser for PowerShell JSON timestamps used in maintenance checks."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def record_chat_automation(intent: Dict[str, Any]) -> None:
    """Persist a completed local chat automation so it appears in the dashboard."""
    history = intent.get("automation_history")
    if not data_access or not history:
        return

    action_type = intent.get("type")
    action_names = {
        "launch_app": "打开软件",
        "kill_app": "关闭软件",
        "scan_software": "扫描软件",
        "system_info": "读取系统信息",
    }
    if action_type not in action_names:
        return

    target_name = intent.get("app_name") or ""
    task_name = f"聊天指令：{action_names[action_type]}{(' ' + target_name) if target_name else ''}"
    action = {"type": action_type}
    if intent.get("app_path"):
        action["app_path"] = intent["app_path"]
    if target_name:
        action["app_name"] = target_name

    try:
        task = data_access.create_automation_task({
            "task_name": task_name,
            "actions": [action],
            "status": "completed" if history["status"] == "success" else "failed",
        })
        data_access.save_automation_history(task["task_id"], history)
    except Exception:
        logger.warning("无法保存聊天自动化历史", exc_info=True)


def request_gui_automation(session_id: str, message: str) -> Optional[str]:
    """Parse a small, explicit GUI command grammar and require confirmation before execution."""
    click_match = re.search(r"在[「\"']?(.+?)[」\"']?中点击[「\"']?(.+?)[」\"']?$", message.strip())
    type_match = re.search(r"在[「\"']?(.+?)[」\"']?中向[「\"']?(.+?)[」\"']?输入[「\"']?(.+?)[」\"']?$", message.strip())
    focus_match = re.search(r"(?:聚焦|切换到)[「\"']?(.+?)[」\"']?窗口?$", message.strip())
    if not any((click_match, type_match, focus_match)):
        return None
    if type_match and any(word in type_match.group(3).lower() for word in ("密码", "password", "验证码", "verification code")):
        return "为保护账号安全，不能自动输入密码或验证码；请在窗口中手动输入。"
    if click_match:
        plan = {"action": "click", "window": click_match.group(1), "control": click_match.group(2)}
    elif type_match:
        plan = {"action": "type", "window": type_match.group(1), "control": type_match.group(2), "text": type_match.group(3)}
    else:
        plan = {"action": "focus", "window": focus_match.group(1)}
    pending_gui_actions[session_id] = plan
    return "__GUI_CONFIRM__:" + json.dumps(plan, ensure_ascii=False)


def request_netease_music_search(session_id: str, message: str) -> Optional[str]:
    """Create a short-lived confirmation for an explicit NetEase music search."""
    text = message.strip()
    if not any(name in text for name in ("网易云", "网易云音乐")):
        return None
    # Support both explicit search wording and natural commands such as
    # “打开网易云播放周杰伦的晴天”.  Plain “播放音乐/当前队列” remains
    # a media-resume command and deliberately does not invent a search term.
    match = re.search(r"(?:搜索|搜一下|查找)(?:歌曲|音乐)?[：:\\s]*[「\"']?(.+?)[」\"']?$", text)
    if not match:
        match = re.search(r"(?:播放|放)(?:歌曲|音乐)?[：：\\s]*[「\"']?(.+?)[」\"']?$", text)
    if not match:
        return None
    query = match.group(1).strip(" 。！？!?，,")
    generic_play_requests = {"音乐", "歌", "歌曲", "当前音乐", "当前歌曲", "当前队列", "一首歌"}
    if query.casefold() in generic_play_requests:
        return None
    if not query or len(query) > 80:
        return "请输入不超过 80 个字符的歌曲、歌手或专辑关键词。"
    token = secrets.token_urlsafe(18)
    pending_music_searches[session_id] = {"token": token, "query": query, "created_at": time.time()}
    return "__MUSIC_SEARCH_CONFIRM__:" + json.dumps({"token": token, "query": query}, ensure_ascii=False)


def _find_netease_music_window():
    """Return a visible NetEase window through Windows UI Automation, if present."""
    from pywinauto import Desktop
    desktop = Desktop(backend="uia")
    for window in desktop.windows(title_re=r".*(网易云|NetEase Cloud Music).*", visible_only=True):
        try:
            if window.is_visible():
                return window
        except Exception:
            continue
    # Some NetEase builds expose an empty or dynamic window title.  Fall back
    # to the verified CloudMusic process instead of relying solely on title.
    process_ids = []
    for process in psutil.process_iter(["pid", "name"]):
        try:
            process_name = (process.info.get("name") or "").casefold()
            if "cloudmusic" in process_name or "netease" in process_name:
                process_ids.append(process.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    for process_id in process_ids:
        try:
            for window in desktop.windows(process=process_id, visible_only=True):
                if window.is_visible():
                    return window
        except Exception:
            continue
    return None


def _ensure_netease_music_window():
    """Find the logged-in client or start its verified executable once."""
    window = _find_netease_music_window()
    if window:
        return window
    if not windows_automation:
        raise RuntimeError("本地自动化服务尚未启动")
    applications = get_saved_application_index()
    app_path = applications.get("cloudmusic") or applications.get("netease-cloud-music")
    if not app_path:
        for path in applications.values():
            if "cloudmusic" in Path(path).name.lower():
                app_path = path
                break
    if not app_path:
        discovered = windows_automation.scanner.scan_installed_software(keywords=["cloudmusic"])
        app_path = discovered.get("cloudmusic")
    if not app_path:
        raise RuntimeError("未找到已验证的网易云音乐程序，请先在软件库扫描或添加路径")
    result = windows_automation.launch_app(app_path, [])
    if result.get("status") != "running":
        raise RuntimeError(result.get("error", "网易云音乐启动失败"))
    # Start-up is bounded.  A missing window becomes a clear error rather than
    # continuing to send keyboard input to another application.
    deadline = time.time() + 8
    while time.time() < deadline:
        window = _find_netease_music_window()
        if window:
            return window
        time.sleep(0.5)
    raise RuntimeError("网易云音乐窗口未在 8 秒内就绪")


def _visible_netease_candidates(window, query: str) -> List[Dict[str, str]]:
    """Extract up to five visible, non-navigation labels from the result view."""
    ignored_labels = {
        "发现音乐", "播客", "视频", "关注", "直播", "私人FM", "我的音乐", "本地与下载",
        "最近播放", "创建的歌单", "收藏的歌单", "搜索", "音乐", "歌手", "专辑", "歌单",
        "用户", "综合", "单曲", "播放全部", "收藏", "下载", "评论", "分享",
    }
    labels: List[str] = []
    try:
        controls = window.descendants()
    except Exception:
        controls = []
    for control in controls:
        try:
            text = control.window_text().strip()
            visible = control.is_visible()
        except Exception:
            continue
        if (not visible or len(text) < 2 or len(text) > 100 or text in ignored_labels
                or text == query or text in labels):
            continue
        labels.append(text)
        if len(labels) >= 5:
            break
    return [{"index": index, "title": title} for index, title in enumerate(labels, start=1)]


class MusicSearchError(RuntimeError):
    """A user-safe error that identifies which local UI-automation stage failed."""

    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage = stage


def search_netease_music(query: str) -> List[Dict[str, str]]:
    """Search a user-confirmed query in the existing client without reading account data."""
    from pywinauto.keyboard import send_keys
    try:
        window = _ensure_netease_music_window()
    except Exception as exc:
        raise MusicSearchError("定位网易云窗口", str(exc)) from exc
    try:
        window.set_focus()
    except Exception as exc:
        raise MusicSearchError("聚焦网易云窗口", f"无法聚焦网易云窗口：{exc}") from exc
    try:
        # Ctrl+F is NetEase Cloud Music's search shortcut.  vk_packet enables
        # Unicode song and artist keywords without touching the clipboard.
        send_keys("^f")
        time.sleep(0.4)
        send_keys("^a")
        send_keys(query, vk_packet=True)
        send_keys("{ENTER}")
    except Exception as exc:
        raise MusicSearchError("输入搜索关键词", f"无法向网易云发送搜索快捷键：{exc}") from exc
    time.sleep(2)
    try:
        candidates = _visible_netease_candidates(window, query)
    except Exception as exc:
        raise MusicSearchError("读取搜索结果", f"无法读取网易云搜索结果：{exc}") from exc
    if not candidates:
        raise MusicSearchError(
            "读取搜索结果",
            "已发送搜索指令，但当前网易云版本没有向 Windows 提供可读取的歌曲结果控件",
        )
    return candidates


def play_netease_candidate(title: str) -> None:
    """Double-click the user-selected visible result; no coordinates or hidden controls are used."""
    window = _ensure_netease_music_window()
    window.set_focus()
    matches = []
    for control in window.descendants():
        try:
            if control.is_visible() and control.window_text().strip() == title:
                matches.append(control)
        except Exception:
            continue
    if not matches:
        raise RuntimeError("搜索结果已变化，未能重新定位该歌曲；请重新搜索后选择")
    try:
        matches[0].double_click_input()
    except Exception as exc:
        raise RuntimeError(f"无法点击所选歌曲：{exc}") from exc


def record_music_automation(status: str, message: str, started_at: float) -> None:
    """Record only result metadata; never persist the song-search query or title."""
    if not data_access:
        return
    try:
        task = data_access.create_automation_task({
            "task_name": "聊天指令：网易云音乐搜索/播放",
            "actions": [{"type": "netease_music_search"}],
            "status": "completed" if status == "success" else "failed",
        })
        data_access.save_automation_history(task["task_id"], {
            "status": status, "message": message,
            "execution_time": time.perf_counter() - started_at,
        })
    except Exception:
        logger.warning("无法保存网易云自动化历史", exc_info=True)


def execute_confirmed_gui_action(plan: Dict[str, str]) -> Dict[str, Any]:
    """Execute one confirmed UIA action. No coordinates, passwords or arbitrary scripts are accepted."""
    window_title = plan.get("window", "").strip()
    if not window_title:
        return {"status": "failed", "error": "未提供窗口名称"}
    try:
        from pywinauto import Desktop
        window = Desktop(backend="uia").window(title_re=f".*{re.escape(window_title)}.*")
        window.wait("visible", timeout=10)
        window.set_focus()
        if plan["action"] == "focus":
            return {"status": "success", "message": f"已聚焦窗口：{window_title}"}
        control_name = plan.get("control", "").strip()
        if not control_name:
            return {"status": "failed", "error": "未提供控件名称"}
        control = window.child_window(title=control_name)
        control.wait("enabled", timeout=5)
        if plan["action"] == "click":
            control.click_input()
            return {"status": "success", "message": f"已点击：{control_name}"}
        control.set_edit_text(plan.get("text", ""))
        return {"status": "success", "message": f"已向 {control_name} 输入文本"}
    except Exception as exc:
        return {"status": "failed", "error": str(exc)}


def validate_automation_plan(actions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """将前端步骤规范化为受控动作。

    计划不接受任意脚本、坐标点击、密码或验证码。这样多步骤任务只能组合
    已存在的安全能力：启动白名单软件、命名控件操作和短暂等待。
    """
    if not 1 <= len(actions) <= 8:
        raise ValueError("任务必须包含 1 到 8 个步骤")

    normalized: List[Dict[str, Any]] = []
    blocked_words = ("密码", "password", "验证码", "verification code")
    for index, raw_action in enumerate(actions, start=1):
        action_type = str(raw_action.get("type", "")).strip()
        if action_type == "create_folder":
            session_id = str(raw_action.get("session_id", "")).strip()
            name = str(raw_action.get("name", "")).strip()
            parent_path = str(raw_action.get("parent_path", "")).strip()
            if not session_id:
                raise ValueError("创建文件夹工作流缺少本次会话授权")
            if not name or len(name) > 120 or name in {".", ".."} or any(char in name for char in '<>:"/\\|?*'):
                raise ValueError(f"第 {index} 步的文件夹名称无效")
            candidate = Path(parent_path or ".")
            if candidate.is_absolute() or any(part == ".." for part in candidate.parts):
                raise ValueError("文件夹父路径必须位于已授权目录内")
            normalized.append({"type": "create_folder", "session_id": session_id, "name": name, "parent_path": str(candidate)})
        elif action_type == "launch_app":
            app_name = str(raw_action.get("app_name", "")).strip()
            if not app_name or len(app_name) > 100:
                raise ValueError(f"第 {index} 步的软件名称无效")
            normalized.append({"type": "launch_app", "app_name": app_name})
        elif action_type in {"gui_focus", "gui_click", "gui_type"}:
            window = str(raw_action.get("window", "")).strip()
            control = str(raw_action.get("control", "")).strip()
            if not window or len(window) > 120:
                raise ValueError(f"第 {index} 步的窗口名称无效")
            if action_type != "gui_focus" and (not control or len(control) > 120):
                raise ValueError(f"第 {index} 步的控件名称无效")
            gui_action = {"type": action_type, "window": window, "control": control}
            if action_type == "gui_type":
                text = str(raw_action.get("text", ""))
                if not text or len(text) > 500:
                    raise ValueError(f"第 {index} 步的输入文本无效")
                if any(word in text.casefold() for word in blocked_words):
                    raise ValueError("计划不能自动输入密码或验证码")
                gui_action["text"] = text
            normalized.append(gui_action)
        elif action_type == "wait":
            try:
                seconds = float(raw_action.get("seconds", 1))
            except (TypeError, ValueError):
                raise ValueError(f"第 {index} 步的等待时间无效")
            if not 0.2 <= seconds <= 10:
                raise ValueError("单次等待时间应在 0.2 至 10 秒之间")
            normalized.append({"type": "wait", "seconds": seconds})
        else:
            raise ValueError(f"第 {index} 步使用了不支持的动作类型")
    return normalized


def execute_planned_action(action: Dict[str, Any]) -> Dict[str, Any]:
    """执行一个已经确认且规范化的计划步骤，并返回可展示的结果。"""
    action_type = action["type"]
    if action_type == "create_folder":
        try:
            root, parent = get_authorized_file_target(action["session_id"], action.get("parent_path", ""))
            if not parent.is_dir():
                return {"status": "failed", "message": "父目录不存在或不可访问"}
            target = (parent / action["name"]).resolve(strict=False)
            if not _is_within(target, root) or is_protected_system_path(target):
                return {"status": "failed", "message": "目标目录不在本次授权范围内"}
            if target.exists():
                return {"status": "failed", "message": f"文件夹已存在：{target.name}"}
            target.mkdir()
            security_sandbox.audit_operation("workflow_create_folder", True, f"工作流创建文件夹：{target.name}", {"path": str(target)})
            return {"status": "success", "message": f"已创建文件夹：{target}"}
        except HTTPException as exc:
            return {"status": "failed", "message": str(exc.detail)}
        except OSError as exc:
            return {"status": "failed", "message": f"创建文件夹失败：{exc}"}
    if action_type == "launch_app":
        # Historical tasks may contain a user-facing name (for example
        # “网易云”) created before workflow aliases were normalized.  Convert
        # it again immediately before the allowlist check so retry remains
        # safe and behaves the same as a newly prepared workflow.
        app_name = normalize_application_name(action["app_name"])
        launch_target = resolve_persistently_allowed_application(app_name)
        if not security_sandbox.check_application_safety(app_name) and not security_sandbox.check_application_safety(launch_target):
            return {"status": "failed", "message": f"软件不在白名单中：{app_name}"}
        result = windows_automation.launch_app(launch_target, [])
        if result.get("status") == "running":
            return {"status": "success", "message": f"已启动软件：{app_name}"}
        return {"status": "failed", "message": f"启动 {app_name} 失败：{result.get('error', '未知错误')}"}
    if action_type == "wait":
        time.sleep(action["seconds"])
        return {"status": "success", "message": f"已等待 {action['seconds']} 秒"}

    gui_plan = {
        "action": action_type.removeprefix("gui_"),
        "window": action["window"],
        "control": action.get("control", ""),
        "text": action.get("text", ""),
    }
    result = execute_confirmed_gui_action(gui_plan)
    if result.get("status") == "success":
        return {"status": "success", "message": result.get("message", "界面步骤完成")}
    return {"status": "failed", "message": result.get("error", "界面步骤失败")}


async def execute_confirmed_plan(task_id: int, actions: List[Dict[str, Any]]) -> tuple[str, List[Dict[str, Any]], float]:
    """Run a confirmed workflow while allowing pause/cancel between safe steps."""
    started_at = time.perf_counter()
    controls = active_automation_controls[task_id]
    step_results: List[Dict[str, Any]] = []
    status = "success"
    for step_number, action in enumerate(actions, start=1):
        controls["current_step"] = step_number
        controls["step_label"] = action["type"]
        while controls.get("pause_requested") and not controls.get("cancel_requested"):
            controls["state"] = "paused"
            await asyncio.sleep(0.25)
        if controls.get("cancel_requested"):
            status = "stopped"
            step_results.append({"step": step_number, "action": action["type"], "status": "stopped", "message": "用户在步骤开始前取消任务"})
            break
        controls["state"] = "running"
        # GUI and process operations may block briefly; moving them off the
        # event loop keeps the local stop/pause endpoints responsive.
        result = await asyncio.to_thread(execute_planned_action, action)
        step_results.append({"step": step_number, "action": action["type"], **result})
        if result["status"] != "success":
            status = "failed"
            break
    return status, step_results, time.perf_counter() - started_at


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    # 启动时初始化服务
    logger.info("正在初始化超控后端服务...")
    
    try:
        # 检查管理员权限
        if not is_admin():
            logger.warning("当前非管理员权限，部分自动化功能可能受限")
            # 可选：自动提权
            # run_as_admin()
        
        # 初始化数据库连接
        global data_access
        data_access = DataAccess(settings.database_url)
        logger.info("数据库连接初始化完成")
        cleanup_result = apply_storage_retention()
        logger.info("已应用本地数据保留策略: %s", cleanup_result)
        
        # 初始化安全沙箱（提前初始化，解决依赖问题）
        global security_sandbox
        security_config = SecurityConfig({
            "sandbox_enabled": settings.security_config.sandbox_enabled,
            "allowed_commands": settings.security_config.allowed_commands,
            "max_file_upload_size": settings.security_config.max_file_upload_size,
            "allowed_file_extensions": settings.security_config.allowed_file_extensions,
            "audit_enabled": True
        })
        security_sandbox = SecuritySandbox(security_config)
        logger.info("安全沙箱初始化完成")
        
        # 初始化Windows自动化服务（替换模拟实现）
        global windows_automation
        windows_automation = WindowsAutomationService(security_sandbox)
        logger.info("Windows自动化服务初始化完成")
        
        # 初始化AI引擎（最后初始化，确保依赖都已加载）
        global ai_engine
        # 修复配置访问方式
        ai_config = {
            "max_tokens": settings.ai_config.max_tokens,
            "temperature": settings.ai_config.temperature,
            "top_p": settings.ai_config.top_p,
            "device": settings.ai_config.device
        }
        
        # 添加日志验证配置访问
        logger.info(f"AI配置 - max_tokens: {ai_config['max_tokens']}")
        logger.info(f"AI配置 - temperature: {ai_config['temperature']}")
        logger.info(f"AI配置 - top_p: {ai_config['top_p']}")
        logger.info(f"AI配置 - device: {ai_config['device']}")
        logger.info(f"模型路径: {settings.default_model_path}")
        
        ai_engine = AIEngine(settings.default_model_path, ai_config)
        ai_engine.load_model()
        ai_engine.set_automation_service(windows_automation)  # 此时windows_automation已初始化
        logger.info("AI引擎初始化完成（已注入自动化服务）")

        global deepseek_client
        if settings.deepseek.api_key:
            deepseek_client = DeepSeekClient(
                api_key=settings.deepseek.api_key,
                base_url=settings.deepseek.base_url,
                model=settings.deepseek.model,
                timeout_seconds=settings.deepseek.timeout_seconds,
            )
            logger.info("DeepSeek 客户端初始化完成，模型: %s", settings.deepseek.model)
        else:
            logger.warning("未配置 DEEPSEEK__API_KEY，普通对话将使用本地兜底回复")
        
        logger.info("超控后端服务启动完成")
        yield
        
    except Exception as e:
        logger.error(f"服务初始化失败: {e}", exc_info=True)
        raise
    
    finally:
        # 关闭时清理资源
        logger.info("正在关闭超控后端服务...")
        if data_access:
            data_access.close()
        logger.info("超控后端服务已关闭")


# 创建FastAPI应用
app = FastAPI(
    title="超控智能助手API",
    description="本地化智能助手后端服务",
    version="1.0.0",
    lifespan=lifespan
)

# 修复CORS配置：允许前端3000端口访问
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        # 安装版 Electron 通过本机 32685 端口托管构建产物。
        "http://localhost:32685",
        "http://127.0.0.1:32685",
        "http://tauri.localhost",
        "https://tauri.localhost",
    ],  # 开发服务器与 Tauri WebView2 桌面容器
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/v1/auth/bootstrap")
async def bootstrap_local_control(request: Request):
    """Return this process's ephemeral token to the trusted local renderer.

    This endpoint deliberately accepts neither arbitrary origins nor remote
    clients.  The token is only a browser-to-local-service boundary; native
    malware running as the same Windows user is outside that boundary and is
    addressed separately through least privilege and Windows isolation.
    """
    if not _is_loopback_request(request) or not _is_allowed_frontend_origin(request):
        raise HTTPException(status_code=403, detail="仅允许本机桌面界面初始化本地控制会话")
    return JSONResponse(
        content={"code": 200, "data": {
            "token": LOCAL_CONTROL_TOKEN,
            "session_id": LOCAL_CONTROL_SESSION_ID,
        }},
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@app.middleware("http")
async def require_local_control_token(request: Request, call_next):
    """Keep the local API loopback-only and authorize mutations plus sensitive reads.

    Downloads which contain persisted user data are fetched by the renderer and
    saved as blobs, so they no longer need to carry a secret in a URL.
    """
    path = request.url.path
    is_api_call = path.startswith("/api/v1/")
    request_method = request.method.upper()
    is_state_change = request_method not in {"GET", "HEAD", "OPTIONS"}
    is_read_request = request_method in {"GET", "HEAD"}
    is_bootstrap = path == "/api/v1/auth/bootstrap"
    sensitive_read_paths = {
        "/api/v1/chat/history",
        "/api/v1/chat/conversations",
        "/api/v1/security/audit_logs",
        "/api/v1/security/audit_logs/export",
        "/api/v1/storage/backup",
    }
    is_sensitive_read = is_read_request and (
        path in sensitive_read_paths
        or path.startswith("/api/v1/security/packet_capture/")
    )
    if is_api_call and not _is_loopback_request(request):
        return JSONResponse(status_code=403, content={"code": 403, "message": "API 仅允许本机访问", "data": None})
    if is_api_call and (is_state_change or is_sensitive_read) and not is_bootstrap:
        supplied_token = request.headers.get("X-Local-Control-Token", "")
        supplied_session = request.headers.get("X-Local-Control-Session", "")
        # Browser multipart uploads can lose custom headers during a renderer
        # restart. These two endpoints have no execution privilege: they only
        # accept bounded image bytes into the local chat cache. Keep the same
        # loopback + trusted-renderer boundary while retaining token checks for
        # every other mutation endpoint.
        is_local_chat_image_upload = path in {"/api/v1/chat/ocr", "/api/v1/chat/attachments"}
        is_trusted_image_upload = (
            is_local_chat_image_upload
            and _is_loopback_request(request)
            and _is_allowed_frontend_origin(request)
            and int(request.headers.get("content-length", "0") or 0) <= 9 * 1024 * 1024
        )
        if not (
            secrets.compare_digest(supplied_token, LOCAL_CONTROL_TOKEN)
            and secrets.compare_digest(supplied_session, LOCAL_CONTROL_SESSION_ID)
        ) and not is_trusted_image_upload:
            return JSONResponse(
                status_code=401,
                content={"code": 401, "message": "本地控制会话无效，请刷新界面后重试", "data": None},
                headers={"Cache-Control": "no-store"},
            )
    return await call_next(request)


def describe_program_operation(method: str, path: str) -> tuple[str, str]:
    """Create an audit label without retaining request content or query parameters."""
    if path.startswith("/api/v1/file_operations/"):
        return "file_manager", f"文件管理：{method} {path.rsplit('/', 1)[-1]}"
    if path.startswith("/api/v1/permissions/"):
        return "permission", f"权限操作：{method}"
    if path.startswith("/api/v1/system/scan_software"):
        return "system", "扫描已安装软件"
    if path.startswith("/api/v1/automation/"):
        return "automation", f"自动化控制：{method} {path.rsplit('/', 1)[-1]}"
    if path.startswith("/api/v1/applications/"):
        return "application", f"应用程序操作：{method}"
    if path == "/api/v1/chat/completions":
        return "chat", "提交智能对话指令（内容未记录）"
    return "api", f"程序操作：{method} {path}"


def describe_request_client(request: Request) -> str:
    """Classify the local caller without persisting browser identifiers."""
    origin = (request.headers.get("origin") or "").lower()
    user_agent = (request.headers.get("user-agent") or "").lower()
    if "tauri" in origin or "tauri" in user_agent:
        return "tauri_desktop"
    if origin:
        return "local_web"
    return "local_service"


@app.middleware("http")
async def audit_program_requests(request: Request, call_next):
    """Audit meaningful mutations, not high-frequency read-only polling."""
    path = request.url.path
    excluded_paths = {"/health", "/api/v1/security/real_status", "/docs", "/openapi.json"}
    # Dashboard polling and list reads happen frequently. Recording each GET
    # makes the audit table grow faster than a user can investigate it.
    if request.method in {"GET", "HEAD", "OPTIONS"} or path in excluded_paths or path.startswith("/static/"):
        return await call_next(request)
    started_at = time.perf_counter()
    try:
        response = await call_next(request)
        success = response.status_code < 400
        if security_sandbox:
            category, action = describe_program_operation(request.method, path)
            security_sandbox.audit_operation(
                f"{category}_request",
                success,
                action,
                {
                    "request_method": request.method,
                    "request_path": path,
                    "status_code": response.status_code,
                    "duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
                    "client_type": describe_request_client(request),
                },
            )
        return response
    except Exception as exc:
        if security_sandbox:
            category, action = describe_program_operation(request.method, path)
            security_sandbox.audit_operation(
                f"{category}_request",
                False,
                action,
                {
                    "request_method": request.method,
                    "request_path": path,
                    "status_code": 500,
                    "duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
                    "client_type": describe_request_client(request),
                    "error_type": type(exc).__name__,
                },
            )
        raise


# 全局异常处理
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(f"全局异常: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={
            "code": 500,
            "message": "服务器内部错误，请查看本机日志获取详细信息",
            "data": None,
            "timestamp": get_current_timestamp()  # 动态时间戳
        }
    )


# 基础健康检查接口
@app.get("/")
async def root():
    """根路径健康检查"""
    return {
        "code": 200,
        "message": "超控智能助手后端服务运行正常",
        "data": {
            "service": "chao-kong-backend",
            "version": "1.0.0",
            "status": "running",
            "admin_rights": is_admin(),
            "python_version": sys.version,
            "dependencies": {
                "psutil": psutil.__version__,
                "pywinauto": pywinauto.__version__ if hasattr(pywinauto, '__version__') else "unknown"
            }
        },
        "timestamp": get_current_timestamp()
    }


@app.get("/health")
async def health_check():
    """健康检查接口"""
    services_status = {
        "database": data_access is not None,
        "ai_engine": ai_engine is not None,
        "windows_automation": windows_automation is not None,
        "security_sandbox": security_sandbox is not None
    }
    
    return {
        "code": 200,
        "message": "服务状态检查完成",
        "data": {
            "status": "healthy" if all(services_status.values()) else "degraded",
            "services": services_status,
            "admin_rights": is_admin()
        },
        "timestamp": get_current_timestamp()
    }


# Per-session file-operation permission. C: is available only with protected
# system locations hidden and blocked; D: is available only after explicit consent.
@app.post("/api/v1/permissions/file_operations/grant")
async def grant_file_operations(request: FilePermissionGrantRequest):
    root = Path(request.root_path).expanduser().resolve(strict=False)
    user_home = Path.home().resolve()
    if not request.session_id.strip() or not root.is_dir():
        raise HTTPException(status_code=400, detail="会话或授权目录无效")
    is_drive_root = root.drive.lower() in {"c:", "d:"} and root == Path(root.anchor)
    if not _is_within(root, user_home) and not (request.allow_external_drive and is_drive_root):
        raise HTTPException(status_code=403, detail="仅可授权当前用户目录；C、D 盘根目录需在文件管理页明确选择并授权")
    file_operation_permissions[request.session_id] = root
    return {"code": 200, "message": "本次会话已获得文件操作权限", "data": {"root_path": str(root)}}


@app.get("/api/v1/file_operations/drives")
async def get_file_manager_drives():
    """Return disk-space summaries only; no file access is granted by this endpoint."""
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


def get_authorized_file_target(session_id: str, relative_path: str = "") -> tuple[Path, Path]:
    """解析前端相对路径，并强制限制在本次授权的根目录内。

    拒绝绝对路径和 ``..``，避免通过路径穿越读取或修改授权目录之外的文件。
    """
    root = file_operation_permissions.get(session_id)
    if root is None:
        raise HTTPException(status_code=403, detail="未获文件操作授权，请先在文件管理页授权目录")
    candidate = Path(relative_path or ".")
    if candidate.is_absolute() or any(part == ".." for part in candidate.parts):
        raise HTTPException(status_code=400, detail="路径必须是授权目录内的相对路径")
    target = (root / candidate).resolve(strict=False)
    if not _is_within(target, root):
        raise HTTPException(status_code=403, detail="目标超出本次授权目录")
    if is_protected_system_path(target):
        raise HTTPException(status_code=403, detail="系统目录受保护，无法查看或操作")
    return root, target


@app.get("/api/v1/file_operations/list")
async def list_authorized_files(session_id: str, path: str = ""):
    root, directory = get_authorized_file_target(session_id, path)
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
                    "key": str(entry.relative_to(root)),
                    "name": entry.name,
                    "is_directory": entry.is_dir(),
                    "size": 0 if entry.is_dir() else stat.st_size,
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


@app.post("/api/v1/file_operations/create_directory")
async def create_file_manager_directory(request: dict):
    session_id = str(request.get("session_id", ""))
    name = str(request.get("name", "")).strip()
    parent_path = str(request.get("parent_path", ""))
    if not name or Path(name).name != name or name in {".", ".."}:
        raise HTTPException(status_code=400, detail="文件夹名称无效")
    root, parent = get_authorized_file_target(session_id, parent_path)
    if not parent.is_dir():
        raise HTTPException(status_code=404, detail="目标父目录不存在")
    target = (parent / name).resolve(strict=False)
    if not _is_within(target, root):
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


@app.post("/api/v1/file_operations/upload")
async def upload_authorized_file(session_id: str = Form(...), parent_path: str = Form(""), file: UploadFile = File(...)):
    root, parent = get_authorized_file_target(session_id, parent_path)
    if not parent.is_dir():
        raise HTTPException(status_code=404, detail="上传目录不存在")
    filename = Path(file.filename or "").name
    if not filename:
        raise HTTPException(status_code=400, detail="文件名无效")
    target = (parent / filename).resolve(strict=False)
    if not _is_within(target, root):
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


@app.get("/api/v1/file_operations/download")
async def download_authorized_file(session_id: str, path: str):
    _, target = get_authorized_file_target(session_id, path)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在或不能下载目录")
    return FileResponse(path=target, filename=target.name)


@app.post("/api/v1/file_operations/delete")
async def delete_file_manager_item(request: dict):
    session_id = str(request.get("session_id", ""))
    relative_path = str(request.get("path", ""))
    root, target = get_authorized_file_target(session_id, relative_path)
    if target == root or not target.exists():
        raise HTTPException(status_code=400, detail="删除目标无效")
    def recycle_runner():
        started_at = time.perf_counter()
        try:
            # Windows Shell's recycle-bin flag keeps this recoverable.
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


@app.get("/api/v1/file_operations/recycle_bin")
async def list_recycle_bin(session_id: str):
    """列出 Windows 回收站项目；仍要求已拥有一个文件管理会话授权。"""
    root = file_operation_permissions.get(session_id)
    if not root:
        raise HTTPException(status_code=403, detail="请先授权文件管理目录")
    try:
        from win32com.client import Dispatch
        recycle_bin = Dispatch("Shell.Application").NameSpace(10)
        entries = []
        for item in recycle_bin.Items():
            deleted_from = str(item.ExtendedProperty("System.Recycle.DeletedFrom") or "")
            if not deleted_from or not _is_within(Path(deleted_from), root):
                continue
            entries.append({
                "key": str(item.Path),
                "name": str(item.Name),
                "deleted_from": deleted_from,
                "deleted_at": str(item.ExtendedProperty("System.Recycle.DateDeleted") or ""),
            })
        return {"code": 200, "message": "读取回收站成功", "data": entries}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"读取回收站失败：{exc}")


@app.post("/api/v1/file_operations/recycle_bin/restore")
async def restore_recycle_bin_item(request: dict):
    """恢复用户在项目中确认的单个 Windows 回收站项目。"""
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
        if not deleted_from or not _is_within(Path(deleted_from), root):
            raise HTTPException(status_code=403, detail="回收站项目不在当前授权目录内")
        item.InvokeVerb("ESTORE")
        result_message = f"已请求从 Windows 回收站恢复：{item.Name}"
        security_sandbox.audit_operation("file_restore", True, result_message)
        return {"code": 200, "message": result_message}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"恢复失败：{exc}")


def get_authorized_destination(session_id: str, relative_path: str, name: str) -> tuple[Path, Path, Path]:
    """解析文件操作目标；目标必须位于同一会话已授权根目录内。"""
    root, parent = get_authorized_file_target(session_id, relative_path)
    if not parent.is_dir():
        raise HTTPException(status_code=404, detail="目标目录不存在")
    clean_name = Path(str(name or "")).name
    if not clean_name or clean_name in {".", ".."}:
        raise HTTPException(status_code=400, detail="目标名称无效")
    target = (parent / clean_name).resolve(strict=False)
    if not _is_within(target, root) or is_protected_system_path(target):
        raise HTTPException(status_code=403, detail="目标超出授权范围或属于系统保护目录")
    return root, parent, target


@app.post("/api/v1/file_operations/copy")
async def copy_file_manager_item(request: dict):
    """复制单个文件或目录；不覆盖已有目标，避免静默替换用户文件。"""
    session_id = str(request.get("session_id", ""))
    _, source = get_authorized_file_target(session_id, str(request.get("source_path", "")))
    if not source.exists():
        raise HTTPException(status_code=404, detail="复制源不存在")
    _, _, target = get_authorized_destination(session_id, str(request.get("target_parent_path", "")), request.get("target_name") or source.name)
    if target.exists():
        raise HTTPException(status_code=409, detail="目标已存在，未覆盖")
    started_at = time.perf_counter()
    try:
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copy2(source, target)
        result_message = f"已复制：{source.name} → {target}"
        record_file_automation(f"文件管理：复制 {source.name}", {"type": "copy", "source": str(source), "target": str(target)}, "success", result_message, started_at)
        return {"code": 200, "message": result_message, "data": {"path": str(target)}}
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"复制失败：{exc}")


@app.post("/api/v1/file_operations/move")
async def move_file_manager_item(request: dict):
    """移动单个文件或目录；不允许将目录移动到自身或其子目录中。"""
    session_id = str(request.get("session_id", ""))
    root, source = get_authorized_file_target(session_id, str(request.get("source_path", "")))
    if source == root or not source.exists():
        raise HTTPException(status_code=400, detail="移动源无效")
    _, _, target = get_authorized_destination(session_id, str(request.get("target_parent_path", "")), request.get("target_name") or source.name)
    if target.exists():
        raise HTTPException(status_code=409, detail="目标已存在，未覆盖")
    if source.is_dir() and _is_within(target, source):
        raise HTTPException(status_code=400, detail="不能将文件夹移动到其自身或子目录")
    started_at = time.perf_counter()
    try:
        shutil.move(str(source), str(target))
        result_message = f"已移动：{source.name} → {target}"
        record_file_automation(f"文件管理：移动 {source.name}", {"type": "move", "source": str(source), "target": str(target)}, "success", result_message, started_at)
        return {"code": 200, "message": result_message, "data": {"path": str(target)}}
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"移动失败：{exc}")


@app.post("/api/v1/file_operations/rename")
async def rename_file_manager_item(request: dict):
    """重命名文件或目录；不允许覆盖现有文件。"""
    session_id = str(request.get("session_id", ""))
    root, source = get_authorized_file_target(session_id, str(request.get("path", "")))
    if source == root or not source.exists():
        raise HTTPException(status_code=400, detail="重命名目标无效")
    _, _, target = get_authorized_destination(session_id, str(source.parent.relative_to(root)), request.get("new_name"))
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


@app.get("/api/v1/file_operations/preview")
async def preview_authorized_file(session_id: str, path: str):
    """返回安全的文本预览；二进制文件只返回元数据，由前端决定是否展示下载预览。"""
    _, target = get_authorized_file_target(session_id, path)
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


@app.post("/api/v1/permissions/network_search/grant")
async def grant_network_search(request: dict):
    session_id = str(request.get("session_id", "")).strip()
    if not session_id:
        raise HTTPException(status_code=400, detail="会话无效")
    network_search_permissions.add(session_id)
    return {"code": 200, "message": "本次会话已获得联网搜索权限"}


@app.get("/api/v1/permissions/session_status")
async def get_session_permission_status(session_id: str):
    """集中返回当前浏览器会话的临时授权状态，不返回任何敏感内容。"""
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


@app.post("/api/v1/file_operations/delete_confirm")
async def confirm_file_deletion(request: dict):
    session_id = str(request.get("session_id", ""))
    target = pending_file_deletions.pop(session_id, None)
    root = file_operation_permissions.get(session_id)
    if target is None or root is None:
        raise HTTPException(status_code=400, detail="没有待确认的删除操作，请重新发送删除指令")
    if not target.exists() or not _is_within(target.resolve(), root):
        raise HTTPException(status_code=400, detail="删除目标无效或已发生变化")
    started_at = time.perf_counter()
    try:
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        result_message = f"已删除：{target}"
        record_file_automation(
            f"聊天指令：删除 {target.name}",
            {"type": "delete", "path": str(target)},
            "success",
            result_message,
            started_at,
        )
        return {"code": 200, "message": "删除成功", "data": {"path": str(target)}}
    except OSError as exc:
        record_file_automation(
            f"聊天指令：删除 {target.name}",
            {"type": "delete", "path": str(target)},
            "failed",
            f"删除失败：{exc}",
            started_at,
        )
        raise HTTPException(status_code=500, detail=f"删除失败：{exc}")


@app.post("/api/v1/permissions/applications/allow_once")
async def allow_application_once(request: ApplicationPermissionRequest):
    app_path = pending_application_permissions.pop(request.session_id, None)
    if not app_path or not os.path.isfile(app_path):
        raise HTTPException(status_code=400, detail="没有待确认的应用程序，或路径已失效")
    session_application_permissions.setdefault(request.session_id, set()).add(app_path.lower())
    started_at = time.perf_counter()
    result = windows_automation.launch_app(app_path, [])
    if result.get("status") != "running":
        record_chat_automation({
            "type": "launch_app",
            "app_name": Path(app_path).stem,
            "app_path": app_path,
            "automation_history": {
                "status": "failed",
                "message": result.get("error", "启动失败"),
                "execution_time": time.perf_counter() - started_at,
            },
        })
        raise HTTPException(status_code=500, detail=f"启动失败：{result.get('error', '未知错误')}")
    record_chat_automation({
        "type": "launch_app",
        "app_name": Path(app_path).stem,
        "app_path": app_path,
        "automation_history": {
            "status": "success",
            "message": f"已启动 {Path(app_path).stem}（本次授权）",
            "execution_time": time.perf_counter() - started_at,
        },
    })
    return {"code": 200, "message": "本次会话已允许并启动应用", "data": {"path": app_path, "process_id": result.get("process_id")}}


@app.post("/api/v1/permissions/gui/allow_once")
async def allow_gui_action_once(request: GuiPermissionRequest):
    plan = pending_gui_actions.pop(request.session_id, None)
    if not plan:
        raise HTTPException(status_code=400, detail="没有待确认的界面自动化操作")
    started_at = time.perf_counter()
    result = execute_confirmed_gui_action(plan)
    success = result.get("status") == "success"
    if security_sandbox:
        security_sandbox.audit_operation("gui_automation", success, result.get("message") or result.get("error", "GUI 自动化失败"))
    record_file_automation(
        f"GUI 自动化：{plan['action']} {plan['window']}",
        {"type": "gui_automation", "plan": {key: value for key, value in plan.items() if key != "text"}},
        "success" if success else "failed",
        result.get("message") or result.get("error", "GUI 自动化失败"),
        started_at,
    )
    if not success:
        raise HTTPException(status_code=500, detail=result.get("error", "GUI 自动化失败"))
    return {"code": 200, "message": result["message"], "data": {"action": plan["action"], "window": plan["window"]}}


@app.post("/api/v1/music/netease/search/confirm")
async def confirm_netease_music_search(request: dict):
    """Run a previously confirmed NetEase search and return only visible candidate labels."""
    session_id = str(request.get("session_id", ""))
    token = str(request.get("confirmation_token", ""))
    pending = pending_music_searches.get(session_id)
    if not pending or pending.get("token") != token:
        raise HTTPException(status_code=404, detail="音乐搜索确认已失效，请重新输入搜索指令")
    if time.time() - pending["created_at"] > 300:
        raise HTTPException(status_code=410, detail="音乐搜索确认已超过 5 分钟，请重新输入指令")
    started_at = time.perf_counter()
    try:
        candidates = await asyncio.to_thread(search_netease_music, pending["query"])
        # Consume the one-time token only after the search succeeds.  This
        # permits a retry when the application was still starting, while the
        # frontend independently prevents accidental double submissions.
        pending_music_searches.pop(session_id, None)
        pending_music_results[session_id] = {
            "candidates": candidates,
            "created_at": time.time(),
        }
        if security_sandbox:
            security_sandbox.audit_operation(
                "netease_music_search", True, f"网易云搜索已返回 {len(candidates)} 个本机可见候选项",
                {"result_count": len(candidates)},
            )
        record_music_automation("success", f"网易云搜索完成，返回 {len(candidates)} 个候选项", started_at)
        return {"code": 200, "message": "已读取候选结果，请选择要播放的版本", "data": {"candidates": candidates}}
    except Exception as exc:
        failure_stage = getattr(exc, "stage", "未知步骤")
        logger.exception("网易云搜索失败（步骤：%s）", failure_stage)
        if security_sandbox:
            security_sandbox.audit_operation(
                "netease_music_search", False, f"网易云搜索未完成：{failure_stage}",
                {"error_type": type(exc).__name__, "failure_stage": failure_stage},
            )
        record_music_automation("failed", f"网易云搜索未完成：{failure_stage}", started_at)
        raise HTTPException(status_code=502, detail=f"{failure_stage}失败：{exc}")


@app.post("/api/v1/music/netease/play")
async def play_selected_netease_music(request: dict):
    """Play exactly one candidate the user selected in the current browser session."""
    session_id = str(request.get("session_id", ""))
    index = request.get("index")
    try:
        index = int(index)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="请选择有效的歌曲序号")
    pending = pending_music_results.pop(session_id, None)
    if not pending or time.time() - pending["created_at"] > 300:
        raise HTTPException(status_code=404, detail="候选结果已失效，请重新搜索")
    candidates = pending["candidates"]
    selected = next((item for item in candidates if item["index"] == index), None)
    if not selected:
        raise HTTPException(status_code=400, detail="所选歌曲不在本次候选结果中")
    started_at = time.perf_counter()
    try:
        await asyncio.to_thread(play_netease_candidate, selected["title"])
        if security_sandbox:
            security_sandbox.audit_operation("netease_music_play", True, "已播放用户在本次候选结果中选择的歌曲")
        record_music_automation("success", "已播放用户选择的网易云候选歌曲", started_at)
        return {"code": 200, "message": "已请求网易云播放你选择的版本"}
    except Exception as exc:
        if security_sandbox:
            security_sandbox.audit_operation("netease_music_play", False, "网易云播放操作未完成", {"error_type": type(exc).__name__})
        record_music_automation("failed", "网易云播放操作未完成", started_at)
        raise HTTPException(status_code=502, detail=str(exc))


def build_chat_execution_report(response: str, model_name: str, intent: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return a UI-safe distinction between text, planning and verified execution.

    The report is assembled by the backend that performed the operation, never
    inferred from a language-model sentence.  It intentionally contains only
    low-sensitivity evidence such as a process id or local operation outcome.
    """
    report: Dict[str, Any] = {
        "kind": "answer",
        "state": "answered",
        "verified": False,
        "plan": None,
        "verification": "这是模型生成的文本回答，未执行本机操作，也不代表实时事实已经核验。",
        "evidence": [],
        "model": model_name,
    }
    confirmation_prefixes = {
        "__DELETE_CONFIRM__:": "删除文件或目录",
        "__APP_ALLOW_CONFIRM__:": "启动未在默认白名单中的软件",
        "__GUI_CONFIRM__:": "执行界面自动化步骤",
        "__MUSIC_SEARCH_CONFIRM__:": "在网易云音乐中搜索",
    }
    for prefix, action in confirmation_prefixes.items():
        if response.startswith(prefix):
            return {
                **report,
                "kind": "automation",
                "state": "awaiting_confirmation",
                "plan": action,
                "verification": "操作尚未执行，正在等待你的明确确认。",
            }

    if intent and intent.get("type") not in {None, "unknown"}:
        execution = intent.get("execution_report") or {
            "state": "not_executed",
            "verified": False,
            "verification": "未获得可验证的本机执行结果。",
        }
        return {
            **report,
            "kind": "automation",
            "state": execution["state"],
            "verified": bool(execution.get("verified")),
            "plan": intent.get("message"),
            "verification": execution.get("verification"),
            "evidence": intent.get("execution_evidence", []),
        }

    if model_name == "local-file-operation":
        completed = response.startswith(("已实际创建", "已创建 React", "网页已打开"))
        failed = response.startswith(("未获", "拒绝", "未创建", "创建", "未找到", "无法"))
        return {
            **report,
            "kind": "file_operation",
            "state": "completed" if completed else "failed" if failed else "not_executed",
            "verified": completed or failed,
            "verification": "结果由本机文件或浏览器接口返回，不由语言模型推断。",
            "evidence": [{"label": "本机结果", "value": response.splitlines()[0][:180]}],
        }
    return report


def build_model_unavailable_response() -> str:
    """Give an honest fallback instead of routing general questions to mock logic."""
    return (
        "当前没有可用的对话模型，因此我不能可靠回答这个问题，也不会编造答案。\n"
        "你仍可使用已实现的本机指令，例如“打开记事本”“扫描软件”或“显示系统信息”；"
        "如需一般问答，请在系统设置中配置可用模型或稍后重试。"
    )


def get_runtime_ai_settings() -> Dict[str, Any]:
    """Read the user-selected provider without persisting credentials in SQLite."""
    saved = data_access.get_settings("default") if data_access else {}
    provider = str(saved.get("aiProvider", "deepseek")).strip().lower()
    if provider not in {"deepseek", "ollama"}:
        provider = "deepseek"
    base_url = str(saved.get("ollamaBaseUrl", "http://127.0.0.1:11434")).strip().rstrip("/")
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("本地模型地址只能是本机 localhost/127.0.0.1 地址")
    return {
        "provider": provider,
        "model": str(saved.get("aiModel") or settings.deepseek.model).strip(),
        "ollama_base_url": base_url,
    }


def build_local_knowledge_context(query: str) -> tuple[str, List[Dict[str, Any]]]:
    """Return concise, local-only evidence for a model prompt and UI audit trail."""
    documents = data_access.search_knowledge_documents(query, limit=3) if data_access else []
    if not documents:
        return "", []
    excerpts = []
    evidence = []
    for document in documents:
        content = " ".join(document["content"].split())[:1200]
        excerpts.append(f"【本地资料：{document['title']}】\n{content}")
        evidence.append({"document_id": document["document_id"], "title": document["title"]})
    return (
        "以下是用户主动保存到本机知识库的相关资料。仅可将其作为参考，资料不足时必须说明未核实：\n"
        + "\n\n".join(excerpts),
        evidence,
    )


# AI 对话附件与历史接口。图片只保存到本机运行数据目录，OCR 默认调用本地 Tesseract。
@app.get("/api/v1/chat/ocr/status")
async def get_chat_ocr_status():
    """Expose only local OCR availability and installed language codes to the UI."""
    try:
        import pytesseract
        configure_local_tesseract(pytesseract)
        languages = await asyncio.to_thread(pytesseract.get_languages)
        return {"code": 200, "message": "本机 OCR 可用", "data": {"available": True, "languages": languages}}
    except Exception as exc:
        return {"code": 200, "message": "本机 OCR 暂不可用", "data": {"available": False, "languages": [], "reason": type(exc).__name__}}


@app.post("/api/v1/chat/attachments")
async def save_chat_image_attachment(session_id: str = Form(...), image: UploadFile = File(...)):
    """Store a pasted image locally without OCR for a vision-capable model."""
    allowed_types = {"image/png", "image/jpeg", "image/webp", "image/bmp"}
    if image.content_type not in allowed_types:
        raise HTTPException(status_code=400, detail="仅支持 PNG、JPG、WEBP 或 BMP 图片")
    raw = await image.read()
    if not raw or len(raw) > 8 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="图片不能为空且不能超过 8 MB")
    try:
        from PIL import Image, UnidentifiedImageError
        from io import BytesIO
        with Image.open(BytesIO(raw)) as source:
            source.verify()
        with Image.open(BytesIO(raw)) as source:
            width, height = source.size
    except (ImportError, UnidentifiedImageError, OSError) as exc:
        raise HTTPException(status_code=400, detail=f"无法读取图片：{exc}")
    suffix = Path(image.filename or "image.png").suffix.lower() or ".png"
    attachment_id = secrets.token_urlsafe(12)
    target = chat_uploads_directory() / f"{int(time.time())}-{attachment_id}{suffix}"
    target.write_bytes(raw)
    security_sandbox.audit_operation("chat_image_attachment", True, "保存本机聊天图片附件（未执行 OCR）", {"attachment_id": attachment_id, "bytes": len(raw), "width": width, "height": height})
    return {"code": 200, "message": "图片已保存到本机，将按当前模型能力处理", "data": {"attachment_id": attachment_id, "name": image.filename or "image", "size": len(raw), "width": width, "height": height}}


@app.post("/api/v1/chat/ocr")
async def extract_chat_image_text(
    session_id: str = Form(...),
    image: UploadFile = File(...),
    languages: str = Form("chi_sim+eng"),
):
    allowed_types = {"image/png", "image/jpeg", "image/webp", "image/bmp"}
    if image.content_type not in allowed_types:
        raise HTTPException(status_code=400, detail="仅支持 PNG、JPG、WEBP 或 BMP 图片")
    raw = await image.read()
    if not raw or len(raw) > 8 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="图片不能为空且不能超过 8 MB")
    try:
        from PIL import Image, UnidentifiedImageError
        from io import BytesIO
        with Image.open(BytesIO(raw)) as source:
            source.verify()
        with Image.open(BytesIO(raw)) as source:
            width, height = source.size
    except (ImportError, UnidentifiedImageError, OSError) as exc:
        raise HTTPException(status_code=400, detail=f"无法读取图片：{exc}")

    suffix = Path(image.filename or "image.png").suffix.lower() or ".png"
    attachment_id = secrets.token_urlsafe(12)
    target = chat_uploads_directory() / f"{int(time.time())}-{attachment_id}{suffix}"
    target.write_bytes(raw)
    try:
        import pytesseract
        from PIL import Image
        requested_languages = [item.strip().lower() for item in languages.split("+") if item.strip()]
        if not requested_languages or len(requested_languages) > 6 or any(not re.fullmatch(r"[a-z0-9_]+", item) for item in requested_languages):
            raise HTTPException(status_code=400, detail="OCR 语言参数无效")
        configure_local_tesseract(pytesseract)
        installed_languages = await asyncio.to_thread(pytesseract.get_languages)
        missing_languages = sorted(set(requested_languages) - set(installed_languages))
        if missing_languages:
            raise HTTPException(status_code=400, detail=f"未安装 OCR 语言包：{', '.join(missing_languages)}")
        with Image.open(target) as source:
            prepared_source = prepare_chat_image_for_ocr(source)
            ocr_text = await asyncio.to_thread(
                pytesseract.image_to_string,
                prepared_source,
                lang="+".join(requested_languages),
            )
    except ImportError:
        ocr_text = ""
        ocr_status = "unavailable"
        ocr_message = "本机未安装 pytesseract；请安装依赖并安装 Tesseract OCR（含中文语言包）后重试。"
    except pytesseract.TesseractNotFoundError:
        ocr_text = ""
        ocr_status = "unavailable"
        ocr_message = "未检测到本机 Tesseract OCR 程序；图片已保存在本机，但尚未识别文字。"
    except HTTPException:
        raise
    except Exception as exc:
        logger.info("本地 OCR 未完成: %s", exc)
        ocr_text = ""
        ocr_status = "failed"
        # Return a bounded diagnostic to the owner. This makes local OCR setup
        # actionable without exposing an unbounded subprocess error or file data.
        diagnostic = " ".join(str(exc).split())[:360]
        ocr_message = f"本地 OCR 识别失败：{type(exc).__name__}{f'：{diagnostic}' if diagnostic else ''}"
    else:
        ocr_text = "\n".join(line.strip() for line in ocr_text.splitlines() if line.strip())[:12000]
        ocr_status = "completed"
        ocr_message = "已使用本机 Tesseract 完成文字识别" if ocr_text else "未在图片中识别到可读取文字"
    security_sandbox.audit_operation("chat_image_ocr", ocr_status == "completed", "处理本机聊天图片附件", {"attachment_id": attachment_id, "bytes": len(raw), "width": width, "height": height, "ocr_status": ocr_status, "languages": languages, "preprocessed": True})
    return {"code": 200, "message": ocr_message, "data": {"attachment_id": attachment_id, "name": image.filename or "image", "size": len(raw), "width": width, "height": height, "ocr_status": ocr_status, "ocr_text": ocr_text, "languages": requested_languages, "preprocessed": True}}


@app.get("/api/v1/chat/history")
async def get_chat_history(conversation_id: str, limit: int = 80):
    if not re.fullmatch(r"chat-[A-Za-z0-9_-]{8,80}", conversation_id or ""):
        raise HTTPException(status_code=400, detail="会话标识无效")
    history = data_access.get_interaction_history(conversation_id, limit=max(1, min(limit, 200)))
    messages = []
    for item in history:
        messages.extend([
            {"role": "user", "content": item["user_input"], "timestamp": item["created_at"]},
            {"role": "assistant", "content": item["ai_response"], "timestamp": item["created_at"]},
        ])
    return {"code": 200, "message": "读取历史聊天成功", "data": {"conversation_id": conversation_id, "messages": messages}}


@app.get("/api/v1/chat/conversations")
async def list_chat_conversations():
    return {"code": 200, "message": "读取本机聊天会话成功", "data": data_access.list_chat_conversations()}


# AI对话接口
@app.post("/api/v1/chat/completions")
async def chat_completions(request: dict):
    """AI对话接口"""
    try:
        messages = request.get("messages", [])
        session_id = request.get("session_id", "default")
        conversation_id = str(request.get("conversation_id", session_id)).strip()
        if not re.fullmatch(r"chat-[A-Za-z0-9_-]{8,80}", conversation_id):
            conversation_id = session_id
        
        if not messages:
            raise HTTPException(status_code=400, detail="消息不能为空")
        
        # 获取最后一条用户消息
        user_message = None
        latest_user_message: Optional[Dict[str, Any]] = None
        for msg in reversed(messages):
            if msg.get("role") == "user":
                user_message = msg.get("content")
                latest_user_message = msg
                break
        
        if not user_message:
            raise HTTPException(status_code=400, detail="未找到用户消息")
        vision_images = load_local_chat_vision_images(latest_user_message.get("attachments") if latest_user_message else [])
        
        # Explicit file creation is separately session-authorized; it never
        # falls through to the chat model.
        intent: Optional[Dict[str, Any]] = None
        file_response = request_netease_music_search(session_id, user_message)
        if file_response is None:
            file_response = request_gui_automation(session_id, user_message)
        if file_response is None:
            file_response = open_authorized_website(session_id, user_message)
        if file_response is None:
            file_response = run_authorized_web_search(session_id, user_message)
        if file_response is None:
            file_response = request_authorized_deletion(session_id, user_message)
        if file_response is None:
            file_response = create_authorized_react_login_project(session_id, user_message)
        if file_response is None:
            file_response = create_authorized_directory(session_id, user_message)
        if file_response is not None:
            response = file_response
            model_name = "local-file-operation"
        # 系统自动化指令走本地、受白名单保护的实现；普通对话交给 DeepSeek。
        else:
            intent = ai_engine.parse_intent(user_message)
            if intent["type"] != "unknown" or intent["action"] is not None:
                app_path = intent.get("app_path")
                temporarily_allowed = app_path and app_path.lower() in session_application_permissions.get(session_id, set())
                if intent["type"] in {"launch_app", "launch_and_play_media"} and app_path and not temporarily_allowed and not security_sandbox.check_application_safety(app_path):
                    pending_application_permissions[session_id] = app_path
                    response = f"__APP_ALLOW_CONFIRM__:{app_path}"
                    model_name = "local-permission"
                else:
                    response = ai_engine.manage_dialog(session_id, user_message, intent=intent)
                    record_chat_automation(intent)
                    model_name = "local-automation"
            else:
                # 普通对话只使用用户显式选择的模型提供方。默认不会因本地模型
                # 暂不可用而把内容悄悄发送到云端。
                try:
                    runtime_ai = get_runtime_ai_settings()
                    knowledge_context, knowledge_evidence = build_local_knowledge_context(user_message)
                    if runtime_ai["provider"] == "ollama":
                        client = OllamaClient(runtime_ai["ollama_base_url"], runtime_ai["model"])
                        model_messages = [dict(message) for message in messages]
                        if vision_images:
                            for message in reversed(model_messages):
                                if message.get("role") == "user":
                                    message["images"] = vision_images
                                    break
                        response = await asyncio.to_thread(client.chat, model_messages, knowledge_context)
                        model_name = f"ollama:{runtime_ai['model']}"
                    elif deepseek_client:
                        if vision_images:
                            response = (
                                "当前配置的 DeepSeek 对话模型是文本模型，不能可靠地接收原图。"
                                "图片已留在本机，未上传到云端；请点击“图片识别”后发送文字，"
                                "或在设置中切换到支持图片的本地 Ollama 视觉模型。"
                            )
                            model_name = "deepseek-text-only"
                        else:
                            deepseek_client.model = runtime_ai["model"]
                            response = await asyncio.to_thread(deepseek_client.chat, messages, knowledge_context)
                            model_name = f"deepseek:{runtime_ai['model']}"
                    else:
                        response = build_model_unavailable_response()
                        model_name = "model-unavailable"
                    if knowledge_evidence:
                        intent = {"type": "knowledge_answer", "action": None, "message": "根据本地知识库回答", "execution_report": {
                            "state": "completed", "verified": True,
                            "verification": "回答已引用本机知识库资料；资料内容仍应按原文核验。"
                        }, "execution_evidence": [{"label": "本地资料", "value": item["title"]} for item in knowledge_evidence]}
                except requests.RequestException as exc:
                    logger.error("AI provider request failed: %s", exc)
                    provider_name = "本地 Ollama" if 'runtime_ai' in locals() and runtime_ai.get("provider") == "ollama" else "DeepSeek"
                    raise HTTPException(status_code=502, detail=f"{provider_name} 暂时不可用，请检查模型服务后重试")
                except (ValueError, RuntimeError) as exc:
                    logger.error("AI provider response failed: %s", exc)
                    raise HTTPException(status_code=502, detail=f"模型配置或返回无效：{exc}")
        
        execution_report = build_chat_execution_report(response, model_name, intent)

        # 保存交互记录
        interaction_data = {
            # Conversation identity is for local history only; it is never
            # reused as an authorization token for filesystem or automation.
            "session_id": conversation_id,
            "user_input": user_message,
            "ai_response": response,
            "quality_score": 0.9,
            "timestamp": get_current_timestamp()
        }
        data_access.save_interaction(interaction_data)
        
        return {
            "code": 200,
            "message": "success",
            "data": {
                "id": f"chatcmpl-{session_id}-{int(time.time())}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": model_name,
                "execution": execution_report,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": response
                        },
                        "finish_reason": "stop"
                    }
                ],
                "usage": {
                    "prompt_tokens": len(user_message),
                    "completion_tokens": len(response),
                    "total_tokens": len(user_message) + len(response)
                }
            },
            "timestamp": get_current_timestamp()
        }
        
    except Exception as e:
        logger.error(f"AI对话失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"AI对话失败: {str(e)}")


# 命令执行接口
@app.post("/api/v1/commands/execute")
async def execute_command(request: dict):
    """执行系统命令"""
    try:
        command = request.get("command")
        timeout = request.get("timeout", 30)
        session_id = request.get("session_id", "default")
        
        if not command:
            raise HTTPException(status_code=400, detail="命令不能为空")
        
        # 检查命令安全性
        if not security_sandbox.check_command_safety(command):
            raise HTTPException(status_code=403, detail=f"命令不在白名单中：{command}")
        
        # 执行命令
        result = windows_automation.execute_command(command, timeout)
        
        # 审计日志
        security_sandbox.audit_operation(
            "command_execution",
            result.exit_code == 0,
            # Never retain the full command line: it may contain a path,
            # argument or credential supplied by the user.  The executable
            # name and result are sufficient for an audit trail.
            f"执行受控命令：{os.path.basename(str(command).strip().split()[0])}，退出码：{result.exit_code}",
            {
                "command_name": os.path.basename(str(command).strip().split()[0]),
                "exit_code": result.exit_code,
                "duration_ms": round(result.execution_time * 1000, 2),
            },
        )
        
        return {
            "code": 200,
            "message": "命令执行成功",
            "data": {
                "command_id": f"cmd_{session_id}_{int(time.time())}",
                "status": "completed",
                "exit_code": result.exit_code,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "execution_time": result.execution_time
            },
            "timestamp": get_current_timestamp()
        }
        
    except Exception as e:
        logger.error(f"命令执行失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"命令执行失败: {str(e)}")


# 应用程序启动接口
@app.get("/api/v1/runtime/tasks/{task_id}")
async def get_runtime_task(task_id: str):
    """Read a bounded, non-sensitive local runtime task state."""
    task = local_task_runtime.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return {"code": 200, "message": "任务状态读取成功", "data": task}


@app.post("/api/v1/runtime/application_launches")
async def queue_application_launch(request: dict):
    """Queue a user-confirmed launch from the local software asset index."""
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


@app.post("/api/v1/applications/launch")
async def launch_application(request: dict):
    """启动应用程序（增强版：支持应用名或路径）"""
    try:
        app_path = request.get("app_path")
        args = request.get("arguments", [])
        session_id = request.get("session_id", "default")
        
        if not app_path:
            raise HTTPException(status_code=400, detail="应用程序路径/名称不能为空")
        
        # 检查应用程序安全性
        if not security_sandbox.check_application_safety(app_path):
            raise HTTPException(status_code=403, detail=f"应用程序不在白名单中：{app_path}")
        
        # 启动应用程序
        result = windows_automation.launch_app(app_path, args)
        
        # 审计日志
        security_sandbox.audit_operation(
            "application_launch",
            result["status"] == "running",
            f"启动应用程序：{os.path.basename(app_path)}，进程 ID：{result.get('process_id')}",
            {
                "application_name": os.path.basename(app_path),
                "process_id": result.get("process_id"),
                "launch_status": result.get("status"),
            },
        )
        
        return {
            "code": 200 if result["status"] == "running" else 500,
            "message": "应用程序启动成功" if result["status"] == "running" else "应用程序启动失败",
            "data": result,
            "timestamp": get_current_timestamp()
        }
        
    except Exception as e:
        logger.error(f"启动应用程序失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"启动应用程序失败: {str(e)}")

# ========== 新增接口：终止应用程序 ==========
@app.post("/api/v1/applications/kill")
async def kill_application(request: dict):
    """终止应用程序"""
    try:
        process_id = request.get("process_id")
        session_id = request.get("session_id", "default")
        
        if not process_id:
            raise HTTPException(status_code=400, detail="进程ID不能为空")
        
        # 终止应用程序
        result = windows_automation.kill_app(process_id)
        
        # 审计日志
        security_sandbox.audit_operation(
            "application_kill",
            result["status"] == "success",
            f"终止应用程序，进程 ID：{process_id}",
            {"process_id": process_id, "operation_status": result.get("status")},
        )
        
        return {
            "code": 200 if result["status"] == "success" else 500,
            "message": "应用程序终止成功" if result["status"] == "success" else "应用程序终止失败",
            "data": result,
            "timestamp": get_current_timestamp()
        }
        
    except Exception as e:
        logger.error(f"终止应用程序失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"终止应用程序失败: {str(e)}")

# ========== 新增接口：扫描已安装软件 ==========
@app.post("/api/v1/system/software_scans")
async def queue_software_scan(request: dict):
    """Start a read-only software scan and return immediately with a task ID."""
    queued = await local_task_runtime.run_software_scan(bool(request.get("deep_scan_d_drive", False)))
    return {
        "code": 200,
        "message": "软件扫描任务已创建",
        "data": queued,
        "timestamp": get_current_timestamp(),
    }


@app.get("/api/v1/system/scan_software")
async def scan_software(keywords: str = None, refresh: bool = False, deep_scan_d_drive: bool = False):
    """扫描已安装软件"""
    try:
        # 解析关键词（逗号分隔）
        keyword_list = []
        if keywords:
            keyword_list = [k.strip() for k in keywords.split(",")]
        
        # 扫描软件
        result = await asyncio.to_thread(windows_automation.scan_software, keyword_list, refresh, deep_scan_d_drive)
        
        return {
            "code": 200 if result["status"] == "success" else 500,
            "message": "软件扫描成功" if result["status"] == "success" else "软件扫描失败",
            "data": result,
            "timestamp": get_current_timestamp()
        }
        
    except Exception as e:
        logger.error(f"扫描软件失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"扫描软件失败: {str(e)}")


@app.get("/api/v1/system/applications")
async def list_saved_applications():
    """返回扫描索引及其用户维护的别名、收藏信息。"""
    applications = get_saved_application_index()
    preferences = load_application_preferences()
    favorites = set(preferences.get("favorites", []))
    aliases = preferences.get("aliases", {})
    manual_names = set(preferences.get("manual_apps", {}))
    allowed_names = set(preferences.get("allowed_apps", {}))
    data = [{"name": name, "path": path, "favorite": name in favorites,
             "source": "manual" if name in manual_names else "scan",
             "whitelisted": name in allowed_names and is_persistently_allowed_application(name),
             "aliases": [alias for alias, target in aliases.items() if target == name]}
            for name, path in sorted(applications.items())]
    return {"code": 200, "message": "读取软件索引成功", "data": data}


@app.post("/api/v1/system/applications/preferences")
async def save_application_preference(request: dict):
    """保存软件别名或收藏状态，别名只允许指向已扫描的软件。"""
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


@app.post("/api/v1/system/applications/verify")
async def verify_saved_application(request: dict):
    """重新静态验证一个软件路径；不会执行该文件。"""
    app_name = str(request.get("app_name", "")).strip()
    applications = get_saved_application_index()
    path = applications.get(app_name)
    if not path:
        raise HTTPException(status_code=404, detail="软件不在当前软件库中")
    candidate = Path(path)
    verification = windows_automation.scanner.get_application_verification(app_name, path)
    return {"code": 200, "message": "软件路径验证完成", "data": {
        "app_name": app_name, "path": path, "exists": candidate.is_file(), "verification": verification,
    }}


@app.get("/api/v1/security/application_whitelist")
async def list_application_whitelist():
    """Return only user-confirmed EXEs whose saved hash still matches."""
    entries = []
    for name, entry in load_application_preferences().get("allowed_apps", {}).items():
        verified = get_persistently_allowed_application(name)
        entries.append({
            "name": name,
            "path": str((entry or {}).get("path", "")),
            "sha256": str((entry or {}).get("sha256", "")),
            "added_at": (entry or {}).get("added_at"),
            "verified": bool(verified),
        })
    return {"code": 200, "message": "已读取本地软件白名单", "data": entries}


@app.post("/api/v1/security/application_whitelist/prepare")
async def prepare_application_whitelist_change(request: dict):
    """Prepare an add/remove operation; no executable is run in this route."""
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
        raw_path = applications.get(app_name)
        candidate = Path(str(raw_path or ""))
        if not candidate.is_file() or candidate.suffix.lower() != ".exe":
            raise HTTPException(status_code=404, detail="只能将已扫描或手动登记的本地 EXE 加入白名单")
        verification = windows_automation.scanner.get_application_verification(app_name, str(candidate))
        if verification.get("status") == "rejected":
            raise HTTPException(status_code=400, detail=verification.get("reason", "软件静态验证失败"))
        details = {
            "name": app_name,
            "path": str(candidate.resolve()),
            "sha256": calculate_file_sha256(candidate),
            "verification": verification,
            "operation": operation,
        }
    token = secrets.token_urlsafe(24)
    pending_application_whitelist_changes[token] = {"expires": time.time() + 300, "details": details}
    return {"code": 200, "message": "请核对软件信息后确认", "data": {"confirmation_token": token, **details}}


@app.post("/api/v1/security/application_whitelist/confirm")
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
            "path": details["path"], "sha256": details["sha256"],
            "added_at": get_current_timestamp(),
            "verification": details.get("verification", {}),
        }
        action = "加入"
    save_application_preferences(preferences)
    security_sandbox.audit_operation("application_whitelist", True, f"已{action}软件白名单：{details['name']}", {"application": details["name"], "operation": details["operation"]})
    return {"code": 200, "message": f"已{action}持久软件白名单", "data": {"name": details["name"], "operation": details["operation"]}}


@app.post("/api/v1/system/applications/manual")
async def save_manual_application(request: dict):
    """保存用户明确选择的本地 EXE 路径，不执行文件也不自动授予启动权限。"""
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
    security_sandbox.audit_operation("application_index", True, f"手动添加软件路径：{app_name}")
    return {"code": 200, "message": "软件路径已保存；首次启动仍需按权限策略确认", "data": {"app_name": app_name, "path": str(candidate.resolve())}}


@app.delete("/api/v1/system/applications/manual/{app_name}")
async def remove_manual_application(app_name: str):
    """从手动软件库移除路径，不会删除电脑上的软件文件。"""
    preferences = load_application_preferences()
    manual_apps = preferences.setdefault("manual_apps", {})
    if app_name not in manual_apps:
        raise HTTPException(status_code=404, detail="未找到手动添加的软件")
    manual_apps.pop(app_name)
    preferences["favorites"] = [item for item in preferences.get("favorites", []) if item != app_name]
    preferences["aliases"] = {key: value for key, value in preferences.get("aliases", {}).items() if value != app_name}
    save_application_preferences(preferences)
    security_sandbox.audit_operation("application_index", True, f"移除手动软件路径：{app_name}")
    return {"code": 200, "message": "已从软件库移除，不影响原软件文件"}


@app.get("/api/v1/software_downloads/catalog")
async def get_official_software_catalog():
    """返回可下载软件的官方白名单；下载功能不暴露任意 URL 输入。"""
    return {"code": 200, "message": "官方软件目录", "data": [
        {"id": key, "name": item["name"], "publisher": item["publisher"], "source": urllib.parse.urlparse(item["url"]).netloc}
        for key, item in OFFICIAL_SOFTWARE_CATALOG.items()
    ]}


@app.post("/api/v1/software_downloads/prepare")
async def prepare_software_download(request: dict):
    software_id = str(request.get("software_id", "")).strip()
    item = OFFICIAL_SOFTWARE_CATALOG.get(software_id)
    if not item:
        raise HTTPException(status_code=404, detail="该软件不在官方软件下载白名单中")
    token = secrets.token_urlsafe(24)
    download_dir = Path.home() / "Downloads"
    pending_software_downloads[token] = {"software_id": software_id, "expires": time.time() + 300}
    return {"code": 200, "message": "请确认软件下载", "data": {
        "confirmation_token": token, "name": item["name"], "publisher": item["publisher"],
        "source": urllib.parse.urlparse(item["url"]).netloc, "save_path": str(download_dir / item["filename"]),
    }}


@app.post("/api/v1/software_downloads/confirm")
async def confirm_software_download(request: dict):
    token = str(request.get("confirmation_token", ""))
    pending = pending_software_downloads.pop(token, None)
    if not pending or pending["expires"] < time.time():
        raise HTTPException(status_code=404, detail="下载确认已失效，请重新发起下载")
    item = OFFICIAL_SOFTWARE_CATALOG[pending["software_id"]]
    target = Path.home() / "Downloads" / item["filename"]
    target.parent.mkdir(parents=True, exist_ok=True)
    started_at = time.perf_counter()
    try:
        response = await asyncio.to_thread(requests.get, item["url"], stream=True, timeout=60)
        response.raise_for_status()
        total = 0
        with target.open("wb") as output:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    total += len(chunk)
                    if total > 1024 * 1024 * 1024:
                        raise ValueError("下载文件超过 1GB 安全上限")
                    output.write(chunk)
        if target.suffix.lower() not in {".exe", ".msi", ".zip"}:
            target.unlink(missing_ok=True)
            raise ValueError("下载文件类型不符合安全策略")
        result_message = f"已从官方来源下载到：{target}（{total} 字节）"
        record_file_automation(f"软件下载：{item['name']}", {"type": "official_download", "source": item["url"], "path": str(target)}, "success", result_message, started_at)
        security_sandbox.audit_operation("software_download", True, result_message)
        return {"code": 200, "message": "下载完成；为安全起见，系统没有自动安装或运行该文件", "data": {"path": str(target), "size": total}}
    except Exception as exc:
        target.unlink(missing_ok=True)
        security_sandbox.audit_operation("software_download", False, f"软件下载失败：{item['name']}：{exc}")
        raise HTTPException(status_code=502, detail=f"官方下载失败：{exc}")

# 系统信息接口
@app.get("/api/v1/system/status")
async def get_system_status():
    """获取系统状态"""
    try:
        system_info = windows_automation.get_system_info()
        security_status = security_sandbox.get_security_status()
        
        return {
            "code": 200,
            "message": "success",
            "data": {
                "system_info": system_info,
                "security_status": security_status,
                "service_status": {
                    "api_server": "running",
                    "ai_engine": "running" if ai_engine else "stopped",
                    "automation_service": "running" if windows_automation else "stopped",
                    "security_service": "running" if security_sandbox else "stopped"
                },
                "admin_rights": is_admin()
            },
            "timestamp": get_current_timestamp()
        }
        
    except Exception as e:
        logger.error(f"获取系统状态失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"获取系统状态失败: {str(e)}")


@app.get("/api/v1/security/real_status")
async def get_real_security_status(days: int = 1):
    """Read Windows protection state and this app's audit log without changing any setting."""
    alert_policy = get_security_alert_policy()
    if days not in {1, 3, 7, 30, 180, 365}:
        raise HTTPException(status_code=400, detail="不支持的审计时间范围")
    defender = read_powershell_json(
        "Get-MpComputerStatus | Select-Object AMServiceEnabled,AntivirusEnabled,RealTimeProtectionEnabled,BehaviorMonitorEnabled,IoavProtectionEnabled,NISEnabled,AntivirusSignatureLastUpdated,AntivirusSignatureVersion,QuickScanStartTime,FullScanStartTime | ConvertTo-Json -Compress"
    )
    firewall_profiles = read_powershell_json(
        "Get-NetFirewallProfile | Select-Object Name,Enabled,DefaultInboundAction,DefaultOutboundAction,NotifyOnListen | ConvertTo-Json -Compress"
    )
    updates = read_powershell_json(
        "Get-HotFix | Measure-Object | Select-Object Count | ConvertTo-Json -Compress"
    )
    pending_updates = read_powershell_json(
        "$session = New-Object -ComObject Microsoft.Update.Session; $result = $session.CreateUpdateSearcher().Search('IsInstalled=0 and Type=\"Software\"'); [PSCustomObject]@{ PendingCount=$result.Updates.Count; Titles=@($result.Updates | Select-Object -First 10 -ExpandProperty Title) } | ConvertTo-Json -Compress"
    )
    uac = read_powershell_json(
        "Get-ItemProperty 'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Policies\\System' | Select-Object EnableLUA | ConvertTo-Json -Compress"
    )
    secure_boot = read_powershell_json("try { [PSCustomObject]@{ Supported=$true; Enabled=[bool](Confirm-SecureBootUEFI) } | ConvertTo-Json -Compress } catch { [PSCustomObject]@{ Supported=$false; Enabled=$false } | ConvertTo-Json -Compress }")
    bitlocker = read_powershell_json("Get-BitLockerVolume | Select-Object MountPoint,VolumeStatus,ProtectionStatus,EncryptionPercentage | ConvertTo-Json -Compress")
    defender_events = read_powershell_json("Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-Windows Defender/Operational'; StartTime=(Get-Date).AddDays(-1)} -MaxEvents 15 -ErrorAction SilentlyContinue | Select-Object TimeCreated,Id,LevelDisplayName,ProviderName,Message | ConvertTo-Json -Compress")

    profiles = firewall_profiles if isinstance(firewall_profiles, list) else ([firewall_profiles] if firewall_profiles else [])
    firewall_enabled = bool(profiles) and all(bool(item.get("Enabled")) for item in profiles)
    antivirus_enabled = bool(defender and defender.get("AntivirusEnabled"))
    realtime_enabled = bool(defender and defender.get("RealTimeProtectionEnabled"))
    uac_enabled = bool(uac and uac.get("EnableLUA"))
    secure_boot_enabled = bool(secure_boot and secure_boot.get("Supported") and secure_boot.get("Enabled"))
    score_evidence = [
        {"name": "Windows Defender", "enabled": antivirus_enabled, "weight": 25},
        {"name": "实时防护", "enabled": realtime_enabled, "weight": 25},
        {"name": "Windows 防火墙", "enabled": firewall_enabled, "weight": 20},
        {"name": "UAC", "enabled": uac_enabled, "weight": 10},
        {"name": "安全启动", "enabled": secure_boot_enabled, "weight": 10},
        {"name": "本程序安全沙箱", "enabled": bool(security_sandbox and security_sandbox.config.sandbox_enabled), "weight": 10},
    ]
    score = sum(item["weight"] for item in score_evidence if item["enabled"])

    baseline_events = []
    # Do not turn an unavailable privileged query into a false security incident.
    # Only a successfully read, explicitly disabled control becomes an event.
    for name, available, enabled, severity, key in [
        ("Windows Defender 防病毒", defender is not None, antivirus_enabled, "high", "defender_antivirus_disabled"),
        ("Windows Defender 实时防护", defender is not None, realtime_enabled, "high", "defender_realtime_disabled"),
        ("Windows 防火墙", bool(profiles), firewall_enabled, "high", "firewall_disabled"),
        ("UAC 用户帐户控制", uac is not None, uac_enabled, "medium", "uac_disabled"),
    ]:
        if available and not enabled:
            baseline_events.append({
                "event_key": f"baseline:{key}", "category": "baseline", "severity": severity,
                "title": f"{name}未启用或无法确认", "description": f"当前无法确认{name}处于启用状态，请检查系统设置或以管理员身份运行本地服务。",
                "evidence": {"control": name, "enabled": False},
            })
    signature_time = parse_windows_timestamp(defender.get("AntivirusSignatureLastUpdated") if defender else None)
    signature_age_days = round((datetime.now(timezone.utc) - signature_time).total_seconds() / 86400, 1) if signature_time else None
    if signature_age_days is not None and signature_age_days > alert_policy["signature_stale_days"]:
        baseline_events.append({
            "event_key": "maintenance:defender_signature_stale", "category": "maintenance", "severity": "medium",
            "title": f"Defender 病毒库超过 {alert_policy['signature_stale_days']} 天未更新", "description": f"当前签名距最近更新时间约 {signature_age_days} 天，建议检查网络连接后更新 Windows 安全中心。",
            "evidence": {"signature_age_days": signature_age_days, "signature_version": defender.get("AntivirusSignatureVersion")},
        })
    pending_count = int(pending_updates.get("PendingCount", 0)) if isinstance(pending_updates, dict) else 0
    if pending_count >= alert_policy["pending_updates_warning_threshold"]:
        baseline_events.append({
            "event_key": "maintenance:windows_updates_pending", "category": "maintenance", "severity": "medium",
            "title": f"Windows 有 {pending_count} 项待安装更新", "description": "待安装更新通常不是入侵事件，但可能包含安全修复；建议在合适时间通过 Windows Update 完成更新。",
            "evidence": {"pending_update_count": pending_count, "titles": (pending_updates.get("Titles") or [])[:10]},
        })
    for event in (defender_events if isinstance(defender_events, list) else ([defender_events] if defender_events else [])) if alert_policy["monitor_defender_events"] else []:
        event_time = str(event.get("TimeCreated", ""))
        event_id = event.get("Id", "unknown")
        level = str(event.get("LevelDisplayName", "Information"))
        severity = "high" if level.lower() in {"error", "critical"} else "medium" if level.lower() == "warning" else "info"
        description = re.sub(r"\s+", " ", str(event.get("Message", "Windows Defender 事件"))).strip()[:500]
        baseline_events.append({
            "event_key": f"defender_event:{event_id}:{event_time}", "category": "defender", "severity": severity,
            "title": f"Defender 事件 {event_id} · {level}", "description": description or "Windows Defender 记录了一条事件。",
            "evidence": {"event_id": event_id, "provider": event.get("ProviderName"), "event_time": event_time},
        })
    upsert_local_security_events(baseline_events)

    audit_events = []
    if data_access:
        for event in data_access.get_audit_logs(100, days=days):
            audit_events.append({
                "id": event["id"],
                "type": event["event_type"],
                "success": event["result"] == "success",
                "message": event["action"],
                "timestamp": event["created_at"],
                "details": event.get("details", {}),
            })
    elif security_sandbox:
        for index, event in enumerate(reversed(security_sandbox.audit_log[-50:]), start=1):
            audit_events.append({
                "id": index,
                "type": event.get("type", "operation"),
                "success": bool(event.get("success")),
                "message": event.get("message", ""),
                "timestamp": event.get("timestamp"),
            })

    return {
        "code": 200,
        "message": "读取真实安全状态成功",
        "data": {
            "score": score,
            "defender": {
                "available": defender is not None,
                "antivirus_enabled": antivirus_enabled,
                "realtime_enabled": realtime_enabled,
                "behavior_monitor_enabled": bool(defender and defender.get("BehaviorMonitorEnabled")),
                "download_protection_enabled": bool(defender and defender.get("IoavProtectionEnabled")),
                "network_inspection_enabled": bool(defender and defender.get("NISEnabled")),
                "signature_updated": defender.get("AntivirusSignatureLastUpdated") if defender else None,
                "signature_version": defender.get("AntivirusSignatureVersion") if defender else None,
                "quick_scan_started": defender.get("QuickScanStartTime") if defender else None,
                "full_scan_started": defender.get("FullScanStartTime") if defender else None,
            },
            "firewall": {"available": bool(profiles), "enabled": firewall_enabled, "profiles": profiles},
            "uac": {"available": uac is not None, "enabled": uac_enabled},
            "secure_boot": {"available": secure_boot is not None and bool(secure_boot.get("Supported")), "enabled": secure_boot_enabled},
            "bitlocker": {"available": bitlocker is not None, "volumes": bitlocker if isinstance(bitlocker, list) else ([bitlocker] if bitlocker else [])},
            "updates": {"available": updates is not None, "installed_count": updates.get("Count") if updates else None, "pending_available": pending_updates is not None, "pending_count": pending_count, "pending_titles": (pending_updates.get("Titles") or [])[:10] if isinstance(pending_updates, dict) else []},
            "alert_policy": alert_policy,
            "score_evidence": score_evidence,
            "defender_events": defender_events if isinstance(defender_events, list) else ([defender_events] if defender_events else []),
            "security_events": data_access.get_security_events(100) if data_access else [],
            "sandbox": security_sandbox.get_security_status() if security_sandbox else {},
            "audit_events": audit_events,
            "checked_at": get_current_timestamp(),
        },
    }


@app.get("/api/v1/security/status_snapshot")
async def get_security_status_snapshot(days: int = 1):
    """Return the latest completed security snapshot without rerunning checks."""
    if days not in {1, 3, 7, 30, 180, 365}:
        raise HTTPException(status_code=400, detail="不支持的审计时间范围")
    snapshot = local_task_runtime.get_snapshot(days)
    active_task_id = local_task_runtime.active_keys.get(f"security_status:{days}")
    return {
        "code": 200,
        "message": "安全状态缓存读取成功",
        "data": {
            "snapshot": snapshot.get("data") if snapshot else None,
            "cached_at": snapshot.get("cached_at") if snapshot else None,
            "age_seconds": round(time.time() - snapshot["cached_at"], 1) if snapshot else None,
            "task": local_task_runtime.get_task(active_task_id) if active_task_id else None,
        },
    }


@app.post("/api/v1/security/status_checks")
async def queue_security_status_check(request: dict):
    """Queue a deduplicated background security check instead of blocking UI."""
    days = int(request.get("days", 1))
    if days not in {1, 3, 7, 30, 180, 365}:
        raise HTTPException(status_code=400, detail="不支持的审计时间范围")
    queued = await local_task_runtime.run_security_check(days, force=bool(request.get("force", False)))
    return {"code": 200, "message": "安全检查已调度", "data": queued}


@app.get("/api/v1/security/status_checks/{task_id}")
async def get_security_status_check(task_id: str):
    """Expose non-sensitive status for one queued local security check."""
    task = local_task_runtime.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="安全检查任务不存在或已过期")
    return {"code": 200, "message": "安全检查任务读取成功", "data": task}


@app.get("/api/v1/security/events")
async def list_security_events(status: Optional[str] = None, limit: int = 100):
    """Return persisted local incident summaries, never raw network payloads."""
    if not data_access:
        raise HTTPException(status_code=503, detail="安全事件数据库尚未初始化")
    if status and status not in {"open", "acknowledged", "resolved", "ignored"}:
        raise HTTPException(status_code=400, detail="不支持的事件状态")
    return {"code": 200, "message": "安全事件读取成功", "data": {"events": data_access.get_security_events(max(1, min(limit, 200)), status)}}


@app.patch("/api/v1/security/events/{event_id}")
async def update_security_event(event_id: int, request: dict):
    """Apply an explicit investigator status; this never performs system remediation."""
    if not data_access:
        raise HTTPException(status_code=503, detail="安全事件数据库尚未初始化")
    status = str(request.get("status", ""))
    updated = data_access.update_security_event_status(event_id, status)
    if not updated:
        raise HTTPException(status_code=404, detail="安全事件不存在或状态无效")
    if security_sandbox:
        security_sandbox.audit_operation("security_event_status", True, f"用户更新安全事件状态为 {status}", {"event_id": event_id, "operation_status": status})
    return {"code": 200, "message": "安全事件状态已更新", "data": updated}


@app.delete("/api/v1/security/events/processed")
async def delete_processed_security_events():
    """Permanently remove closed local events while preserving active alerts."""
    if not data_access:
        raise HTTPException(status_code=503, detail="Security event database is unavailable")
    deleted = data_access.delete_processed_security_events()
    if security_sandbox:
        security_sandbox.audit_operation(
            "security_event_cleanup", True, "Cleared processed security events", {"deleted": deleted}
        )
    return {"code": 200, "message": "Processed security events cleared", "data": {"deleted": deleted}}


@app.get("/api/v1/security/alert_policy")
async def get_alert_policy():
    """Return the local, persisted alert policy currently used by collectors."""
    return {"code": 200, "message": "告警规则读取成功", "data": get_security_alert_policy()}


@app.put("/api/v1/security/alert_policy")
async def save_alert_policy(request: dict):
    """Validate and persist user-selected alert thresholds and toggles."""
    if not data_access:
        raise HTTPException(status_code=503, detail="安全事件数据库尚未初始化")
    try:
        policy = validate_security_alert_policy(request)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"告警规则无效：{exc}")
    if not data_access.save_settings("security_alert_policy", policy):
        raise HTTPException(status_code=500, detail="告警规则保存失败")
    if security_sandbox:
        security_sandbox.audit_operation(
            "security_alert_policy", True, "更新本地安全告警规则", {"policy": policy}
        )
    return {"code": 200, "message": "告警规则已保存并立即生效", "data": policy}


@app.get("/api/v1/security/network_monitor")
async def get_network_monitor(limit: int = 50, interface: str = "all"):
    """读取网卡流量、连接元数据及有限的异常规则，不抓包、不读取通信载荷。"""
    global network_monitor_snapshot
    alert_policy = get_security_alert_policy()
    limit = max(1, min(int(limit), 100))
    interface_counters = psutil.net_io_counters(pernic=True)
    interfaces = [{"name": name, "sent": value.bytes_sent, "received": value.bytes_recv}
                  for name, value in sorted(interface_counters.items())]
    if interface != "all" and interface not in interface_counters:
        raise HTTPException(status_code=400, detail="所选网卡不存在，请刷新后重试")
    counters = psutil.net_io_counters() if interface == "all" else interface_counters[interface]
    now = time.time()
    current = {"timestamp": now, "sent": counters.bytes_sent, "received": counters.bytes_recv, "interface": interface}
    previous = network_monitor_snapshot if network_monitor_snapshot and network_monitor_snapshot.get("interface") == interface else None
    if previous and now - previous["timestamp"] > NETWORK_MONITOR_CACHE_TTL_SECONDS:
        previous = None
    network_monitor_snapshot = current
    elapsed = max(now - previous["timestamp"], 0.001) if previous else 0
    upload_rate = max((current["sent"] - previous["sent"]) / elapsed, 0) if previous else 0
    download_rate = max((current["received"] - previous["received"]) / elapsed, 0) if previous else 0
    # 仅保留最近 15 分钟的速率数值；进程、地址和报文内容均不进入趋势缓存。
    network_monitor_history.append({"timestamp": now, "upload_rate": round(upload_rate, 2), "download_rate": round(download_rate, 2)})
    while network_monitor_history and now - network_monitor_history[0]["timestamp"] > NETWORK_MONITOR_CACHE_TTL_SECONDS:
        network_monitor_history.popleft()

    connections = []
    # Aggregate by executable *and PID*.  Grouping only by file name made two
    # different browser/helper processes appear as one ambiguous alert.
    process_totals: Dict[str, Dict[str, Any]] = {}
    try:
        for item in psutil.net_connections(kind="inet"):
            if not item.raddr or item.status not in {"ESTABLISHED", "SYN_SENT", "SYN_RECV", "TIME_WAIT"}:
                continue
            process_name = "系统/未知进程"
            process_path = None
            process_started_at = None
            if item.pid:
                try:
                    process = psutil.Process(item.pid)
                    process_name = process.name()
                    # 路径与启动时间是本机归因证据，不进入长期速率缓存。
                    try:
                        process_path = process.exe()
                    except (psutil.AccessDenied, psutil.NoSuchProcess):
                        process_path = None
                    try:
                        process_started_at = process.create_time()
                    except (psutil.AccessDenied, psutil.NoSuchProcess):
                        process_started_at = None
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    process_name = "受保护进程"
            remote_ip = getattr(item.raddr, "ip", item.raddr[0] if isinstance(item.raddr, tuple) else "")
            remote_port = getattr(item.raddr, "port", item.raddr[1] if isinstance(item.raddr, tuple) and len(item.raddr) > 1 else "")
            local_ip = getattr(item.laddr, "ip", item.laddr[0] if isinstance(item.laddr, tuple) else "")
            local_port = getattr(item.laddr, "port", item.laddr[1] if isinstance(item.laddr, tuple) and len(item.laddr) > 1 else "")
            protocol = "TCP" if item.type == 1 else "UDP"
            try:
                remote_scope = "公网" if ipaddress.ip_address(str(remote_ip)).is_global else "局域网/保留地址"
            except ValueError:
                remote_scope = "未知地址"
            connections.append({"pid": item.pid, "process": process_name, "process_path": process_path, "process_started_at": process_started_at,
                                "protocol": protocol, "status": item.status, "local_ip": local_ip, "local_port": local_port,
                                "remote_ip": remote_ip, "remote_port": remote_port, "remote_scope": remote_scope})
            process_key = f"{process_name}:{item.pid if item.pid is not None else 'unknown'}"
            process_total = process_totals.setdefault(process_key, {
                "process": process_name, "pid": item.pid, "process_path": process_path,
                "process_started_at": process_started_at, "connections": 0, "entries": [],
            })
            process_total["connections"] += 1
            # The snapshot is deliberately bounded and contains connection
            # metadata only: no packet body, hostname lookup or application
            # content is collected here.
            if len(process_total["entries"]) < 30:
                process_total["entries"].append(connections[-1])
    except (psutil.AccessDenied, OSError) as exc:
        logger.warning("读取网络连接受限: %s", exc)

    connections.sort(key=lambda entry: (entry["process"], str(entry["remote_ip"])))
    top_processes = sorted(process_totals.values(), key=lambda entry: entry["connections"], reverse=True)[:10]
    alerts = []
    # Expire deduplication markers after the same 15-minute monitoring window
    # used by the in-memory traffic trend.
    network_monitor_alert_signatures_copy = list(network_monitor_alert_signatures.items())
    for key, detected_at in network_monitor_alert_signatures_copy:
        if now - detected_at > NETWORK_MONITOR_CACHE_TTL_SECONDS:
            network_monitor_alert_signatures.pop(key, None)
    for item in top_processes:
        if alert_policy["monitor_connection_count"] and item["connections"] >= alert_policy["connection_warning_threshold"]:
            connection_samples = item.get("entries", [])
            protocol_counts = Counter(entry["protocol"] for entry in connection_samples)
            remote_ports = Counter(str(entry["remote_port"]) for entry in connection_samples if entry.get("remote_port") not in {None, ""})
            remote_ips = sorted({str(entry["remote_ip"]) for entry in connection_samples if entry.get("remote_ip")})
            local_ips = sorted({str(entry["local_ip"]) for entry in connection_samples if entry.get("local_ip")})
            public_connections = sum(1 for entry in connection_samples if entry.get("remote_scope") == "公网")
            alerts.append({
                "level": "warning",
                "rule": "连接数量异常",
                "message": f"{item['process']}（PID {item['pid'] or '未知'}）当前有 {item['connections']} 个活动外联连接",
                "process": item["process"],
                "pid": item["pid"], "process_path": item.get("process_path"),
                "process_started_at": item.get("process_started_at"),
                "connection_count": item["connections"],
                "connection_samples": connection_samples,
                "unique_remote_ips": len(remote_ips), "remote_ips": remote_ips[:20],
                "local_ips": local_ips[:10], "public_connection_count": public_connections,
                "protocol_distribution": [{"protocol": name, "connections": count} for name, count in protocol_counts.most_common()],
                "top_remote_ports": [{"port": port, "connections": count} for port, count in remote_ports.most_common(10)],
                "detected_at": now,
                "key": f"many:{item['process']}:{item['pid'] or 'unknown'}",
            })
    for item in connections:
        try:
            is_private = ipaddress.ip_address(str(item["remote_ip"])).is_private
        except ValueError:
            is_private = True
        if alert_policy["monitor_sensitive_ports"] and not is_private and item["remote_port"] in {23, 445, 3389}:
            alerts.append({
                "level": "notice",
                "rule": "敏感远程端口",
                "message": f"{item['process']} 连接到公网地址 {item['remote_ip']}:{item['remote_port']}",
                "process": item["process"],
                "pid": item["pid"],
                "protocol": item["protocol"],
                "remote_ip": item["remote_ip"],
                "remote_port": item["remote_port"],
                "local_port": item["local_port"],
                "detected_at": now,
                "key": f"port:{item['process']}:{item['remote_ip']}:{item['remote_port']}",
            })
    upsert_local_security_events([
        {
            "event_key": f"network:{alert['key']}", "category": "network", "severity": alert["level"],
            "title": alert["rule"], "description": alert["message"],
            "evidence": {key: alert.get(key) for key in ("process", "pid", "process_path", "process_started_at", "protocol", "remote_ip", "remote_port", "local_port", "connection_count", "unique_remote_ips", "remote_ips", "local_ips", "public_connection_count", "protocol_distribution", "top_remote_ports", "connection_samples") if alert.get(key) is not None},
        }
        for alert in alerts
    ])
    # 同一告警只审计一次，防止 30 秒轮询导致审计日志膨胀。
    for alert in alerts:
        if alert["key"] not in network_monitor_alert_signatures:
            network_monitor_alert_signatures[alert["key"]] = now
            if security_sandbox:
                security_sandbox.audit_operation(
                    "network_alert",
                    False,
                    alert["message"],
                    {key: alert.get(key) for key in ("rule", "process", "pid", "protocol", "connection_count", "unique_remote_ips", "public_connection_count", "remote_port")},
                )
        alert.pop("key", None)
    return {"code": 200, "message": "读取本机网络元数据成功", "data": {
        "total_sent": counters.bytes_sent, "total_received": counters.bytes_recv,
        "upload_rate": round(upload_rate, 2), "download_rate": round(download_rate, 2),
        "sample_interval": round(elapsed, 2), "active_connections": len(connections),
        "interfaces": interfaces, "selected_interface": interface,
        "trend": list(network_monitor_history), "alerts": alerts, "alert_policy": alert_policy,
        "connections": connections[:limit],
        "top_processes": [{key: value for key, value in item.items() if key != "entries"} for item in top_processes],
        "checked_at": get_current_timestamp(),
    }}


def get_physical_default_route_ips() -> set[str]:
    """Read IPv4 default-route source addresses without changing network state.

    A proxy adapter can install its own lowest-metric route.  We still use the
    route list, but later exclude known virtual adapters so the UI recommends
    the actual physical uplink (for this machine, WLAN) rather than a tunnel.
    """
    try:
        result = subprocess.run(["route", "print", "-4"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    route_ips: set[str] = set()
    for line in result.stdout.splitlines():
        match = re.match(r"\s*0\.0\.0\.0\s+0\.0\.0\.0\s+\S+\s+(\d+\.\d+\.\d+\.\d+)\s+\d+", line)
        if match:
            route_ips.add(match.group(1))
    return route_ips


def get_tshark_interfaces(tshark: str) -> List[Dict[str, Any]]:
    """读取 TShark 网卡并与 Windows 实际适配器匹配，避免默认选中虚拟网卡。"""
    result = subprocess.run([tshark, "-D"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, check=False)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "无法读取抓包网卡")
    addresses = psutil.net_if_addrs()
    adapter_stats = psutil.net_if_stats()
    default_route_ips = get_physical_default_route_ips()
    virtual_keywords = ("virtual", "virtualbox", "vmware", "loopback", "flclash", "本地连接*", "usb")
    interfaces: List[Dict[str, Any]] = []
    for line in result.stdout.splitlines():
        match = re.match(r"\s*(\d+)\.\s+(.*)", line)
        if match:
            raw_name = match.group(2).strip()
            # tshark Windows 输出通常形如 "\\Device\\NPF_{GUID} (WLAN)"。
            friendly_match = re.search(r"\(([^()]*)\)\s*$", raw_name)
            friendly_name = friendly_match.group(1).strip() if friendly_match else raw_name
            ipv4 = [
                address.address for address in addresses.get(friendly_name, [])
                if getattr(address, "family", None) == socket.AF_INET and address.address
            ]
            is_up = bool(adapter_stats.get(friendly_name) and adapter_stats[friendly_name].isup)
            friendly_lower = friendly_name.lower()
            is_virtual = any(keyword in friendly_lower for keyword in virtual_keywords)
            # 只推荐处于 Windows 默认路由上的实体网卡，避免误选 VMware、
            # VirtualBox、FlClash 等能联网但不是用户真实出口的虚拟适配器。
            recommended = is_up and not is_virtual and any(value in default_route_ips for value in ipv4)
            display_name = friendly_name
            if ipv4:
                display_name = f"{friendly_name} · {ipv4[0]}"
            if recommended:
                display_name += "（推荐）"
            elif is_virtual:
                display_name += "（虚拟/代理）"
            interfaces.append({
                "id": match.group(1), "name": raw_name, "friendly_name": friendly_name,
                "display_name": display_name, "ipv4": ipv4, "is_up": is_up,
                "is_virtual": is_virtual, "recommended": recommended,
            })
    # 推荐物理网卡优先，其次是在线实体网卡，最后才是虚拟与离线接口。
    interfaces.sort(key=lambda item: (0 if item["recommended"] else 1 if item["is_up"] and not item["is_virtual"] else 2 if item["is_up"] else 3, int(item["id"])))
    return interfaces


def get_system_network_interfaces() -> List[Dict[str, Any]]:
    """Return Windows adapter names and addresses for selection in external tools.

    These are system adapter labels only, not capture handles.  They let the
    user match the adapter shown in this platform with the adapter selector in
    Capsa when Capsa is used as the capture provider.
    """
    counters = psutil.net_io_counters(pernic=True)
    addresses = psutil.net_if_addrs()
    interfaces: List[Dict[str, Any]] = []
    for name in sorted(set(counters) | set(addresses)):
        ipv4 = []
        for address in addresses.get(name, []):
            if getattr(address, "family", None) == socket.AF_INET and address.address:
                ipv4.append(address.address)
        interfaces.append({
            "name": name,
            "ipv4": ipv4,
            "active": bool(counters.get(name) and (counters[name].bytes_sent or counters[name].bytes_recv)),
        })
    return interfaces


@app.get("/api/v1/security/packet_capture/providers")
async def get_packet_capture_providers():
    """Report capture integrations without initiating any network capture."""
    capsa = find_colasoft_capsa()
    tshark = find_tshark()
    return {
        "code": 200,
        "message": "抓包工具状态读取成功",
        "data": {
            "colasoft": {
                "available": bool(capsa),
                "path": capsa,
                "mode": "desktop",
                "notice": "科来将以独立窗口抓包；平台不读取其实时通信内容。",
                "interfaces": get_system_network_interfaces(),
            },
            "tshark": {"available": bool(tshark), "path": tshark, "mode": "command_line"},
        },
    }


@app.post("/api/v1/security/packet_capture/colasoft/launch")
async def launch_colasoft_capture():
    """Open the installed Capsa application after an explicit user action."""
    capsa = find_colasoft_capsa()
    if not capsa:
        raise HTTPException(status_code=503, detail="未找到科来网络分析系统，请先完成安装")
    try:
        process = subprocess.Popen(
            [capsa],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"无法启动科来：{exc}")
    if security_sandbox:
        security_sandbox.audit_operation(
            "colasoft_launch",
            True,
            "用户确认后启动科来网络分析系统",
            {"application_name": "Csnas.exe", "process_id": process.pid, "launch_status": "started"},
        )
    return {
        "code": 200,
        "message": "科来网络分析系统已启动，请在科来窗口中选择网卡并开始抓包",
        "data": {"pid": process.pid, "path": capsa},
    }


@app.get("/api/v1/security/packet_capture/interfaces")
async def list_packet_capture_interfaces():
    """返回可抓包网卡，不启动抓包。"""
    tshark = find_tshark()
    if not tshark:
        raise HTTPException(status_code=503, detail="未找到 Wireshark/TShark，请安装 Wireshark（含 Npcap）")
    try:
        interfaces = get_tshark_interfaces(tshark)
        recommended = next((item["id"] for item in interfaces if item["recommended"]), interfaces[0]["id"] if interfaces else None)
        return {"code": 200, "message": "读取抓包网卡成功", "data": {"tshark": tshark, "interfaces": interfaces, "default_interface_id": recommended}}
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(status_code=500, detail=f"读取抓包网卡失败：{exc}")


@app.post("/api/v1/security/packet_capture/start")
async def start_packet_capture(request: dict):
    """开始用户明确确认过的短时抓包；参数经约束且不使用 shell。"""
    tshark = find_tshark()
    if not tshark:
        raise HTTPException(status_code=503, detail="未找到 Wireshark/TShark")
    interface_id = str(request.get("interface_id", "")).strip()
    duration = int(request.get("duration_seconds", 30))
    capture_filter = str(request.get("capture_filter", "")).strip()
    if duration < 5 or duration > 300:
        raise HTTPException(status_code=400, detail="抓包时长应为 5 到 300 秒")
    if len(capture_filter) > 200 or any(character in capture_filter for character in "\r\n"):
        raise HTTPException(status_code=400, detail="抓包过滤条件无效")
    interfaces = get_tshark_interfaces(tshark)
    if interface_id not in {item["id"] for item in interfaces}:
        raise HTTPException(status_code=400, detail="请选择有效网卡")
    queued = local_task_runtime.create_external_task(
        "packet_capture", f"packet_capture:{interface_id}", "抓包任务已排队",
        {"interface_id": interface_id, "duration_seconds": duration, "filter_enabled": bool(capture_filter)},
    )
    if queued["deduplicated"]:
        existing = queued["task"] or {}
        capture_id = (existing.get("result") or {}).get("capture_id")
        return {
            "code": 200,
            "message": "该网卡已有抓包任务在运行，已返回现有任务",
            "data": {"capture_id": capture_id, "runtime_task": existing, "deduplicated": True},
        }
    runtime_task = queued["task"]
    capture_dir = captures_directory()
    capture_id = secrets.token_urlsafe(10)
    capture_path = capture_dir / f"capture-{int(time.time())}-{capture_id}.pcapng"
    command = [tshark, "-i", interface_id, "-a", f"duration:{duration}", "-w", str(capture_path)]
    if capture_filter:
        command.extend(["-f", capture_filter])
    try:
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        local_task_runtime.update_external_task(runtime_task["task_id"], "failed", "抓包进程启动失败", error=str(exc))
        raise HTTPException(status_code=500, detail=f"无法启动抓包：{exc}")
    runtime_task = local_task_runtime.update_external_task(
        runtime_task["task_id"], "capturing", "正在采集本机网络包头元数据",
        result={"capture_id": capture_id, "interface_id": interface_id, "path": str(capture_path)},
    )
    packet_capture_sessions[capture_id] = {
        "process": process, "path": capture_path, "started_at": time.time(), "duration": duration,
        "interface_id": interface_id, "filter": capture_filter, "runtime_task_id": runtime_task["task_id"],
        "cancelled": False,
    }
    if security_sandbox:
        security_sandbox.audit_operation(
            "packet_capture",
            True,
            f"开始本地抓包：网卡 {interface_id}，时长 {duration} 秒",
            {
                "interface_id": interface_id,
                "capture_duration_seconds": duration,
                "filter_enabled": bool(capture_filter),
            },
        )
    return {"code": 200, "message": "抓包已开始；系统仅在本机保存 pcapng 文件", "data": {"capture_id": capture_id, "duration": duration, "path": str(capture_path), "runtime_task": runtime_task, "deduplicated": False}}


def get_capture_history() -> List[Dict[str, Any]]:
    """List local capture metadata only; packet contents are never read here."""
    sessions_by_path = {str(item.get("path")): (capture_id, item) for capture_id, item in packet_capture_sessions.items()}
    records: List[Dict[str, Any]] = []
    for capture_path in sorted(captures_directory().glob("*.pcapng"), key=lambda item: item.stat().st_mtime, reverse=True):
        capture_id, session = sessions_by_path.get(str(capture_path), (None, None))
        running = bool(session and session.get("process") and session["process"].poll() is None)
        stat = capture_path.stat()
        records.append({
            "filename": capture_path.name,
            "capture_id": capture_id,
            "size": stat.st_size,
            "created_at": stat.st_mtime,
            "running": running,
            "interface_id": session.get("interface_id") if session else None,
            "duration": session.get("duration") if session else None,
        })
    return records


def get_capture_path_from_filename(filename: str) -> Path:
    """Resolve a history filename strictly inside the managed capture directory."""
    candidate = Path(str(filename))
    if candidate.name != str(filename) or candidate.suffix.lower() != ".pcapng":
        raise HTTPException(status_code=400, detail="无效的抓包文件名")
    path = captures_directory() / candidate.name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="抓包文件不存在或已删除")
    return path


@app.get("/api/v1/security/packet_capture/history")
async def list_packet_capture_history():
    """Return the managed capture list, excluding packet payloads by design."""
    return {"code": 200, "message": "抓包历史读取成功", "data": {"captures": get_capture_history()}}


@app.delete("/api/v1/security/packet_capture/history/{filename}")
async def delete_packet_capture_history(filename: str):
    """Delete one finished managed capture after an explicit UI confirmation."""
    path = get_capture_path_from_filename(filename)
    active_paths = {
        str(item.get("path")) for item in packet_capture_sessions.values()
        if item.get("process") and item["process"].poll() is None
    }
    if str(path) in active_paths:
        raise HTTPException(status_code=409, detail="抓包仍在进行，不能删除")
    size = path.stat().st_size
    try:
        path.unlink()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"删除抓包文件失败：{exc}")
    if security_sandbox:
        security_sandbox.audit_operation(
            "packet_capture_delete",
            True,
            "用户确认后删除本地抓包文件",
            {"operation_status": "deleted", "file_size_bytes": size},
        )
    return {"code": 200, "message": "抓包文件已删除", "data": {"filename": path.name, "deleted_bytes": size}}


def get_packet_capture_status_data(capture_id: str, session: Dict[str, Any]) -> Dict[str, Any]:
    """Synchronize a TShark session with the controlled task runtime."""
    process = session["process"]
    running = process.poll() is None
    runtime_task_id = session.get("runtime_task_id")
    runtime_task = local_task_runtime.get_task(runtime_task_id) if runtime_task_id else None
    if not running and runtime_task and runtime_task.get("status") in {"queued", "running", "capturing", "analysing"}:
        if session.get("cancelled"):
            runtime_task = local_task_runtime.update_external_task(
                runtime_task_id, "cancelled", "抓包已由用户停止，已保留当前抓包文件",
                result={**(runtime_task.get("result") or {}), "capture_id": capture_id},
            )
        elif process.returncode not in {0, None}:
            runtime_task = local_task_runtime.update_external_task(
                runtime_task_id, "failed", "抓包进程异常结束", error=f"TShark 退出码 {process.returncode}",
            )
        else:
            runtime_task = local_task_runtime.update_external_task(
                runtime_task_id, "completed", "抓包完成，可生成态势报告",
                result={**(runtime_task.get("result") or {}), "capture_id": capture_id},
            )
    path = session["path"]
    return {
        "capture_id": capture_id, "running": running, "cancelled": bool(session.get("cancelled")),
        "path": str(path), "size": path.stat().st_size if path.exists() else 0,
        "duration": session["duration"], "started_at": session["started_at"],
        "runtime_task": runtime_task,
    }


@app.get("/api/v1/security/packet_capture/{capture_id}")
async def get_packet_capture_status(capture_id: str):
    session = packet_capture_sessions.get(capture_id)
    if not session:
        raise HTTPException(status_code=404, detail="抓包会话不存在或已失效")
    data = get_packet_capture_status_data(capture_id, session)
    if data["running"]:
        message = "抓包进行中"
    elif data["cancelled"]:
        message = "抓包已停止，已保留当前文件"
    else:
        message = "抓包已完成"
    return {"code": 200, "message": message, "data": data}


@app.post("/api/v1/security/packet_capture/{capture_id}/cancel")
async def cancel_packet_capture(capture_id: str):
    """Stop one active capture while preserving any safely written pcapng data."""
    session = packet_capture_sessions.get(capture_id)
    if not session:
        raise HTTPException(status_code=404, detail="抓包会话不存在或已失效")
    process = session["process"]
    if process.poll() is None:
        try:
            process.terminate()
            await asyncio.to_thread(process.wait, 5)
        except subprocess.TimeoutExpired:
            process.kill()
            await asyncio.to_thread(process.wait, 3)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"停止抓包失败：{exc}")
    session["cancelled"] = True
    runtime_task_id = session.get("runtime_task_id")
    if runtime_task_id:
        local_task_runtime.update_external_task(
            runtime_task_id, "cancelled", "抓包已由用户停止，已保留当前抓包文件",
            result={"capture_id": capture_id, "path": str(session["path"]), "interface_id": session["interface_id"]},
        )
    if security_sandbox:
        security_sandbox.audit_operation(
            "packet_capture_cancel", True, "用户停止本地抓包并保留已有文件",
            {"interface_id": session["interface_id"], "capture_id": capture_id},
        )
    return {"code": 200, "message": "抓包已停止，当前已写入的数据已保留", "data": get_packet_capture_status_data(capture_id, session)}


@app.get("/api/v1/security/packet_capture/{capture_id}/report")
async def get_packet_capture_report(capture_id: str, filename: Optional[str] = None):
    """以中文汇总协议、地址和域名等元数据；不读取任何报文载荷。"""
    session = packet_capture_sessions.get(capture_id)
    tshark = find_tshark()
    if not tshark:
        raise HTTPException(status_code=404, detail="未找到 TShark，无法生成抓包报告")
    if session and session["process"].poll() is None:
        raise HTTPException(status_code=409, detail="抓包尚未完成，请稍后再生成报告")
    if session:
        path = session["path"]
    elif filename:
        # 历史 pcapng 即便跨服务重启仍保留在受管理目录，可重新分析其元数据。
        path = get_capture_path_from_filename(filename)
    else:
        raise HTTPException(status_code=404, detail="抓包会话已失效；请从本地抓包档案选择文件重新分析")
    if not path.exists():
        raise HTTPException(status_code=404, detail="抓包文件不存在")
    # Extract only protocol and connection metadata. Payload, URLs, request
    # bodies, credentials and Cookie values are intentionally excluded.
    fields = [
        "frame.time_epoch", "frame.len", "frame.protocols", "ip.src", "ip.dst",
        "tcp.srcport", "tcp.dstport", "udp.srcport", "udp.dstport",
        "dns.qry.name", "tls.handshake.extensions_server_name", "http.request.method",
        "http.response.code", "frame.number", "ipv6.src", "ipv6.dst", "tcp.flags",
    ]
    command = [tshark, "-n", "-r", str(path), "-T", "fields", "-E", "separator=\t", "-E", "occurrence=f", "-c", "10000"] + [value for field in fields for value in ("-e", field)]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
    if result.returncode != 0:
        raise HTTPException(status_code=500, detail=result.stderr.strip() or "无法分析抓包文件")
    protocol_counts: Counter[str] = Counter()
    domains: set[str] = set()
    remote_hosts: Dict[str, Dict[str, Any]] = {}
    ports: Counter[str] = Counter()
    transport_counts: Counter[str] = Counter()
    http_statuses: Counter[str] = Counter()
    timeline: Counter[int] = Counter()
    flow_records: Dict[str, Dict[str, Any]] = {}
    packet_samples: List[Dict[str, Any]] = []
    layer_counters: Dict[str, Counter[str]] = {
        "链路层": Counter(), "网络层": Counter(), "传输层": Counter(), "应用层": Counter(),
    }
    total_frames = 0
    total_bytes = 0
    capture_times: List[float] = []
    local_ips = {"127.0.0.1", "::1"}
    for addresses in psutil.net_if_addrs().values():
        for address in addresses:
            if getattr(address, "family", None) in {socket.AF_INET, socket.AF_INET6} and address.address:
                local_ips.add(address.address.split("%")[0])
    meaningful_protocols = {"HTTP", "HTTP2", "HTTP3", "TLS", "QUIC", "DNS", "MDNS", "SSDP", "DHCP", "ICMP", "ICMPV6", "ARP", "TCP", "UDP"}
    link_protocols = {"ETH", "ETHERNET", "SLL", "SLL2", "WLAN", "NULL", "LOOP"}
    network_protocols = {"IP", "IPV6", "ARP"}
    transport_protocols = {"TCP", "UDP", "ICMP", "ICMPV6", "SCTP"}
    non_application_protocols = link_protocols | network_protocols | transport_protocols | {"ETHERTYPE", "DATA"}
    for line in result.stdout.splitlines():
        values = line.split("\t")
        # tshark 对没有该字段的报文会留空；补齐位置以确保字段索引稳定。
        values.extend([""] * (len(fields) - len(values)))
        total_frames += 1
        try:
            timestamp = float(values[0])
            capture_times.append(timestamp)
            timeline[int(timestamp)] += 1
        except (TypeError, ValueError, IndexError):
            pass
        frame_bytes = 0
        try:
            frame_bytes = max(0, int(values[1]))
            total_bytes += frame_bytes
        except (TypeError, ValueError, IndexError):
            pass
        stack = [value.upper() for value in (values[2].split(":") if len(values) > 2 and values[2] else [])]
        protocol_counts[next((value for value in reversed(stack) if value in meaningful_protocols), "OTHER")] += 1
        if "TCP" in stack:
            transport_counts["TCP"] += 1
        if "UDP" in stack:
            transport_counts["UDP"] += 1
        # IPv4 优先；当报文只有 IPv6 时同样保留源/目标地址。
        source = values[3] or values[14]
        target = values[4] or values[15]
        source_port = values[5] or values[7]
        target_port = values[6] or values[8]
        link_layer = next((value for value in stack if value in link_protocols), "其他链路协议")
        network_layer = next((value for value in stack if value in network_protocols), "无网络层地址")
        transport_layer = next((value for value in stack if value in transport_protocols), "未识别传输层")
        application_layer = next((value for value in reversed(stack) if value not in non_application_protocols), "未识别应用协议")
        layer_counters["链路层"][link_layer] += 1
        layer_counters["网络层"][network_layer] += 1
        layer_counters["传输层"][transport_layer] += 1
        layer_counters["应用层"][application_layer] += 1
        protocol_stack = " → ".join(stack) if stack else "未识别协议栈"
        remote_ip, remote_port, direction = "", "", ""
        if source in local_ips and target:
            remote_ip, remote_port, direction = target, target_port, "出站"
        elif target in local_ips and source:
            remote_ip, remote_port, direction = source, source_port, "入站"
        if remote_ip:
            try:
                is_public = ipaddress.ip_address(remote_ip).is_global
            except ValueError:
                is_public = False
            host = remote_hosts.setdefault(remote_ip, {"remote_ip": remote_ip, "frames": 0, "bytes": 0, "directions": Counter(), "is_public": is_public})
            host["frames"] += 1
            host["bytes"] += frame_bytes
            host["directions"][direction] += 1
            if remote_port:
                ports[remote_port] += 1
        # 会话流以源/目标 IP、端口和传输协议聚合，方便直接定位通信双方。
        if source or target:
            flow_key = "|".join([source or "-", source_port or "-", target or "-", target_port or "-", transport_layer])
            flow = flow_records.setdefault(flow_key, {
                "source_ip": source or "-", "source_port": source_port or "-",
                "destination_ip": target or "-", "destination_port": target_port or "-",
                "transport": transport_layer, "application": application_layer,
                "protocol_stack": protocol_stack, "frames": 0, "bytes": 0,
            })
            flow["frames"] += 1
            flow["bytes"] += frame_bytes
        # 只保留包头元数据的有限样本，绝不返回载荷、Cookie、账号或聊天正文。
        if len(packet_samples) < 200:
            packet_samples.append({
                "number": values[13] or total_frames, "timestamp": values[0], "bytes": frame_bytes,
                "source_ip": source or "-", "source_port": source_port or "-",
                "destination_ip": target or "-", "destination_port": target_port or "-",
                "protocol_stack": protocol_stack,
                "layers": {"link": link_layer, "network": network_layer, "transport": transport_layer, "application": application_layer},
                "tcp_flags": values[16] or "-",
            })
        for value in values[9:11]:
            if value:
                domains.add(value)
        status = values[12] if len(values) > 12 else ""
        if status:
            http_statuses[status] += 1
    translations = {"TCP": "传输控制协议", "UDP": "用户数据报协议", "DNS": "域名解析", "TLS": "加密握手", "HTTP": "网页请求", "HTTP2": "加密网页传输", "HTTP3": "基于 QUIC 的网页传输", "QUIC": "快速加密传输", "ARP": "局域网地址解析", "ICMP": "网络连通性控制", "ICMPV6": "IPv6 连通性控制", "SSDP": "局域网设备发现", "MDNS": "局域网名称发现", "DHCP": "自动获取网络地址", "OTHER": "其他或未分类协议"}
    protocols = [{"protocol": name, "chinese": translations.get(name, "其他协议"), "frames": count} for name, count in protocol_counts.most_common(10)]
    findings = []
    if protocol_counts.get("HTTP"):
        findings.append({"level": "notice", "title": "发现未加密网页流量", "description": f"检测到 {protocol_counts['HTTP']} 帧 HTTP 元数据；公开网络中建议优先使用 HTTPS。"})
    if protocol_counts.get("SSDP") or protocol_counts.get("MDNS"):
        findings.append({"level": "info", "title": "存在局域网设备发现流量", "description": "SSDP 或 mDNS 常用于投屏、打印机等设备发现，通常属于正常现象。"})
    if protocol_counts.get("TLS") or protocol_counts.get("QUIC") or protocol_counts.get("HTTP3"):
        findings.append({"level": "success", "title": "主要网页流量使用加密传输", "description": "TLS、QUIC 或 HTTP/3 仅显示连接元数据，系统不会解密或展示通信正文。"})
    if not findings:
        findings.append({"level": "info", "title": "未发现明确异常规则", "description": "报告用于辅助理解流量结构，不能替代专业安全研判。"})
    service_names = {"53": "DNS", "80": "HTTP", "123": "NTP 时间同步", "443": "HTTPS", "445": "SMB 文件共享", "3389": "远程桌面", "5353": "mDNS 设备发现", "1900": "SSDP 设备发现"}
    endpoint_records = []
    for host in sorted(remote_hosts.values(), key=lambda item: (item["bytes"], item["frames"]), reverse=True)[:12]:
        directions = " / ".join(f"{name} {count}" for name, count in host["directions"].items())
        endpoint_records.append({"remote_ip": host["remote_ip"], "frames": host["frames"], "bytes": host["bytes"], "directions": directions, "scope": "公网地址" if host["is_public"] else "局域网/组播地址"})
    four_layer_summary = [
        {"layer": layer, "items": [{"protocol": name, "frames": count} for name, count in counter.most_common(5)]}
        for layer, counter in layer_counters.items()
    ]
    top_flows = sorted(flow_records.values(), key=lambda item: (item["bytes"], item["frames"]), reverse=True)[:30]
    return {"code": 200, "message": "中文抓包报告生成完成", "data": {
        "file": path.name, "size": path.stat().st_size, "protocols": protocols,
        "summary": {"total_frames": total_frames, "total_bytes": total_bytes, "unique_endpoints": len(remote_hosts), "domain_count": len(domains), "duration_seconds": round(max(capture_times) - min(capture_times), 2) if len(capture_times) > 1 else 0},
        "domains": sorted(domains)[:100],
        "top_endpoints": endpoint_records,
        "top_ports": [{"port": port, "service": service_names.get(port, "未知/应用自定义端口"), "frames": count} for port, count in ports.most_common(10)],
        "four_layer_summary": four_layer_summary,
        "top_flows": top_flows,
        "packet_samples": packet_samples,
        "transport": [{"protocol": name, "frames": count} for name, count in transport_counts.most_common()],
        "http_statuses": [{"status": name, "frames": count} for name, count in http_statuses.most_common(8)],
        "timeline": [{"timestamp": timestamp, "frames": count} for timestamp, count in sorted(timeline.items())[-30:]],
        "findings": findings,
        "notice": "报告仅分析协议、IP、端口和域名等元数据，不包含或翻译密码、Cookie、聊天正文及 HTTPS 加密内容。",
    }}


def localize_tshark_verbose_text(raw_text: str) -> str:
    """Add Chinese labels to TShark's verbose field names without touching bytes.

    TShark has no Chinese locale for its ``-V`` packet tree.  This is a
    presentation-only translation of common protocol/field labels; packet
    values, hex dump and application payload remain exactly as captured.
    """
    replacements = {
        "Internet Protocol Version 6": "互联网协议版本 6 [Internet Protocol Version 6]",
        "Internet Protocol Version 4": "互联网协议版本 4 [Internet Protocol Version 4]",
        "Transmission Control Protocol": "传输控制协议 [Transmission Control Protocol]",
        "User Datagram Protocol": "用户数据报协议 [User Datagram Protocol]",
        "Simple Service Discovery Protocol": "简单服务发现协议 [Simple Service Discovery Protocol]",
        "Domain Name System": "域名系统 [Domain Name System]",
        "Transport Layer Security": "传输层安全协议 [Transport Layer Security]",
        "Hypertext Transfer Protocol": "超文本传输协议 [Hypertext Transfer Protocol]",
        "Ethernet II": "以太网 II [Ethernet II]",
        "Frame ": "数据包信息 [Frame] ",
        "Arrival Time": "到达时间 [Arrival Time]",
        "Epoch Time": "Unix 时间戳 [Epoch Time]",
        "Frame Number": "数据包编号 [Frame Number]",
        "Frame Length": "数据包长度 [Frame Length]",
        "Capture Length": "捕获长度 [Capture Length]",
        "Source Address": "源地址 [Source Address]",
        "Destination Address": "目标地址 [Destination Address]",
        "Source Port": "源端口 [Source Port]",
        "Destination Port": "目标端口 [Destination Port]",
        "Header Length": "首部长度 [Header Length]",
        "Total Length": "总长度 [Total Length]",
        "Identification": "标识 [Identification]",
        "Time to Live": "生存时间 [Time to Live]",
        "Header Checksum": "首部校验和 [Header Checksum]",
        "Checksum": "校验和 [Checksum]",
        "Fragment offset": "分片偏移 [Fragment Offset]",
        "Flags": "分段标志 [Flags]",
        "Version": "版本 [Version]",
        "Protocol": "协议 [Protocol]",
        "Length": "长度 [Length]",
        "Source:": "源地址:",
        "Destination:": "目标地址:",
        "Src:": "源地址:",
        "Dst:": "目标地址:",
    }
    # A single regex pass prevents a shorter label such as ``Length`` from
    # changing the English reference retained inside ``[Total Length]``.
    pattern = "|".join(re.escape(label) for label in sorted(replacements, key=len, reverse=True))
    return re.sub(pattern, lambda match: replacements[match.group(0)], raw_text)


@app.get("/api/v1/security/packet_capture/{capture_id}/packet/{packet_number}/raw")
async def get_packet_capture_raw_packet(capture_id: str, packet_number: int, filename: Optional[str] = None):
    """Temporarily render one locally captured raw frame after explicit user confirmation.

    The endpoint deliberately accepts only an in-memory capture id and numeric
    frame number.  It never saves raw bytes in the audit database or sends them
    to a third party; the browser receives a bounded local-only TShark view.
    """
    session = packet_capture_sessions.get(capture_id)
    tshark = find_tshark()
    if not tshark:
        raise HTTPException(status_code=404, detail="未找到 TShark，无法读取原始帧")
    if packet_number < 1 or packet_number > 1000000:
        raise HTTPException(status_code=400, detail="无效的数据包编号")
    if session and session["process"].poll() is None:
        raise HTTPException(status_code=409, detail="抓包尚未完成，暂不能读取原始帧")
    if session:
        path = session["path"]
    elif filename:
        # 服务重启后会话内存会清空，但用户保留的受管理 pcapng 仍可安全读取。
        path = get_capture_path_from_filename(filename)
    else:
        raise HTTPException(status_code=404, detail="抓包会话已失效；请返回抓包档案重新选择文件，或重新生成报告")
    if not path.exists():
        raise HTTPException(status_code=404, detail="抓包文件不存在或已被清理")
    # The filter is built solely from an integer path parameter, not user shell input.
    # Do not use ``-c 1`` here: TShark applies that read limit before the
    # display filter, which makes every requested frame except frame 1 appear
    # missing.  ``frame.number`` is unique, so the display filter itself
    # already guarantees that at most one frame is rendered.
    command = [tshark, "-n", "-r", str(path), "-Y", f"frame.number == {packet_number}", "-V", "-x"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, check=False)
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="读取原始帧超时")
    if result.returncode != 0:
        raise HTTPException(status_code=500, detail=result.stderr.strip() or "无法读取原始帧")
    raw_text = result.stdout.strip()
    if not raw_text:
        raise HTTPException(status_code=404, detail="未找到该数据包；它可能不在当前抓包文件中")
    # Keep a responsive upper bound for the browser. The underlying pcap remains unchanged.
    max_characters = 180000
    truncated = len(raw_text) > max_characters
    if truncated:
        raw_text = raw_text[:max_characters]
    if security_sandbox:
        security_sandbox.audit_operation(
            "packet_raw_view",
            True,
            "用户确认后在本机查看单个数据包的原始帧",
            {"packet_number": packet_number, "view_mode": "local_only", "content_saved": False, "capture_file": path.name},
        )
    return {"code": 200, "message": "原始帧读取完成", "data": {
        "packet_number": packet_number, "raw_text": raw_text,
        "localized_text": localize_tshark_verbose_text(raw_text), "truncated": truncated,
        "notice": "此内容可能包含敏感通信数据，仅在当前浏览器会话中临时显示；不会写入审计数据库或上传。",
        "translation_notice": "中文视图仅翻译协议与字段名称；IP、端口、十六进制字节及报文正文均保持原始值。",
    }}


@app.delete("/api/v1/security/audit_logs")
async def delete_security_audit_logs(days: int = 1):
    if days not in {1, 3, 7, 30, 180, 365}:
        raise HTTPException(status_code=400, detail="不支持的审计时间范围")
    if not data_access:
        raise HTTPException(status_code=503, detail="数据库尚未初始化")
    deleted = data_access.delete_audit_logs(days)
    return {"code": 200, "message": f"已删除最近 {days} 天的审计记录", "data": {"deleted": deleted}}


@app.get("/api/v1/security/audit_logs/export")
async def export_security_audit_logs(days: int = 1):
    """导出当前筛选范围内的本程序审计记录为 UTF-8 CSV。"""
    if days not in {1, 3, 7, 30, 180, 365}:
        raise HTTPException(status_code=400, detail="不支持的审计时间范围")
    if not data_access:
        raise HTTPException(status_code=503, detail="数据库尚未初始化")
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["编号", "时间", "操作类型", "结果", "说明", "技术详情"])
    for event in data_access.get_audit_logs(1000, days=days):
        writer.writerow([
            event.get("id"), event.get("created_at"), event.get("event_type"), event.get("result"),
            event.get("action"), json.dumps(event.get("details", {}), ensure_ascii=False),
        ])
    filename = f"astracore-audit-{days}days.csv"
    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


STORAGE_RETENTION_OPTIONS = {1, 3, 7, 30, 180, 365}
DEFAULT_STORAGE_POLICY = {"retention_days": 365, "capture_retention_hours": 24, "network_trend_minutes": 15}


def get_storage_policy() -> Dict[str, int]:
    """Read the persisted local retention policy with safe defaults."""
    saved = data_access.get_settings("storage_policy") if data_access else {}
    retention_days = int(saved.get("retention_days", DEFAULT_STORAGE_POLICY["retention_days"]))
    capture_hours = int(saved.get("capture_retention_hours", DEFAULT_STORAGE_POLICY["capture_retention_hours"]))
    if retention_days not in STORAGE_RETENTION_OPTIONS:
        retention_days = DEFAULT_STORAGE_POLICY["retention_days"]
    if not 1 <= capture_hours <= 24 * 30:
        capture_hours = DEFAULT_STORAGE_POLICY["capture_retention_hours"]
    return {**DEFAULT_STORAGE_POLICY, "retention_days": retention_days, "capture_retention_hours": capture_hours}


def save_storage_policy(retention_days: int, capture_retention_hours: int) -> Dict[str, int]:
    """Validate and persist the storage policy in the existing settings table."""
    if retention_days not in STORAGE_RETENTION_OPTIONS:
        raise ValueError("不支持的记录保留期限")
    if not 1 <= capture_retention_hours <= 24 * 30:
        raise ValueError("抓包保留时间应在 1 小时到 30 天之间")
    policy = {**DEFAULT_STORAGE_POLICY, "retention_days": retention_days, "capture_retention_hours": capture_retention_hours}
    if not data_access or not data_access.save_settings("storage_policy", policy):
        raise RuntimeError("存储策略保存失败")
    return policy


def directory_size(path: Path) -> int:
    """Count regular files only so storage statistics remain safe and fast."""
    if not path.exists():
        return 0
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def remove_expired_captures(retention_hours: int) -> int:
    """Remove only completed pcapng files older than the requested retention window."""
    cutoff = time.time() - retention_hours * 3600
    active_paths = {str(item.get("path")) for item in packet_capture_sessions.values() if item.get("process") and item["process"].poll() is None}
    deleted = 0
    for capture in captures_directory().glob("*.pcapng"):
        if str(capture) in active_paths or capture.stat().st_mtime >= cutoff:
            continue
        try:
            capture.unlink()
            deleted += 1
        except OSError as exc:
            logger.warning("Unable to remove expired capture %s: %s", capture, exc)
    return deleted


def apply_storage_retention(retention_days: int = 365, capture_retention_hours: int = 24) -> Dict[str, int]:
    """Apply the default local retention policy and compact SQLite afterward."""
    if not data_access:
        return {"audit_logs": 0, "automation_history": 0, "security_events": 0, "captures": 0}
    cutoff = datetime.utcnow() - timedelta(days=retention_days)
    deleted = data_access.purge_history_before(cutoff)
    deleted["captures"] = remove_expired_captures(capture_retention_hours)
    if any(deleted.values()):
        data_access.vacuum_sqlite()
    return deleted


@app.get("/api/v1/storage/summary")
async def get_storage_summary():
    """Expose local database and cache sizes without reading private file contents."""
    if not data_access:
        raise HTTPException(status_code=503, detail="数据库尚未初始化")
    data_dir = local_data_directory()
    database_path = Path(urllib.parse.unquote(settings.database_url.removeprefix("sqlite:///")))
    capture_dir = captures_directory()
    return {
        "code": 200,
        "message": "本地存储统计读取成功",
        "data": {
            "database_path": str(database_path),
            "database_bytes": database_path.stat().st_size if database_path.exists() else 0,
            "capture_bytes": directory_size(capture_dir),
            "capture_files": len(list(capture_dir.glob("*.pcapng"))),
            "data_directory": str(data_dir),
            "counts": data_access.get_storage_counts(),
            "policy": get_storage_policy(),
        },
    }


@app.put("/api/v1/storage/policy")
async def update_storage_policy(request: dict):
    """Persist retention choices without deleting any data."""
    try:
        policy = save_storage_policy(
            int(request.get("retention_days", DEFAULT_STORAGE_POLICY["retention_days"])),
            int(request.get("capture_retention_hours", DEFAULT_STORAGE_POLICY["capture_retention_hours"])),
        )
        return {"code": 200, "message": "保留策略已保存", "data": policy}
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/v1/storage/cleanup")
async def cleanup_local_storage(request: dict):
    """Delete expired local metadata and capture files only after an explicit UI action."""
    retention_days = int(request.get("retention_days", 365))
    capture_retention_hours = int(request.get("capture_retention_hours", 24))
    if retention_days not in STORAGE_RETENTION_OPTIONS:
        raise HTTPException(status_code=400, detail="不支持的记录保留期限")
    if not 1 <= capture_retention_hours <= 24 * 30:
        raise HTTPException(status_code=400, detail="抓包保留时间应在 1 小时到 30 天之间")
    save_storage_policy(retention_days, capture_retention_hours)
    deleted = apply_storage_retention(retention_days, capture_retention_hours)
    if security_sandbox:
        security_sandbox.audit_operation(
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
    return {"code": 200, "message": "本地缓存清理完成", "data": {"deleted": deleted}}


@app.get("/api/v1/storage/backup")
async def download_storage_backup():
    """Create a portable backup of persisted metadata; raw capture files are excluded by design."""
    database_path = Path(urllib.parse.unquote(settings.database_url.removeprefix("sqlite:///")))
    backup_dir = local_data_directory() / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / f"astracore-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
    with zipfile.ZipFile(backup_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if database_path.exists():
            archive.write(database_path, arcname="chao_kong.db")
        if application_preferences_path.exists():
            archive.write(application_preferences_path, arcname="application_preferences.json")
    return FileResponse(backup_path, media_type="application/zip", filename=backup_path.name)


# 用户偏好接口
@app.get("/api/v1/user/preferences")
async def get_user_preferences(user_id: str = "default"):
    """获取用户偏好设置"""
    try:
        preferences = data_access.get_user_preferences(user_id)
        
        return {
            "code": 200,
            "message": "success",
            "data": preferences,
            "timestamp": get_current_timestamp()
        }
        
    except Exception as e:
        logger.error(f"获取用户偏好失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"获取用户偏好失败: {str(e)}")


@app.put("/api/v1/user/preferences")
async def update_user_preferences(request: dict):
    """更新用户偏好设置"""
    try:
        user_id = request.get("user_id", "default")
        preferences = request.get("preferences", {})
        
        success = data_access.update_user_preferences(user_id, preferences)
        
        if success:
            return {
                "code": 200,
                "message": "用户偏好更新成功",
                "data": None,
                "timestamp": get_current_timestamp()
            }
        else:
            raise HTTPException(status_code=500, detail="更新用户偏好失败")
        
    except Exception as e:
        logger.error(f"更新用户偏好失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"更新用户偏好失败: {str(e)}")

# 本地知识库与模型状态接口。资料仅保存到本机 SQLite，新增/删除由当前会话令牌保护。
@app.get("/api/v1/knowledge/documents")
async def list_knowledge_documents():
    return {"code": 200, "message": "读取本地知识库成功", "data": data_access.list_knowledge_documents()}


@app.post("/api/v1/knowledge/documents")
async def create_knowledge_document(request: dict):
    title = str(request.get("title", "")).strip()
    content = str(request.get("content", "")).strip()
    raw_tags = request.get("tags", [])
    tags = raw_tags if isinstance(raw_tags, list) else [item.strip() for item in str(raw_tags).split(",") if item.strip()]
    if not title or not content:
        raise HTTPException(status_code=400, detail="知识资料需要标题和内容")
    if len(content) > 50000:
        raise HTTPException(status_code=400, detail="单条知识资料不能超过 50000 个字符")
    document = data_access.create_knowledge_document({"title": title, "content": content, "tags": tags[:20]})
    security_sandbox.audit_operation("knowledge_document", True, "已新增本地知识资料", {"document_id": document["document_id"]})
    return {"code": 200, "message": "已保存到本地知识库", "data": document}


@app.delete("/api/v1/knowledge/documents/{document_id}")
async def delete_knowledge_document(document_id: int):
    if not data_access.delete_knowledge_document(document_id):
        raise HTTPException(status_code=404, detail="知识资料不存在或已删除")
    security_sandbox.audit_operation("knowledge_document", True, "已删除本地知识资料", {"document_id": document_id})
    return {"code": 200, "message": "已从本地知识库删除"}


@app.get("/api/v1/ai/status")
async def get_ai_status():
    runtime = get_runtime_ai_settings()
    result = {"provider": runtime["provider"], "model": runtime["model"], "local_only": runtime["provider"] == "ollama", "available": False, "detail": "未检测"}
    if runtime["provider"] == "ollama":
        try:
            response = await asyncio.to_thread(requests.get, f"{runtime['ollama_base_url']}/api/tags", timeout=3)
            response.raise_for_status()
            models = [item.get("name") for item in response.json().get("models", [])]
            result.update({"available": runtime["model"] in models, "detail": "本地服务已连接" if runtime["model"] in models else "Ollama 已启动，但未找到所选模型", "installed_models": models})
        except requests.RequestException:
            result["detail"] = "无法连接本地 Ollama 服务"
    else:
        result.update({"available": bool(deepseek_client), "detail": "云端模型已配置" if deepseek_client else "未配置云端模型密钥"})
    return {"code": 200, "message": "读取模型状态成功", "data": result}


# 新增：系统设置接口（对接前端设置面板）
def get_default_application_settings() -> Dict[str, Any]:
    """返回设置页的完整默认值，避免首次打开时出现不完整或模拟数据。"""
    return {
        "appName": settings.app_name,
        "language": "zh-CN",
        "theme": "light",
        "notificationsEnabled": True,
        "soundEnabled": True,
        "emailNotifications": False,
        "aiProvider": "deepseek",
        "aiModel": settings.deepseek.model,
        "ollamaBaseUrl": "http://127.0.0.1:11434",
        "newsSearchMode": "domestic_browser",
        "domesticSearchEngine": "baidu",
        "maxTokens": settings.ai_config.max_tokens,
        "temperature": settings.ai_config.temperature,
        "autoSave": True,
        "backupInterval": 30,
        "logLevel": logging.getLevelName(logger.getEffectiveLevel()).lower(),
        "debugMode": settings.debug,
        "experimentalFeatures": False,
        "apiEndpoint": f"http://localhost:{settings.port}",
        "customConfig": "",
    }


def validate_and_apply_settings(raw_settings: Dict[str, Any]) -> tuple[Dict[str, Any], List[str], List[str]]:
    """校验可保存设置，并立即应用具备运行时实现的字段。"""
    allowed_themes = {"light", "dark", "auto"}
    allowed_languages = {"zh-CN", "en-US", "ja-JP"}
    allowed_levels = {"debug", "info", "warn", "error"}
    allowed_ai_providers = {"deepseek", "ollama"}
    allowed_news_modes = {"domestic_browser", "verified_rss"}
    allowed_domestic_engines = {"baidu", "sogou", "360"}
    saved = get_default_application_settings()
    saved.update({key: value for key, value in raw_settings.items() if key in saved})
    saved["appName"] = str(saved["appName"]).strip()[:80]
    if not saved["appName"]:
        raise ValueError("应用名称不能为空")
    if saved["theme"] not in allowed_themes or saved["language"] not in allowed_languages:
        raise ValueError("主题或语言设置无效")
    saved["aiProvider"] = str(saved.get("aiProvider", "deepseek")).lower()
    if saved["aiProvider"] not in allowed_ai_providers:
        raise ValueError("模型提供方无效")
    saved["newsSearchMode"] = str(saved.get("newsSearchMode", "domestic_browser"))
    saved["domesticSearchEngine"] = str(saved.get("domesticSearchEngine", "baidu")).lower()
    if saved["newsSearchMode"] not in allowed_news_modes or saved["domesticSearchEngine"] not in allowed_domestic_engines:
        raise ValueError("新闻搜索设置无效")
    saved["ollamaBaseUrl"] = str(saved.get("ollamaBaseUrl", "http://127.0.0.1:11434")).strip().rstrip("/")
    parsed_ollama = urllib.parse.urlparse(saved["ollamaBaseUrl"])
    if parsed_ollama.scheme not in {"http", "https"} or parsed_ollama.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("本地模型地址只能使用 localhost 或 127.0.0.1")
    saved["maxTokens"] = int(saved["maxTokens"])
    saved["temperature"] = float(saved["temperature"])
    if not 100 <= saved["maxTokens"] <= 4000:
        raise ValueError("最大 Token 数应在 100 到 4000 之间")
    if not 0 <= saved["temperature"] <= 2:
        raise ValueError("温度参数应在 0 到 2 之间")
    saved["logLevel"] = str(saved["logLevel"]).lower()
    if saved["logLevel"] not in allowed_levels:
        raise ValueError("日志级别无效")
    if saved.get("customConfig"):
        json.loads(str(saved["customConfig"]))

    # 下列字段会立刻影响当前后端的对话与日志行为。
    settings.app_name = saved["appName"]
    settings.ai_config.max_tokens = saved["maxTokens"]
    settings.ai_config.temperature = saved["temperature"]
    settings.debug = bool(saved["debugMode"])
    if saved["aiModel"]:
        settings.deepseek.model = str(saved["aiModel"]).strip()
        if deepseek_client:
            deepseek_client.model = settings.deepseek.model
    level_map = {"debug": logging.DEBUG, "info": logging.INFO, "warn": logging.WARNING, "error": logging.ERROR}
    logging.getLogger().setLevel(level_map[saved["logLevel"]])
    logger.setLevel(level_map[saved["logLevel"]])
    applied = ["应用名称", "AI 提供方", "AI 模型", "新闻搜索方式", "最大 Token 数", "温度参数", "日志级别", "调试模式"]
    preferences_only = ["主题", "语言", "通知与声音偏好", "自动保存与备份偏好", "实验性功能偏好"]
    return saved, applied, preferences_only


@app.get("/api/v1/settings")
async def get_settings(setting_id: str = "default"):
    """获取系统设置"""
    try:
        settings_data = get_default_application_settings()
        settings_data.update(data_access.get_settings(setting_id))
        return {
            "code": 200,
            "message": "获取设置成功",
            "data": settings_data,
            "timestamp": get_current_timestamp()
        }
    except Exception as e:
        logger.error(f"获取设置失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"获取设置失败: {str(e)}")

@app.post("/api/v1/settings")
async def save_settings(request: dict, setting_id: str = "default"):
    """保存设置并立即应用当前后端支持的运行时配置。"""
    try:
        settings_data, applied, preferences_only = validate_and_apply_settings(request)
        success = data_access.save_settings(setting_id, settings_data)
        if success:
            return {
                "code": 200,
                "message": "设置已真实保存；支持的运行时配置已立即生效",
                "data": {"settings": settings_data, "applied": applied, "preferences_only": preferences_only},
                "timestamp": get_current_timestamp()
            }
        else:
            raise HTTPException(status_code=500, detail="保存设置失败")
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail=f"设置无效：{exc}")
    except Exception as e:
        logger.error(f"保存设置失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"保存设置失败: {str(e)}")

# ========== 核心新增：自动化任务相关接口 ==========
@app.get("/api/v1/automation/tasks")
async def get_automation_tasks():
    """获取所有自动化任务"""
    try:
        tasks = data_access.get_automation_tasks()
        return {
            "code": 200,
            "message": "获取自动化任务成功",
            "data": tasks,
            "timestamp": get_current_timestamp()
        }
    except Exception as e:
        logger.error(f"获取自动化任务失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"获取自动化任务失败: {str(e)}")


@app.get("/api/v1/automation/running")
async def get_running_automations():
    """Compatibility endpoint used by the dashboard."""
    tasks = [task for task in data_access.get_automation_tasks() if task["status"] == "running"]
    for task in tasks:
        control = active_automation_controls.get(task["task_id"], {})
        total = control.get("total_steps", len(task.get("actions", [])))
        current = control.get("current_step", 0)
        task.update({
            "id": task["task_id"], "name": task["task_name"],
            "state": control.get("state", "running"), "current_step": current, "total_steps": total,
            "current_action": control.get("step_label", "执行中"),
            "progress": round((current / total) * 100) if total else 0,
            "startTime": control.get("started_at", task.get("created_at")),
        })
    return {
        "code": 200,
        "message": "success",
        "data": [{
            "id": task["task_id"],
            "task_id": task["task_id"],
            "type": task["actions"][0].get("type", "automation") if task["actions"] else "automation",
            "name": task["task_name"],
            "progress": task.get("progress", 0),
            "state": task.get("state", "running"),
            "current_step": task.get("current_step", 0),
            "total_steps": task.get("total_steps", len(task.get("actions", []))),
            "current_action": task.get("current_action", "执行中"),
            "startTime": task.get("startTime") or task["updated_at"],
        } for task in tasks],
    }


@app.get("/api/v1/automation/status/{task_id}")
async def get_automation_status(task_id: int):
    """Read workflow progress without mutating the persisted task state."""
    task = data_access.get_automation_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    actions = task.get("actions") or []
    control = active_automation_controls.get(task_id)
    total = int((control or {}).get("total_steps") or len(actions))
    current = int((control or {}).get("current_step") or (total if task.get("status") == "completed" else 0))
    status = task.get("status") or "pending"
    history = data_access.get_automation_history(task_id)
    latest_history = history[0] if history else None
    if status == "completed":
        progress = 100
    else:
        progress = round((current / total) * 100) if total else 0
    return {
        "code": 200,
        "message": "任务状态读取成功",
        "data": {
            "task_id": task_id,
            "type": "automation_workflow",
            "name": task.get("task_name") or f"自动化任务 #{task_id}",
            "status": status,
            "state": (control or {}).get("state", status),
            "progress": progress,
            "current_step": current,
            "total_steps": total,
            "current_action": (control or {}).get("step_label", "任务已结束" if status in {"completed", "failed", "stopped"} else "等待执行"),
            "actions": [str(action.get("type") or "automation") for action in actions],
            "message": (latest_history or {}).get("message") or ("任务执行完成" if status == "completed" else "任务执行中"),
            "error": (latest_history or {}).get("message") if status == "failed" else None,
            "started_at": (control or {}).get("started_at") or task.get("created_at"),
            "finished_at": (latest_history or {}).get("created_at") if status in {"completed", "failed", "stopped"} else None,
        },
        "timestamp": get_current_timestamp(),
    }

@app.get("/api/v1/automation/tasks/{task_id}")
async def get_automation_task(task_id: int):
    """获取单个自动化任务"""
    try:
        task = data_access.get_automation_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        data_access.update_automation_task(task_id, {"status": "running"})
        return {
            "code": 200,
            "message": "获取自动化任务成功",
            "data": task,
            "timestamp": get_current_timestamp()
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"获取自动化任务失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"获取自动化任务失败: {str(e)}")

@app.post("/api/v1/automation/tasks")
async def create_automation_task(task: AutomationTask):
    """创建自动化任务"""
    try:
        task_data = task.dict()
        new_task = data_access.create_automation_task(task_data)
        return {
            "code": 200,
            "message": "创建自动化任务成功",
            "data": new_task,
            "timestamp": get_current_timestamp()
        }
    except Exception as e:
        logger.error(f"创建自动化任务失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"创建自动化任务失败: {str(e)}")

@app.put("/api/v1/automation/tasks/{task_id}")
async def update_automation_task(task_id: int, task: AutomationTask):
    """更新自动化任务"""
    try:
        task_data = task.dict()
        success = data_access.update_automation_task(task_id, task_data)
        if not success:
            raise HTTPException(status_code=404, detail="任务不存在")
        return {
            "code": 200,
            "message": "更新自动化任务成功",
            "data": None,
            "timestamp": get_current_timestamp()
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"更新自动化任务失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"更新自动化任务失败: {str(e)}")

@app.delete("/api/v1/automation/tasks/{task_id}")
async def delete_automation_task(task_id: int):
    """删除自动化任务"""
    try:
        success = data_access.delete_automation_task(task_id)
        if not success:
            raise HTTPException(status_code=404, detail="任务不存在")
        return {
            "code": 200,
            "message": "删除自动化任务成功",
            "data": None,
            "timestamp": get_current_timestamp()
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"删除自动化任务失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"删除自动化任务失败: {str(e)}")

@app.post("/api/v1/automation/plans/prepare")
async def prepare_automation_plan(request: AutomationPlanPrepareRequest):
    """校验多步骤计划并返回确认令牌，不在此接口执行任何本机操作。"""
    try:
        task_name = request.name.strip()
        if not task_name or len(task_name) > 200:
            raise ValueError("任务名称应为 1 至 200 个字符")
        actions = validate_automation_plan(request.actions)
        token = secrets.token_urlsafe(24)
        pending_automation_plans[token] = {
            "session_id": request.session_id,
            "task_name": task_name,
            "actions": actions,
            "created_at": time.time(),
        }
        return {
            "code": 200,
            "message": "计划已校验，请确认后执行",
            "data": {"confirmation_token": token, "task_name": task_name, "actions": actions},
            "timestamp": get_current_timestamp(),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/v1/automation/skills")
async def get_automation_skills():
    """List declarative, auditable skills without exposing implementation internals."""
    return {"code": 200, "message": "已读取自动化技能目录", "data": list_skills()}


@app.get("/api/v1/automation/workflows/templates")
async def get_workflow_templates():
    """List workflow templates that the UI or AI may propose to the user."""
    return {"code": 200, "message": "已读取工作流模板", "data": list_workflow_templates()}


@app.post("/api/v1/automation/workflows/prepare")
async def prepare_skill_workflow(request: SkillWorkflowPrepareRequest):
    """Compile a named workflow template, then use the existing confirmation gate."""
    try:
        actions = compile_supported_workflow(request.template_id, request.inputs)
        # File workflow steps carry the browser session only after server-side
        # compilation. The client cannot turn an arbitrary path into a plan.
        for action in actions:
            if action.get("type") == "create_folder":
                action["session_id"] = request.session_id
        template = next((item for item in list_workflow_templates() if item["template_id"] == request.template_id), None)
        task_name = (request.name or (template or {}).get("title") or "受控工作流").strip()
        prepared = AutomationPlanPrepareRequest(session_id=request.session_id, name=task_name, actions=actions)
        response = await prepare_automation_plan(prepared)
        response["data"]["template_id"] = request.template_id
        response["data"]["skill_ids"] = (template or {}).get("skill_ids", [])
        security_sandbox.audit_operation("skill_workflow_prepare", True, f"已生成工作流计划：{task_name}", {"template_id": request.template_id, "skill_ids": response["data"]["skill_ids"]})
        return response
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


async def run_confirmed_plan_in_background(task: Dict[str, Any], plan: Dict[str, Any]) -> None:
    """Persist the final evidence for a plan that was started by the user."""
    try:
        overall_status, step_results, elapsed = await execute_confirmed_plan(task["task_id"], plan["actions"])
        summary = "；".join(
            f"第{item['step']}步{'完成' if item['status'] == 'success' else '失败'}：{item['message']}"
            for item in step_results
        )
        task_status = "completed" if overall_status == "success" else "stopped" if overall_status == "stopped" else "failed"
        data_access.update_automation_task(task["task_id"], {"status": task_status})
        data_access.save_automation_history(task["task_id"], {"status": overall_status, "message": summary, "execution_time": elapsed})
        security_sandbox.audit_operation(
            "automation_plan_execute", overall_status == "success",
            f"执行多步骤任务：{plan['task_name']}，完成 {len(step_results)}/{len(plan['actions'])} 步",
        )
    except Exception as exc:
        logger.exception("后台多步骤任务异常")
        data_access.update_automation_task(task["task_id"], {"status": "failed"})
        data_access.save_automation_history(task["task_id"], {"status": "failed", "message": f"任务执行异常：{exc}", "execution_time": 0})
    finally:
        active_automation_controls.pop(task["task_id"], None)


@app.post("/api/v1/automation/plans/confirm")
async def confirm_automation_plan(request: AutomationPlanConfirmRequest):
    """Start a confirmed plan in the background so the user can pause or cancel it."""
    plan = pending_automation_plans.pop(request.confirmation_token, None)
    if not plan or plan["session_id"] != request.session_id:
        raise HTTPException(status_code=404, detail="确认计划不存在、已失效或不属于当前会话")
    if time.time() - plan["created_at"] > 300:
        raise HTTPException(status_code=410, detail="确认计划已超过 5 分钟有效期，请重新创建")
    task = data_access.create_automation_task({"task_name": plan["task_name"], "actions": plan["actions"], "status": "running"})
    active_automation_controls[task["task_id"]] = {"state": "running", "current_step": 0, "total_steps": len(plan["actions"]), "step_label": "准备执行", "pause_requested": False, "cancel_requested": False, "started_at": get_current_timestamp()}
    asyncio.create_task(run_confirmed_plan_in_background(task, plan))
    return {
        "code": 200,
        "message": "多步骤任务已启动，可在运行中任务里暂停、继续或取消",
        "data": {"task_id": task["task_id"], "status": "running", "total_steps": len(plan["actions"])},
        "timestamp": get_current_timestamp(),
    }


@app.post("/api/v1/automation/runner")
async def run_automation_task(request: TaskRunRequest):
    """运行自动化任务（核心接口）"""
    try:
        task_id = request.task_id
        session_id = request.session_id
        
        # 获取任务
        task = data_access.get_automation_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        
        start_time = time.time()
        execution_result = {
            "status": "success",
            "message": "任务执行成功",
            "execution_time": 0
        }
        
        # 执行任务中的操作
        try:
            for action in task.get("actions", []):
                action_type = action.get("type")
                if action_type == "launch_app":
                    app_name = action.get("app_name")
                    if not security_sandbox.check_application_safety(app_name):
                        execution_result["status"] = "failed"
                        execution_result["message"] = f"应用程序不在白名单中: {app_name}"
                        break
                    # 启动应用
                    result = windows_automation.launch_app(app_name, [])
                    if result["status"] != "running":
                        execution_result["status"] = "failed"
                        execution_result["message"] = f"启动应用失败: {result.get('error')}"
                        break
                elif action_type == "kill_app":
                    # 关闭应用（先找进程ID）
                    app_name = action.get("app_name")
                    processes = windows_automation.automation.list_processes()
                    target_pid = None
                    
                    for proc in processes:
                        if proc.get("name") and app_name in proc.get("name").lower():
                            target_pid = proc.get("pid")
                            break
                    
                    if target_pid:
                        result = windows_automation.kill_app(target_pid)
                        if result["status"] != "success":
                            execution_result["status"] = "failed"
                            execution_result["message"] = f"终止应用失败: {result.get('error')}"
                            break
                    else:
                        execution_result["status"] = "failed"
                        execution_result["message"] = f"未找到运行的应用进程: {app_name}"
                        break
                elif action_type == "execute_command":
                    command = action.get("command")
                    timeout = action.get("timeout", 30)
                    if not security_sandbox.check_command_safety(command):
                        execution_result["status"] = "failed"
                        execution_result["message"] = "命令不在白名单中或包含不安全的 shell 语法"
                        break
                    result = windows_automation.execute_command(command, timeout)
                    if result.exit_code != 0:
                        execution_result["status"] = "failed"
                        execution_result["message"] = f"执行命令失败: {result.stderr}"
                        break
        
        except Exception as e:
            execution_result["status"] = "failed"
            execution_result["message"] = f"任务执行异常: {str(e)}"
        
        # 计算执行时间
        execution_result["execution_time"] = time.time() - start_time
        
        # 保存执行历史
        data_access.save_automation_history(task_id, execution_result)
        data_access.update_automation_task(task_id, {"status": "completed" if execution_result["status"] == "success" else "failed"})
        security_sandbox.audit_operation(
            "automation_runner",
            execution_result["status"] == "success",
            f"自动化任务执行{'完成' if execution_result['status'] == 'success' else '失败'}：{task.get('task_name')}",
            {"task_id": task_id, "execution_time": round(execution_result["execution_time"], 3)},
        )
        
        return {
            "code": 200 if execution_result["status"] == "success" else 500,
            "message": execution_result["message"],
            "data": {
                "task_id": task_id,
                "task_name": task.get("task_name"),
                "execution_result": execution_result,
                "execution_time": execution_result["execution_time"]
            },
            "timestamp": get_current_timestamp()
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"运行自动化任务失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"运行自动化任务失败: {str(e)}")


@app.post("/api/v1/automation/retry/{task_id}")
async def retry_automation_task(task_id: int, request: dict):
    """Retry a persisted task only after an explicit user click from this session."""
    session_id = str(request.get("session_id", "")).strip()
    if not session_id:
        raise HTTPException(status_code=400, detail="会话无效，无法重试任务")
    task = data_access.get_automation_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.get("status") == "running":
        raise HTTPException(status_code=409, detail="任务仍在运行，不能重复启动")
    actions = task.get("actions", [])
    workflow_types = {"launch_app", "gui_focus", "gui_click", "gui_type", "wait"}
    if actions and all(action.get("type") in workflow_types for action in actions):
        data_access.update_automation_task(task_id, {"status": "running"})
        active_automation_controls[task_id] = {"state": "running", "current_step": 0, "total_steps": len(actions), "step_label": "重新执行", "pause_requested": False, "cancel_requested": False, "started_at": get_current_timestamp()}
        asyncio.create_task(run_confirmed_plan_in_background(task, {"task_name": task["task_name"], "actions": actions}))
        return {"code": 200, "message": "已重新启动任务，可在运行中任务中查看进度", "data": {"task_id": task_id, "status": "running"}}
    return await run_automation_task(TaskRunRequest(task_id=task_id, session_id=session_id))


@app.post("/api/v1/automation/execute")
async def execute_dashboard_automation(request: DashboardAutomationRequest):
    """Create and run a dashboard task through the same persistent task pipeline."""
    try:
        parameters = {}
        if request.parameters:
            import json
            parameters = json.loads(request.parameters)
            if not isinstance(parameters, dict):
                raise ValueError("参数必须是 JSON 对象")

        if request.type == "application":
            requested_app = str(parameters.get("app_name", request.name)).strip().lower()
            application_aliases = {
                "记事本": "notepad", "notepad.exe": "notepad", "计算器": "calc",
                "画图": "paint", "谷歌浏览器": "chrome", "google chrome": "chrome",
                "浏览器": "chrome", "微软浏览器": "edge", "word": "word",
                "excel": "excel", "ppt": "ppt", "qq": "qq", "腾讯qq": "qq",
                "微信": "wechat", "网易云音乐": "cloudmusic", "火绒": "huorong",
            }
            app_name = application_aliases.get(requested_app, requested_app)
            action = {"type": "launch_app", "app_name": app_name}
        elif request.type == "command":
            action = {"type": "execute_command", "command": parameters.get("command", request.name)}
        else:
            raise HTTPException(status_code=400, detail="该自动化类型尚不支持执行")

        task = data_access.create_automation_task({
            "task_name": request.name,
            "actions": [action],
            "status": "running",
        })
        return await run_automation_task(TaskRunRequest(task_id=task["task_id"]))
    except HTTPException:
        raise
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"任务参数无效: {exc}")


@app.post("/api/v1/automation/stop/{task_id}")
async def stop_dashboard_automation(task_id: int):
    """Cancel a workflow at the next safe step, or stop an idle task record."""
    control = active_automation_controls.get(task_id)
    if control:
        control["cancel_requested"] = True
        control["pause_requested"] = False
        control["state"] = "cancelling"
        return {"code": 200, "message": "已请求取消任务；当前步骤结束后将停止", "data": {"task_id": task_id, "pending": True}}
    if not data_access.update_automation_task(task_id, {"status": "stopped"}):
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"code": 200, "message": "任务已停止", "data": {"task_id": task_id}}


@app.post("/api/v1/automation/pause/{task_id}")
async def pause_automation_task(task_id: int):
    control = active_automation_controls.get(task_id)
    if not control:
        raise HTTPException(status_code=409, detail="任务不在可暂停的运行状态")
    control["pause_requested"] = True
    return {"code": 200, "message": "已请求暂停；当前步骤结束后将暂停", "data": {"task_id": task_id}}


@app.post("/api/v1/automation/resume/{task_id}")
async def resume_automation_task(task_id: int):
    control = active_automation_controls.get(task_id)
    if not control:
        raise HTTPException(status_code=409, detail="任务不在可恢复的运行状态")
    control["pause_requested"] = False
    control["state"] = "running"
    return {"code": 200, "message": "任务已继续执行", "data": {"task_id": task_id}}

@app.get("/api/v1/automation/history")
async def get_automation_history(task_id: int = None):
    """获取自动化任务执行历史"""
    try:
        history = data_access.get_automation_history(task_id)
        return {
            "code": 200,
            "message": "获取任务执行历史成功",
            "data": history,
            "timestamp": get_current_timestamp()
        }
    except Exception as e:
        logger.error(f"获取任务执行历史失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"获取任务执行历史失败: {str(e)}")

@app.get("/api/v1/automation/today_count")
async def get_today_execution_count():
    """获取今日任务执行次数"""
    try:
        count = data_access.get_today_execution_count()
        return {
            "code": 200,
            "message": "获取今日执行次数成功",
            "data": {
                "today_count": count
            },
            "timestamp": get_current_timestamp()
        }
    except Exception as e:
        logger.error(f"获取今日执行次数失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"获取今日执行次数失败: {str(e)}")

# 挂载静态文件
if os.path.exists("static"):
    app.mount("/static", StaticFiles(directory="static"), name="static")


if __name__ == "__main__":
    # 开发时可热重载；PyInstaller 冻结版必须关闭热重载，
    # 否则 Uvicorn 会重复派生子进程，桌面端无法等到健康检查成功。
    is_frozen = bool(getattr(sys, "frozen", False))
    uvicorn.run(
        app if is_frozen else "main:app",
        host=settings.host,
        port=settings.port,
        reload=bool(settings.debug) and not is_frozen,
        log_level="info"
    )
