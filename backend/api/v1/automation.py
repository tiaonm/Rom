"""Automation task, plan, workflow, and execution HTTP API."""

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
    router = APIRouter()
    data_access = _ProviderProxy(data_access_provider)
    windows_automation = _ProviderProxy(windows_automation_provider)
    security_sandbox = _ProviderProxy(security_sandbox_provider)
    get_current_timestamp = timestamp_provider

    @router.get("/api/v1/automation/tasks")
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


    @router.get("/api/v1/automation/running")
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


    @router.get("/api/v1/automation/status/{task_id}")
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

    @router.get("/api/v1/automation/tasks/{task_id}")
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

    @router.post("/api/v1/automation/tasks")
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

    @router.put("/api/v1/automation/tasks/{task_id}")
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

    @router.delete("/api/v1/automation/tasks/{task_id}")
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

    @router.post("/api/v1/automation/plans/prepare")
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


    @router.get("/api/v1/automation/skills")
    async def get_automation_skills():
        """List declarative, auditable skills without exposing implementation internals."""
        return {"code": 200, "message": "已读取自动化技能目录", "data": list_skills()}


    @router.get("/api/v1/automation/workflows/templates")
    async def get_workflow_templates():
        """List workflow templates that the UI or AI may propose to the user."""
        return {"code": 200, "message": "已读取工作流模板", "data": list_workflow_templates()}


    @router.post("/api/v1/automation/workflows/prepare")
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


    @router.post("/api/v1/automation/plans/confirm")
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


    @router.post("/api/v1/automation/runner")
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


    @router.post("/api/v1/automation/retry/{task_id}")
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


    @router.post("/api/v1/automation/execute")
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


    @router.post("/api/v1/automation/stop/{task_id}")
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


    @router.post("/api/v1/automation/pause/{task_id}")
    async def pause_automation_task(task_id: int):
        control = active_automation_controls.get(task_id)
        if not control:
            raise HTTPException(status_code=409, detail="任务不在可暂停的运行状态")
        control["pause_requested"] = True
        return {"code": 200, "message": "已请求暂停；当前步骤结束后将暂停", "data": {"task_id": task_id}}


    @router.post("/api/v1/automation/resume/{task_id}")
    async def resume_automation_task(task_id: int):
        control = active_automation_controls.get(task_id)
        if not control:
            raise HTTPException(status_code=409, detail="任务不在可恢复的运行状态")
        control["pause_requested"] = False
        control["state"] = "running"
        return {"code": 200, "message": "任务已继续执行", "data": {"task_id": task_id}}

    @router.get("/api/v1/automation/history")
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

    @router.get("/api/v1/automation/today_count")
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
