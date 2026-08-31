"""Explicit GUI and local music confirmation endpoints."""

import asyncio
import time
from typing import Any, Callable, Dict

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from runtime.permissions import pending_gui_actions, pending_music_results, pending_music_searches


class GuiPermissionRequest(BaseModel):
    session_id: str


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


def create_interaction_router(
    *,
    security_sandbox_provider: Callable[[], Any],
    execute_confirmed_gui_action: Callable[[Dict[str, Any]], Dict[str, Any]],
    record_file_automation: Callable[..., None],
    search_netease_music: Callable[[str], Any],
    play_netease_candidate: Callable[[str], Any],
    record_music_automation: Callable[..., None],
    logger: Any,
) -> APIRouter:
    router = APIRouter()
    security_sandbox = _ProviderProxy(security_sandbox_provider)

    @router.post("/api/v1/permissions/gui/allow_once")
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


    @router.post("/api/v1/music/netease/search/confirm")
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


    @router.post("/api/v1/music/netease/play")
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



    return router
