"""自动化任务、计划、工作流和执行接口。

路由保留旧版任务管理契约；计划规范化和真实执行委托给服务层。前端提交的
动作不能跳过准备与确认阶段，也不能通过该接口执行任意脚本。
"""

import asyncio
import json
import secrets
import time
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from runtime.permissions import active_automation_controls, pending_automation_plans
from services.automation_skills import compile_supported_workflow, list_skills, list_workflow_templates


class AutomationPlanPrepareRequest(BaseModel):
    session_id: str
    name: str
    actions: List[Dict[str, Any]]


class AutomationPlanConfirmRequest(BaseModel):
    session_id: str
    confirmation_token: str


class SkillWorkflowPrepareRequest(BaseModel):
    session_id: str
    template_id: str
    name: Optional[str] = None
    inputs: Dict[str, Any] = {}


class AutomationTask(BaseModel):
    task_name: str
    actions: List[Dict]
    cron: str = "* * * * *"
    status: str = "pending"


class TaskRunRequest(BaseModel):
    task_id: int
    session_id: str = "default"


class DashboardAutomationRequest(BaseModel):
    type: str
    name: str
    parameters: Optional[str] = None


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


def create_automation_router(
    *,
    data_access_provider: Callable[[], Any],
    windows_automation_provider: Callable[[], Any],
    security_sandbox_provider: Callable[[], Any],
    validate_automation_plan: Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]],
    execute_confirmed_plan: Callable[[int, List[Dict[str, Any]]], Any],
    timestamp_provider: Callable[[], str],
    logger: Any,
) -> APIRouter:
    """创建旧版自动化路由，并显式注入计划验证及确认执行能力。"""

    router = APIRouter()
    data_access = _ProviderProxy(data_access_provider)
    windows_automation = _ProviderProxy(windows_automation_provider)
    security_sandbox = _ProviderProxy(security_sandbox_provider)
    get_current_timestamp = timestamp_provider

    @router.get("/api/v2/automation/tasks")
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


    @router.get("/api/v2/automation/running")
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


    @router.get("/api/v2/automation/status/{task_id}")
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

    @router.get("/api/v2/automation/tasks/{task_id}")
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






    @router.get("/api/v2/automation/skills")
    async def get_automation_skills():
        """List declarative, auditable skills without exposing implementation internals."""
        return {"code": 200, "message": "已读取自动化技能目录", "data": list_skills()}


    @router.get("/api/v2/automation/workflows/templates")
    async def get_workflow_templates():
        """List workflow templates that the UI or AI may propose to the user."""
        return {"code": 200, "message": "已读取工作流模板", "data": list_workflow_templates()}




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










    @router.post("/api/v2/automation/stop/{task_id}")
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


    @router.post("/api/v2/automation/pause/{task_id}")
    async def pause_automation_task(task_id: int):
        control = active_automation_controls.get(task_id)
        if not control:
            raise HTTPException(status_code=409, detail="任务不在可暂停的运行状态")
        control["pause_requested"] = True
        return {"code": 200, "message": "已请求暂停；当前步骤结束后将暂停", "data": {"task_id": task_id}}



    @router.get("/api/v2/automation/history")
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

    @router.get("/api/v2/automation/today_count")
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


    return router
