"""任务锚点 V2 API。

接口展示和修订用户意图，但不会创建 Approval、ToolCall 或任何执行权限。
"""

from __future__ import annotations

import hashlib
from typing import Any, Callable, Optional

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

from domain.task_anchor import TaskAnchor
from infrastructure.task_event_store import IdempotencyConflict, ProjectionVersionConflict, TaskNotFoundError, TaskStoreError
from services.task_anchor_service import TaskAnchorService


class EntityBindingRequest(BaseModel):
    entity_id: str = Field(min_length=1, max_length=96)
    label: str = Field(min_length=1, max_length=120)
    entity_type: str = Field(min_length=1, max_length=64)
    value: str = Field(min_length=1, max_length=1000)
    source: str = Field(default="user", min_length=1, max_length=200)
    confidence: float = Field(default=1.0, ge=0, le=1)


class TaskFrameRequest(BaseModel):
    current_understanding: str = Field(min_length=1, max_length=4000)
    entities: list[EntityBindingRequest] = Field(default_factory=list, max_length=64)
    confirmed_decisions: list[str] = Field(default_factory=list, max_length=32)
    hard_constraints: list[str] = Field(default_factory=list, max_length=32)
    soft_preferences: list[str] = Field(default_factory=list, max_length=32)
    prohibitions: list[str] = Field(default_factory=list, max_length=32)
    open_questions: list[str] = Field(default_factory=list, max_length=32)
    source_refs: list[str] = Field(default_factory=list, max_length=32)


class TaskContractRequest(BaseModel):
    acceptance_conditions: list[str] = Field(min_length=1, max_length=32)
    expected_outputs: list[str] = Field(default_factory=list, max_length=32)
    completion_definition: str = Field(min_length=1, max_length=2000)


class TaskAnchorRevisionRequest(BaseModel):
    expected_anchor_version: int = Field(ge=0)
    frame: TaskFrameRequest
    contract: TaskContractRequest


class ConversationAnchorDeleteRequest(BaseModel):
    expected_sequence: int = Field(ge=1)


def _anchor_data(anchor: TaskAnchor) -> dict[str, Any]:
    data = {
        "anchor_id": anchor.anchor_id,
        "task_id": anchor.task_id,
        "version": anchor.version,
        "payload_hash": anchor.payload_hash,
        "created_by": anchor.created_by,
        "created_at": anchor.created_at.isoformat(),
        "available": anchor.available,
        "replayed": anchor.replayed,
        "frame": None,
        "contract": None,
    }
    if anchor.available and anchor.frame and anchor.contract:
        data["frame"] = {
            "current_understanding": anchor.frame.current_understanding,
            "entities": [
                {
                    "entity_id": item.entity_id,
                    "label": item.label,
                    "entity_type": item.entity_type,
                    "value": item.value,
                    "source": item.source,
                    "confidence": item.confidence,
                }
                for item in anchor.frame.entities
            ],
            "confirmed_decisions": list(anchor.frame.confirmed_decisions),
            "hard_constraints": list(anchor.frame.hard_constraints),
            "soft_preferences": list(anchor.frame.soft_preferences),
            "prohibitions": list(anchor.frame.prohibitions),
            "open_questions": list(anchor.frame.open_questions),
            "source_refs": list(anchor.frame.source_refs),
        }
        data["contract"] = {
            "acceptance_conditions": list(anchor.contract.acceptance_conditions),
            "expected_outputs": list(anchor.contract.expected_outputs),
            "completion_definition": anchor.contract.completion_definition,
        }
    return data


def create_task_anchor_router(
    *, service_provider: Callable[[], Optional[TaskAnchorService]]
) -> APIRouter:
    router = APIRouter(tags=["task-anchors-v2"])

    def service() -> TaskAnchorService:
        value = service_provider()
        if value is None:
            raise HTTPException(status_code=503, detail="任务锚点服务尚未初始化")
        return value

    def run(operation):
        try:
            return operation()
        except TaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail="任务不存在") from exc
        except (ProjectionVersionConflict, IdempotencyConflict) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except TaskStoreError as exc:
            raise HTTPException(status_code=500, detail="任务锚点持久化失败") from exc

    @router.get("/api/v2/conversation-anchors")
    async def list_conversation_anchors(
        limit: int = Query(default=50, ge=1, le=100),
        selected_task_id: Optional[str] = Query(default=None, max_length=64),
    ):
        return {"code": 200, "data": run(lambda: service().conversation.list(limit, selected_task_id))}

    @router.get("/api/v2/tasks/{task_id}/anchor/deletion-preview")
    async def preview_conversation_anchor_deletion(task_id: str):
        return {"code": 200, "data": run(lambda: service().conversation.preview(task_id))}

    @router.delete("/api/v2/tasks/{task_id}/anchor")
    async def delete_conversation_anchor(
        task_id: str,
        request: ConversationAnchorDeleteRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
    ):
        from domain.task_kernel import new_uuid7

        actor_id = "local-ui:" + hashlib.sha256(local_session.encode("utf-8")).hexdigest()[:16]
        result = run(lambda: service().conversation.delete(
            task_id, expected_sequence=request.expected_sequence, idempotency_key=idempotency_key,
            actor_id=actor_id, correlation_id=new_uuid7(),
        ))
        return {"code": 200, "message": "锚点及关联记忆已删除，执行记录和项目文件保留", "data": result}

    @router.get("/api/v2/tasks/{task_id}/anchor")
    async def get_current_anchor(task_id: str):
        anchor = run(lambda: service().current(task_id))
        return {
            "code": 200,
            "message": "任务尚未建立锚点" if anchor is None else "任务锚点读取成功",
            "data": {"anchor": _anchor_data(anchor) if anchor else None},
        }

    @router.get("/api/v2/tasks/{task_id}/anchor/history")
    async def get_anchor_history(
        task_id: str, limit: int = Query(default=50, ge=1, le=100)
    ):
        anchors = run(lambda: service().history(task_id, limit))
        return {
            "code": 200,
            "message": "任务锚点历史读取成功",
            "data": {"anchors": [_anchor_data(item) for item in anchors]},
        }

    @router.post("/api/v2/tasks/{task_id}/anchor")
    async def revise_anchor(
        task_id: str,
        request: TaskAnchorRevisionRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        # 只记录会话摘要；控制令牌和原始会话 ID 永远不落库。
        actor_id = "local-ui:" + hashlib.sha256(local_session.encode("utf-8")).hexdigest()[:16]
        correlation = (correlation_id or "").strip()
        if len(correlation) > 64:
            raise HTTPException(status_code=400, detail="关联 ID 不能超过 64 个字符")
        if not correlation:
            from domain.task_kernel import new_uuid7

            correlation = new_uuid7()
        anchor = run(
            lambda: service().revise(
                task_id,
                expected_version=request.expected_anchor_version,
                frame=request.frame.model_dump(),
                contract=request.contract.model_dump(),
                idempotency_key=idempotency_key,
                actor_id=actor_id,
                correlation_id=correlation,
            )
        )
        return {
            "code": 200,
            "message": "任务锚点已存在" if anchor.replayed else "任务锚点已保存",
            "data": {"anchor": _anchor_data(anchor)},
        }

    return router
