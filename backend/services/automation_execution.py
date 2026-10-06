"""已确认自动化计划的验证与执行服务。

计划只允许组合受控动作，不接受任意脚本、密码或坐标点击；准备与执行分离，
确保前端确认的是规范化后的精确计划，而不是模型后来重新生成的内容。
"""

from runtime.execution_policy import deny_legacy_action
import asyncio
from pathlib import Path
from types import SimpleNamespace
import time
from typing import Any, Callable, Dict, List

from fastapi import HTTPException

from runtime.permissions import active_automation_controls
from services.automation_skills import normalize_application_name


class _ProviderProxy:
    def __init__(self, provider: Callable[[], Any]):
        self._provider = provider

    def __bool__(self) -> bool:
        return self._provider() is not None

    def __getattr__(self, name: str) -> Any:
        target = self._provider()
        if target is None:
            raise RuntimeError("服务尚未初始化")
        return getattr(target, name)


def create_automation_execution_services(
    *,
    windows_automation_provider: Callable[[], Any],
    security_sandbox_provider: Callable[[], Any],
    file_policy: Any,
    resolve_persistently_allowed_application: Callable[[str], str],
    execute_confirmed_gui_action: Callable[[Dict[str, str]], Dict[str, Any]],
) -> SimpleNamespace:
    """装配计划校验与执行函数，并显式注入授权和应用解析依赖。"""

    windows_automation = _ProviderProxy(windows_automation_provider)
    security_sandbox = _ProviderProxy(security_sandbox_provider)
    get_authorized_file_target = file_policy.authorized_target
    _is_within = file_policy.is_within
    is_protected_system_path = file_policy.is_protected_system_path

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


    @deny_legacy_action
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


    @deny_legacy_action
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



    return SimpleNamespace(
        validate_automation_plan=validate_automation_plan,
        execute_planned_action=execute_planned_action,
        execute_confirmed_plan=execute_confirmed_plan,
    )
