"""持久化任务的最小 V2 HTTP 接口。

路由只负责 DTO、请求头和错误映射；任务状态机与事件事务由
``TaskApplicationService`` 统一编排。查询接口不会返回可删除的目标正文。
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from typing import Any, Callable, NoReturn, Optional

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

from domain.task_kernel import Approval, DomainInvariantError, RiskLevel, Step, Task, ToolCall
from infrastructure.task_event_store import (
    ApprovalNotFoundError,
    IdempotencyConflict,
    ProjectionVersionConflict,
    StoredTaskEvent,
    TaskNotFoundError,
    TaskStoreError,
    ToolCallNotFoundError,
)
from services.task_application_service import (
    PlanStepInput,
    TaskApplicationService,
    ToolCallProposalInput,
)


class TaskCreateRequest(BaseModel):
    """创建任务时允许客户端声明的有限字段。"""

    goal: str = Field(min_length=1, max_length=10_000)
    deadline_at: Optional[datetime] = None
    contract_version: int = Field(default=1, ge=1)


class TaskCommandRequest(BaseModel):
    """状态命令必须绑定调用方读取到的任务版本。"""

    expected_version: int = Field(ge=1)


class PlanStepRequest(BaseModel):
    """单个有限计划步骤；依赖使用列表中的 ordinal 表达。"""

    kind: str = Field(min_length=1, max_length=96)
    acceptance_criteria: list[str] = Field(min_length=1, max_length=8)
    dependency_ordinals: list[int] = Field(default_factory=list, max_length=8)
    input_refs: list[str] = Field(default_factory=list, max_length=16)
    max_attempts: int = Field(default=1, ge=1, le=3)
    timeout_seconds: int = Field(default=60, ge=1, le=3600)


class TaskPlanRequest(BaseModel):
    """计划命令绑定任务版本，并限制总步骤数。"""

    expected_version: int = Field(ge=1)
    steps: list[PlanStepRequest] = Field(min_length=1, max_length=8)


class ToolCallProposalRequest(BaseModel):
    """工具提议 DTO；参数哈希和授权 nonce 只能由服务端生成。"""

    expected_task_version: int = Field(ge=1)
    expected_step_version: int = Field(ge=1)
    step_id: str = Field(min_length=1, max_length=64)
    tool_id: str = Field(min_length=1, max_length=96)
    tool_version: str = Field(min_length=1, max_length=32)
    input_schema_version: int = Field(default=1, ge=1, le=10_000)
    input_payload: dict[str, Any]
    resource_scope: list[str] = Field(min_length=1, max_length=32)
    risk_level: RiskLevel
    dry_run: bool = True
    timeout_seconds: int = Field(default=60, ge=1, le=3600)
    worker_profile: str = Field(min_length=1, max_length=64)
    approval_ttl_seconds: int = Field(default=300, ge=30, le=900)


class ApprovalCommandRequest(BaseModel):
    """审批决定同时绑定审批和工具调用的当前版本。"""

    expected_approval_version: int = Field(ge=1)
    expected_tool_call_version: int = Field(ge=1)
    expected_step_version: int = Field(ge=1)
    reason: Optional[str] = Field(default=None, max_length=500)


class ToolCallAuthorizeRequest(BaseModel):
    """消费一次性审批时所需的两个乐观锁版本。"""

    expected_tool_call_version: int = Field(ge=1)
    expected_approval_version: int = Field(ge=1)
    expected_step_version: int = Field(ge=1)
    approval_nonce: str = Field(min_length=32, max_length=128)


class StepCommandRequest(BaseModel):
    """Step 命令同时绑定任务版本与步骤投影版本。"""

    expected_task_version: int = Field(ge=1)
    expected_step_version: int = Field(ge=1)


def _task_data(task: Task) -> dict[str, Any]:
    """序列化非敏感任务投影，不读取目标载荷正文。"""

    return {
        "task_id": task.task_id,
        "goal_payload_ref": task.goal_payload_ref,
        "status": task.status.value,
        "contract_version": task.contract_version,
        "current_step_id": task.current_step_id,
        "version": task.version,
        "created_at": task.created_at.isoformat(),
        "updated_at": task.updated_at.isoformat(),
        "deadline_at": task.deadline_at.isoformat() if task.deadline_at else None,
        "failure_reason": task.failure_reason,
    }


def _event_data(stored: StoredTaskEvent) -> dict[str, Any]:
    """序列化不可变事件信封及验证哈希，不返回载荷正文。"""

    event = stored.event
    return {
        "event_id": event.event_id,
        "task_id": event.task_id,
        "sequence": event.sequence,
        "event_type": event.event_type,
        "occurred_at": event.occurred_at.isoformat(),
        "actor_type": event.actor_type,
        "actor_id": event.actor_id,
        "correlation_id": event.correlation_id,
        "causation_id": event.causation_id,
        "previous_hash": event.previous_hash,
        "payload_hash": event.payload_hash,
        "payload_ref": event.payload_ref,
        "schema_version": event.schema_version,
        "envelope_hash": stored.envelope_hash,
    }


def _step_data(step: Step) -> dict[str, Any]:
    """序列化 Step 当前状态投影。"""

    return {
        "step_id": step.step_id,
        "task_id": step.task_id,
        "ordinal": step.ordinal,
        "kind": step.kind,
        "acceptance_criteria": list(step.acceptance_criteria),
        "dependency_ids": list(step.dependency_ids),
        "input_refs": list(step.input_refs),
        "status": step.status.value,
        "attempt": step.attempt,
        "max_attempts": step.max_attempts,
        "timeout_seconds": step.timeout_seconds,
        "version": step.version,
    }


def _tool_call_data(tool_call: ToolCall) -> dict[str, Any]:
    """序列化工具投影；只暴露载荷引用和服务端哈希，不返回输入正文。"""

    return {
        "tool_call_id": tool_call.tool_call_id,
        "task_id": tool_call.task_id,
        "step_id": tool_call.step_id,
        "tool_id": tool_call.tool_id,
        "tool_version": tool_call.tool_version,
        "input_schema_version": tool_call.input_schema_version,
        "input_payload_ref": tool_call.input_payload_ref,
        "parameter_hash": tool_call.parameter_hash,
        "resource_scope": list(tool_call.resource_scope),
        "risk_level": tool_call.risk_level.value,
        "dry_run": tool_call.dry_run,
        "idempotency_key": tool_call.idempotency_key,
        "timeout_seconds": tool_call.timeout_seconds,
        "worker_profile": tool_call.worker_profile,
        "status": tool_call.status.value,
        "task_version": tool_call.task_version,
        "version": tool_call.version,
        "approval_id": tool_call.approval_id,
        "started_at": tool_call.started_at.isoformat() if tool_call.started_at else None,
        "finished_at": tool_call.finished_at.isoformat() if tool_call.finished_at else None,
        "output_payload_ref": tool_call.output_payload_ref,
        "error_code": tool_call.error_code,
    }


def _approval_data(approval: Approval) -> dict[str, Any]:
    """序列化审批票据；nonce 属于消费凭据，不通过通用查询接口返回。"""

    return {
        "approval_id": approval.approval_id,
        "task_id": approval.task_id,
        "step_id": approval.step_id,
        "tool_call_id": approval.tool_call_id,
        "tool_version": approval.tool_version,
        "task_version": approval.task_version,
        "parameter_hash": approval.parameter_hash,
        "resource_scope_hash": approval.resource_scope_hash,
        "risk_level": approval.risk_level.value,
        "decision": approval.decision.value,
        "issued_by": approval.issued_by,
        "issued_at": approval.issued_at.isoformat(),
        "expires_at": approval.expires_at.isoformat(),
        "version": approval.version,
        "consumed_at": approval.consumed_at.isoformat() if approval.consumed_at else None,
        "revoked_at": approval.revoked_at.isoformat() if approval.revoked_at else None,
        "reason": approval.reason,
    }


def _raise_task_error(exc: Exception) -> NoReturn:
    """把领域/存储异常映射为稳定且不泄露数据库细节的 HTTP 错误。"""

    if isinstance(exc, (TaskNotFoundError, ToolCallNotFoundError, ApprovalNotFoundError)):
        raise HTTPException(status_code=404, detail="任务不存在") from exc
    if isinstance(exc, (DomainInvariantError, ProjectionVersionConflict, IdempotencyConflict)):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, TaskStoreError):
        raise HTTPException(status_code=500, detail="任务持久化失败") from exc
    raise exc


def create_task_router(
    *,
    service_provider: Callable[[], Optional[TaskApplicationService]],
) -> APIRouter:
    """创建 V2 任务路由；服务在应用 lifespan 中完成初始化。"""

    # 使用完整路径字面量，让静态 API 基线可以准确识别每个 V2 接口。
    router = APIRouter(tags=["tasks-v2"])

    def require_service() -> TaskApplicationService:
        service = service_provider()
        if service is None:
            raise HTTPException(status_code=503, detail="任务服务尚未初始化")
        return service

    def request_context(
        local_session: str,
        correlation_id: Optional[str],
    ) -> tuple[str, str]:
        # 会话标识属于本地控制凭据，只保存不可逆短摘要用于审计关联。
        session_hash = hashlib.sha256(local_session.encode("utf-8")).hexdigest()[:16]
        actor_id = f"local-ui:{session_hash}"
        correlation = (correlation_id or "").strip()
        if len(correlation) > 64:
            raise HTTPException(status_code=400, detail="关联 ID 不能超过 64 个字符")
        if not correlation:
            from domain.task_kernel import new_uuid7

            correlation = new_uuid7()
        return actor_id, correlation

    @router.post("/api/v2/tasks")
    async def create_task(
        request: TaskCreateRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        """创建可恢复任务；相同幂等键与参数会返回首次结果。"""

        if request.deadline_at is not None and (
            request.deadline_at.tzinfo is None
            or request.deadline_at.utcoffset() != timedelta(0)
        ):
            raise HTTPException(status_code=400, detail="deadline_at 必须是 UTC 时区时间")
        actor_id, correlation = request_context(local_session, correlation_id)
        try:
            result = require_service().create_task(
                goal=request.goal,
                deadline_at=request.deadline_at,
                contract_version=request.contract_version,
                idempotency_key=idempotency_key,
                correlation_id=correlation,
                actor_id=actor_id,
            )
        except Exception as exc:
            _raise_task_error(exc)
        return {
            "code": 200,
            "message": "任务已存在" if result.replayed else "任务创建成功",
            "data": {
                "task": _task_data(result.task),
                "event": _event_data(result.event),
                "replayed": result.replayed,
            },
        }

    @router.get("/api/v2/tasks")
    async def list_tasks(limit: int = Query(default=50, ge=1, le=100)):
        """返回最近任务摘要，供工作台选择当前任务锚点。"""

        try:
            items = require_service().list_tasks(limit)
        except Exception as exc:
            _raise_task_error(exc)
        return {
            "code": 200,
            "message": "任务列表读取成功",
            "data": {"tasks": [_task_data(item) for item in items]},
        }

    @router.get("/api/v2/tasks/{task_id}")
    async def get_task(task_id: str):
        """读取任务当前状态投影。"""

        try:
            task = require_service().get_task(task_id)
        except Exception as exc:
            _raise_task_error(exc)
        return {"code": 200, "message": "任务读取成功", "data": _task_data(task)}

    @router.get("/api/v2/tasks/{task_id}/events")
    async def get_task_events(task_id: str):
        """按序号读取不含载荷正文的任务事件历史。"""

        try:
            events = require_service().list_events(task_id)
        except Exception as exc:
            _raise_task_error(exc)
        return {
            "code": 200,
            "message": "任务事件读取成功",
            "data": {"events": [_event_data(item) for item in events]},
        }

    @router.post("/api/v2/tasks/{task_id}/plan")
    async def plan_task(
        task_id: str,
        request: TaskPlanRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        """为 created 任务提交有界、无环且可恢复的有限计划。"""

        actor_id, correlation = request_context(local_session, correlation_id)
        plan_inputs = tuple(
            PlanStepInput(
                kind=item.kind,
                acceptance_criteria=tuple(item.acceptance_criteria),
                dependency_ordinals=tuple(item.dependency_ordinals),
                input_refs=tuple(item.input_refs),
                max_attempts=item.max_attempts,
                timeout_seconds=item.timeout_seconds,
            )
            for item in request.steps
        )
        try:
            result = require_service().create_plan(
                task_id,
                plan_inputs,
                expected_version=request.expected_version,
                idempotency_key=idempotency_key,
                correlation_id=correlation,
                actor_id=actor_id,
            )
        except Exception as exc:
            _raise_task_error(exc)
        return {
            "code": 200,
            "message": "任务计划已存在" if result.commit.replayed else "任务计划创建成功",
            "data": {
                "task": _task_data(result.commit.task),
                "event": _event_data(result.commit.event),
                "steps": [_step_data(step) for step in result.steps],
                "replayed": result.commit.replayed,
            },
        }

    @router.get("/api/v2/tasks/{task_id}/steps")
    async def get_task_steps(task_id: str):
        """按 ordinal 读取任务当前有限计划。"""

        try:
            planned_steps = require_service().list_steps(task_id)
        except Exception as exc:
            _raise_task_error(exc)
        return {
            "code": 200,
            "message": "任务步骤读取成功",
            "data": {"steps": [_step_data(step) for step in planned_steps]},
        }

    async def execute_step_command(
        command: str,
        task_id: str,
        step_id: str,
        request: StepCommandRequest,
        idempotency_key: str,
        local_session: str,
        correlation_id: Optional[str],
    ) -> dict[str, Any]:
        """步骤控制命令共享乐观锁、幂等和本地会话审计上下文。"""

        actor_id, correlation = request_context(local_session, correlation_id)
        try:
            result = require_service().transition_step(
                task_id,
                step_id,
                command,
                expected_task_version=request.expected_task_version,
                expected_step_version=request.expected_step_version,
                idempotency_key=idempotency_key,
                correlation_id=correlation,
                actor_id=actor_id,
            )
        except Exception as exc:
            _raise_task_error(exc)
        return {
            "code": 200,
            "message": "步骤命令已处理",
            "data": {
                "step": _step_data(result.step),
                "event": _event_data(result.event),
                "replayed": result.replayed,
            },
        }

    @router.post("/api/v2/tasks/{task_id}/steps/{step_id}/ready")
    async def ready_step(
        task_id: str,
        step_id: str,
        request: StepCommandRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        return await execute_step_command(
            "ready", task_id, step_id, request, idempotency_key, local_session, correlation_id
        )

    @router.post("/api/v2/tasks/{task_id}/steps/{step_id}/cancel")
    async def cancel_step(
        task_id: str,
        step_id: str,
        request: StepCommandRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        return await execute_step_command(
            "cancel", task_id, step_id, request, idempotency_key, local_session, correlation_id
        )

    @router.post("/api/v2/tasks/{task_id}/tool-calls")
    async def propose_tool_call(
        task_id: str,
        request: ToolCallProposalRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        """提出结构化工具调用；本接口只入库和授权，不执行真实副作用。"""

        actor_id, correlation = request_context(local_session, correlation_id)
        proposal = ToolCallProposalInput(
            step_id=request.step_id,
            tool_id=request.tool_id,
            tool_version=request.tool_version,
            input_schema_version=request.input_schema_version,
            input_payload=request.input_payload,
            resource_scope=tuple(request.resource_scope),
            risk_level=request.risk_level,
            dry_run=request.dry_run,
            timeout_seconds=request.timeout_seconds,
            worker_profile=request.worker_profile,
            approval_ttl_seconds=request.approval_ttl_seconds,
        )
        try:
            result = require_service().propose_tool_call(
                task_id,
                proposal,
                expected_task_version=request.expected_task_version,
                expected_step_version=request.expected_step_version,
                idempotency_key=idempotency_key,
                correlation_id=correlation,
                actor_id=actor_id,
            )
        except Exception as exc:
            _raise_task_error(exc)
        return {
            "code": 200,
            "message": "工具调用提议已存在" if result.replayed else "工具调用提议已记录",
            "data": {
                "tool_call": _tool_call_data(result.tool_call),
                "approval": _approval_data(result.approval) if result.approval else None,
                "event": _event_data(result.event),
                "replayed": result.replayed,
            },
        }

    @router.get("/api/v2/tasks/{task_id}/tool-calls")
    async def get_task_tool_calls(task_id: str):
        """读取任务下的 ToolCall 当前投影。"""

        try:
            calls = require_service().list_tool_calls(task_id)
        except Exception as exc:
            _raise_task_error(exc)
        return {
            "code": 200,
            "message": "工具调用读取成功",
            "data": {"tool_calls": [_tool_call_data(item) for item in calls]},
        }

    @router.get("/api/v2/tool-calls/{tool_call_id}")
    async def get_tool_call(tool_call_id: str):
        """读取单个工具调用投影。"""

        try:
            tool_call = require_service().get_tool_call(tool_call_id)
        except Exception as exc:
            _raise_task_error(exc)
        return {"code": 200, "message": "工具调用读取成功", "data": _tool_call_data(tool_call)}

    @router.get("/api/v2/tasks/{task_id}/approvals")
    async def get_task_approvals(task_id: str):
        """读取任务下的审批投影，供后续前端审批中心使用。"""

        try:
            approval_items = require_service().list_approvals(task_id)
        except Exception as exc:
            _raise_task_error(exc)
        return {
            "code": 200,
            "message": "审批读取成功",
            "data": {"approvals": [_approval_data(item) for item in approval_items]},
        }

    @router.get("/api/v2/approvals/{approval_id}")
    async def get_approval(approval_id: str):
        """读取单个审批票据的非敏感投影。"""

        try:
            approval = require_service().get_approval(approval_id)
        except Exception as exc:
            _raise_task_error(exc)
        return {"code": 200, "message": "审批读取成功", "data": _approval_data(approval)}

    async def execute_approval_command(
        action: str,
        approval_id: str,
        request: ApprovalCommandRequest,
        idempotency_key: str,
        local_session: str,
        correlation_id: Optional[str],
    ) -> dict[str, Any]:
        """审批动作共享安全上下文和稳定响应，不提供任意 decision 写入接口。"""

        actor_id, correlation = request_context(local_session, correlation_id)
        try:
            result = require_service().decide_approval(
                approval_id,
                action,
                expected_approval_version=request.expected_approval_version,
                expected_tool_call_version=request.expected_tool_call_version,
                expected_step_version=request.expected_step_version,
                idempotency_key=idempotency_key,
                correlation_id=correlation,
                actor_id=actor_id,
                reason=request.reason,
            )
        except Exception as exc:
            _raise_task_error(exc)
        return {
            "code": 200,
            "message": "审批动作已处理",
            "data": {
                "approval": _approval_data(result.approval),
                "tool_call": _tool_call_data(result.tool_call),
                "event": _event_data(result.event),
                "replayed": result.replayed,
                # nonce 仅通过批准命令（含同幂等键重放）交付，查询和审计均不返回。
                "authorization_nonce": (
                    result.approval.nonce
                    if action == "approve"
                    and result.approval.decision.value == "approved_once"
                    else None
                ),
            },
        }

    @router.post("/api/v2/approvals/{approval_id}/approve")
    async def approve_tool_call(
        approval_id: str,
        request: ApprovalCommandRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        return await execute_approval_command(
            "approve", approval_id, request, idempotency_key, local_session, correlation_id
        )

    @router.post("/api/v2/approvals/{approval_id}/deny")
    async def deny_tool_call(
        approval_id: str,
        request: ApprovalCommandRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        return await execute_approval_command(
            "deny", approval_id, request, idempotency_key, local_session, correlation_id
        )

    @router.post("/api/v2/approvals/{approval_id}/revoke")
    async def revoke_tool_call(
        approval_id: str,
        request: ApprovalCommandRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        return await execute_approval_command(
            "revoke", approval_id, request, idempotency_key, local_session, correlation_id
        )

    @router.post("/api/v2/approvals/{approval_id}/expire")
    async def expire_tool_call_approval(
        approval_id: str,
        request: ApprovalCommandRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        return await execute_approval_command(
            "expire", approval_id, request, idempotency_key, local_session, correlation_id
        )

    @router.post("/api/v2/tool-calls/{tool_call_id}/authorize")
    async def authorize_tool_call(
        tool_call_id: str,
        request: ToolCallAuthorizeRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        """消费已批准的一次性授权；仍不会执行真实工具。"""

        actor_id, correlation = request_context(local_session, correlation_id)
        try:
            result = require_service().authorize_tool_call(
                tool_call_id,
                approval_nonce=request.approval_nonce,
                expected_tool_call_version=request.expected_tool_call_version,
                expected_approval_version=request.expected_approval_version,
                expected_step_version=request.expected_step_version,
                idempotency_key=idempotency_key,
                correlation_id=correlation,
                actor_id=actor_id,
            )
        except Exception as exc:
            _raise_task_error(exc)
        return {
            "code": 200,
            "message": "一次性审批已消费，工具调用已授权",
            "data": {
                "approval": _approval_data(result.approval),
                "tool_call": _tool_call_data(result.tool_call),
                "event": _event_data(result.event),
                "replayed": result.replayed,
            },
        }

    async def execute_task_command(
        command: str,
        task_id: str,
        request: TaskCommandRequest,
        idempotency_key: str,
        local_session: str,
        correlation_id: Optional[str],
    ) -> dict[str, Any]:
        """三个固定命令共享实现，但不暴露任意目标状态接口。"""

        actor_id, correlation = request_context(local_session, correlation_id)
        try:
            result = require_service().execute_command(
                task_id,
                command,
                expected_version=request.expected_version,
                idempotency_key=idempotency_key,
                correlation_id=correlation,
                actor_id=actor_id,
            )
        except Exception as exc:
            _raise_task_error(exc)
        return {
            "code": 200,
            "message": "任务命令已处理",
            "data": {
                "task": _task_data(result.task),
                "event": _event_data(result.event),
                "replayed": result.replayed,
            },
        }

    @router.post("/api/v2/tasks/{task_id}/pause")
    async def pause_task(
        task_id: str,
        request: TaskCommandRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        return await execute_task_command(
            "pause", task_id, request, idempotency_key, local_session, correlation_id
        )

    @router.post("/api/v2/tasks/{task_id}/resume")
    async def resume_task(
        task_id: str,
        request: TaskCommandRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        return await execute_task_command(
            "resume", task_id, request, idempotency_key, local_session, correlation_id
        )

    @router.post("/api/v2/tasks/{task_id}/cancel")
    async def cancel_task(
        task_id: str,
        request: TaskCommandRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        return await execute_task_command(
            "cancel", task_id, request, idempotency_key, local_session, correlation_id
        )

    return router
