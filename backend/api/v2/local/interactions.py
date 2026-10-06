"""GUI 与本地音乐操作的一次性确认接口。

待执行计划保存在短期会话状态中；确认接口消费后立即移除，避免重复执行。
具体界面操作由 interaction_service 完成，路由负责授权消费和响应转换。
"""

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
    """创建交互确认路由，连接一次性授权状态与具体 GUI/音乐服务。"""

    router = APIRouter()
    security_sandbox = _ProviderProxy(security_sandbox_provider)








    return router
