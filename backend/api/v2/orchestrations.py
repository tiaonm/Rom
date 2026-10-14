"""最小可信编排 HTTP 接口。

接口只接受两个固定模板。推进接口不会执行工具；它最多把授权后的调用交给独立
Worker 队列。批准接口代表用户动作，并在服务端立即消费一次性 nonce。
"""

from __future__ import annotations

import hashlib
import psutil
from typing import Any, Callable, Optional

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from api.v2.tasks import _raise_task_error
from domain.task_kernel import new_uuid7
from infrastructure.orchestration_store import OrchestrationNotFoundError
from services.trusted_task_orchestrator import TrustedTaskOrchestrator


class OrchestrationStartRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=10_000)
    template_id: str = Field(pattern=r"^(application\.launch|file\.organize|project\.inspect|materials\.digest|capability\.sequence)$")
    intent: dict[str, Any]
    max_runtime_seconds: int = Field(default=600, ge=30, le=3600)


class OrchestrationApprovalRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)
    expected_approval_id: Optional[str] = Field(default=None, max_length=64)


class TaskAcceptanceRequest(BaseModel):
    """验收只确认结果符合契约，不授予任何工具执行权限。"""

    expected_task_version: int = Field(ge=1)


class SequenceDraftRequest(BaseModel):
    goal: str = Field(max_length=2000)


class TaskOrchestrationRequest(BaseModel):
    """现有任务入口不接收 goal，防止执行页面静默替换已确认目标。"""

    expected_version: int = Field(ge=1)
    template_id: str = Field(pattern=r"^(application\.launch|file\.organize|project\.inspect|materials\.digest|capability\.sequence)$")
    intent: dict[str, Any]
    max_runtime_seconds: int = Field(default=600, ge=30, le=3600)


def create_orchestration_router(
    *, service_provider: Callable[[], Optional[TrustedTaskOrchestrator]],
    runtime_provider: Optional[Callable[[], dict]] = None,
) -> APIRouter:
    # SQLite commits and process inspection are blocking; FastAPI dispatches
    # sync endpoints to its worker pool so a busy writer cannot freeze HTTP.
    router = APIRouter(tags=["orchestration-v2"])

    @router.post('/api/v2/capability-plans/draft')
    def draft_capability_plan(request: SequenceDraftRequest):
        from services.capability_plan import draft_sequence
        return {'data': draft_sequence(request.goal)}

    def require_service() -> TrustedTaskOrchestrator:
        service = service_provider()
        if service is None:
            raise HTTPException(status_code=503, detail="可信编排服务尚未初始化")
        return service

    def context(local_session: str, correlation_id: Optional[str]) -> tuple[str, str]:
        # Middleware 先验证当前会话。会话会在重启后轮换，不能用作持久审批主体。
        # 当前仅支持单机单用户：以运行后端的 OS 账户标识本地所有者；不声称多租户授权。
        # 只存摘要，后台推进仍记录 system actor，不冒充用户执行 approve。
        principal = psutil.Process().username().casefold()
        actor_id = f"local-ui:owner:{hashlib.sha256(principal.encode('utf-8')).hexdigest()[:32]}"
        correlation = (correlation_id or "").strip()
        if len(correlation) > 64:
            raise HTTPException(status_code=400, detail="关联 ID 不能超过 64 个字符")
        return actor_id, correlation or new_uuid7()

    @router.post("/api/v2/orchestrations")
    def start_orchestration(
        request: OrchestrationStartRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        actor_id, correlation = context(local_session, correlation_id)
        try:
            result = require_service().start(
                goal=request.goal, template_id=request.template_id, intent=request.intent,
                max_runtime_seconds=request.max_runtime_seconds,
                idempotency_key=idempotency_key, correlation_id=correlation, actor_id=actor_id,
            )
        except Exception as exc:
            _raise_task_error(exc)
        return {"code": 201, "message": "可信编排已创建并推进", "data": result}

    @router.post("/api/v2/tasks/{task_id}/orchestration")
    def configure_task_orchestration(
        task_id: str,
        request: TaskOrchestrationRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        actor_id, correlation = context(local_session, correlation_id)
        try:
            result = require_service().start_for_task(
                task_id, **request.model_dump(), idempotency_key=idempotency_key,
                correlation_id=correlation, actor_id=actor_id,
            )
        except Exception as exc:
            _raise_task_error(exc)
        return {"code": 201, "message": "当前任务已配置可信执行计划", "data": result}

    @router.get("/api/v2/tasks/{task_id}/orchestration")
    def get_orchestration(task_id: str):
        try:
            result = require_service().snapshot(task_id)
            if runtime_provider:
                result["runtime"] = runtime_provider()
        except OrchestrationNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            _raise_task_error(exc)
        return {"code": 200, "message": "可信编排读取成功", "data": result}

    @router.get("/api/v2/tasks/{task_id}/evidence")
    def get_task_evidence(task_id: str):
        try:
            result = require_service().evidence(task_id)
        except Exception as exc:
            _raise_task_error(exc)
        return {"code": 200, "message": "任务验收证据读取成功", "data": result}

    @router.post("/api/v2/tasks/{task_id}/acceptance")
    def accept_task_result(
        task_id: str,
        request: TaskAcceptanceRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        actor_id, correlation = context(local_session, correlation_id)
        try:
            result = require_service().accept(
                task_id, expected_task_version=request.expected_task_version,
                idempotency_key=idempotency_key, correlation_id=correlation,
                actor_id=actor_id,
            )
        except Exception as exc:
            _raise_task_error(exc)
        return {"code": 200, "message": "任务结果已按契约验收", "data": result}

    @router.post("/api/v2/tasks/{task_id}/orchestration/advance")
    def advance_orchestration(
        task_id: str,
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        actor_id, correlation = context(local_session, correlation_id)
        try:
            result = require_service().advance(task_id, correlation_id=correlation, actor_id=actor_id)
        except Exception as exc:
            _raise_task_error(exc)
        return {"code": 200, "message": "可信编排已推进到下一安全边界", "data": result}

    @router.post("/api/v2/tasks/{task_id}/orchestration/approve")
    def approve_orchestration(
        task_id: str,
        request: OrchestrationApprovalRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        actor_id, correlation = context(local_session, correlation_id)
        try:
            result = require_service().approve(
                task_id, reason=request.reason, idempotency_key=idempotency_key,
                correlation_id=correlation, actor_id=actor_id,
                expected_approval_id=request.expected_approval_id,
            )
        except Exception as exc:
            _raise_task_error(exc)
        return {"code": 200, "message": "精确审批已消费，执行调用已入队", "data": result}

    @router.post("/api/v2/tasks/{task_id}/orchestration/deny")
    def deny_orchestration(
        task_id: str,
        request: OrchestrationApprovalRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        """拒绝是与批准对等的用户决策，并显式收束未执行任务。"""

        actor_id, correlation = context(local_session, correlation_id)
        try:
            result = require_service().deny(
                task_id, reason=request.reason, idempotency_key=idempotency_key,
                correlation_id=correlation, actor_id=actor_id,
                expected_approval_id=request.expected_approval_id,
            )
        except Exception as exc:
            _raise_task_error(exc)
        return {"code": 200, "message": "本次精确审批已拒绝，任务已取消", "data": result}

    return router
