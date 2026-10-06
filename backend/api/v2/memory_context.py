"""任务记忆与 Context Compiler 的受控 V2 API。

这些接口只管理上下文数据，不会创建 Approval、ToolCall 或执行权限。
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Callable, Optional

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

from domain.task_kernel import new_uuid7
from infrastructure.task_event_store import (
    IdempotencyConflict,
    ProjectionVersionConflict,
    TaskNotFoundError,
    TaskStoreError,
)
from services.memory_candidate_service import MemoryCandidateService
from services.memory_context_service import ContextCompilerService, MemoryLedgerService


class MemoryCreateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    kind: str = Field(default="fact", min_length=1, max_length=32)
    subject_key: Optional[str] = Field(default=None, max_length=96)
    source_type: str = Field(default="user", min_length=1, max_length=32)
    source_ref: Optional[str] = Field(default=None, max_length=256)
    confidence: float = Field(default=1.0, ge=0, le=1)
    sensitivity: str = Field(default="private", min_length=1, max_length=24)
    expires_at: Optional[datetime] = None
    supersedes_memory_id: Optional[str] = Field(default=None, max_length=64)


class MemoryDeleteRequest(BaseModel):
    expected_version: int = Field(ge=1)


class MemoryCandidateCreateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    subject_key: str = Field(min_length=1, max_length=96)
    kind: str = Field(default="summary", min_length=1, max_length=32)
    source_type: str = Field(default="model_suggestion", min_length=1, max_length=32)
    source_ref: Optional[str] = Field(default=None, max_length=256)
    confidence: float = Field(default=0.6, ge=0, le=1)
    sensitivity: str = Field(default="private", min_length=1, max_length=24)
    retention_hours: int = Field(default=72, ge=1, le=168)


class MemoryCandidateReviewRequest(BaseModel):
    expected_version: int = Field(ge=1)
    decision: str = Field(min_length=1, max_length=32)
    selected_memory_id: Optional[str] = Field(default=None, max_length=64)
    reason: Optional[str] = Field(default=None, max_length=512)


class ContextCompileRequest(BaseModel):
    purpose: str = Field(default="model_input", min_length=1, max_length=64)
    max_chars: int = Field(default=8000, ge=2048, le=20000)
    kinds: Optional[list[str]] = Field(default=None, max_length=5)
    include_memory: bool = True
    retention_hours: int = Field(default=24, ge=1, le=720)


def _memory_data(value) -> dict:
    return {
        "memory_id": value.memory_id, "task_id": value.task_id, "kind": value.kind,
        "subject_key": value.subject_key,
        "content": value.content, "content_hash": value.content_hash,
        "source_type": value.source_type, "source_ref": value.source_ref,
        "confidence": value.confidence, "sensitivity": value.sensitivity,
        "status": value.status, "available": value.available,
        "supersedes_memory_id": value.supersedes_memory_id,
        "created_by": value.created_by, "created_at": value.created_at.isoformat(),
        "expires_at": value.expires_at.isoformat() if value.expires_at else None,
        "deleted_at": value.deleted_at.isoformat() if value.deleted_at else None,
        "version": value.version, "usage_count": value.usage_count,
        "last_used_at": value.last_used_at.isoformat() if value.last_used_at else None,
        "replayed": value.replayed,
    }


def _context_data(value) -> dict:
    return {
        "context_id": value.context_id, "task_id": value.task_id,
        "task_version": value.task_version, "anchor_version": value.anchor_version,
        "compiler_version": value.compiler_version, "purpose": value.purpose,
        "max_chars": value.max_chars, "actual_chars": value.actual_chars,
        "memory_ids": list(value.memory_ids), "content": value.content,
        "source_manifest": list(value.source_manifest),
        "content_hash": value.content_hash, "created_by": value.created_by,
        "created_at": value.created_at.isoformat(), "expires_at": value.expires_at.isoformat(),
        "deleted_at": value.deleted_at.isoformat() if value.deleted_at else None,
        "status": value.status, "available": value.available,
        "replayed": value.replayed,
    }


def _candidate_data(value) -> dict:
    return {
        "candidate_id": value.candidate_id, "task_id": value.task_id,
        "subject_key": value.subject_key, "kind": value.kind,
        "content": value.content, "content_hash": value.content_hash,
        "source_type": value.source_type, "source_ref": value.source_ref,
        "confidence": value.confidence, "sensitivity": value.sensitivity,
        "status": value.status, "pending": value.pending,
        "conflict_memory_ids": list(value.conflict_memory_ids),
        "proposed_by": value.proposed_by, "created_at": value.created_at.isoformat(),
        "expires_at": value.expires_at.isoformat(), "reviewed_by": value.reviewed_by,
        "reviewed_at": value.reviewed_at.isoformat() if value.reviewed_at else None,
        "decision": value.decision, "decision_reason": value.decision_reason,
        "accepted_memory_id": value.accepted_memory_id, "version": value.version,
        "replayed": value.replayed,
    }


def create_memory_context_router(
    *,
    ledger_provider: Callable[[], Optional[MemoryLedgerService]],
    compiler_provider: Callable[[], Optional[ContextCompilerService]],
    candidate_provider: Callable[[], Optional[MemoryCandidateService]],
) -> APIRouter:
    router = APIRouter(tags=["memory-context-v2"])

    def ledger() -> MemoryLedgerService:
        service = ledger_provider()
        if service is None:
            raise HTTPException(status_code=503, detail="记忆账本尚未初始化")
        return service

    def compiler() -> ContextCompilerService:
        service = compiler_provider()
        if service is None:
            raise HTTPException(status_code=503, detail="上下文编译器尚未初始化")
        return service

    def candidates() -> MemoryCandidateService:
        service = candidate_provider()
        if service is None:
            raise HTTPException(status_code=503, detail="记忆候选服务尚未初始化")
        return service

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
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def actor(local_session: str) -> str:
        # 原始本地会话标识不得写入数据库，只保留不可逆短摘要。
        return "local-ui:" + hashlib.sha256(local_session.encode("utf-8")).hexdigest()[:16]

    def correlation(value: str | None) -> str:
        normalized = (value or "").strip()
        if len(normalized) > 64:
            raise HTTPException(status_code=400, detail="关联 ID 不能超过 64 个字符")
        return normalized or new_uuid7()

    @router.get("/api/v2/tasks/{task_id}/memories")
    async def list_memories(
        task_id: str,
        include_inactive: bool = Query(default=False),
        limit: int = Query(default=100, ge=1, le=200),
    ):
        items = run(lambda: ledger().list_memories(task_id, include_inactive=include_inactive, limit=limit))
        return {"code": 200, "message": "任务记忆读取成功", "data": {"memories": [_memory_data(item) for item in items]}}

    @router.post("/api/v2/tasks/{task_id}/memories")
    async def record_memory(
        task_id: str,
        request: MemoryCreateRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        item = run(lambda: ledger().record(
            task_id, **request.model_dump(), idempotency_key=idempotency_key,
            actor_id=actor(local_session), correlation_id=correlation(correlation_id),
        ))
        return {"code": 200, "message": "任务记忆已存在" if item.replayed else "任务记忆已保存", "data": {"memory": _memory_data(item)}}

    @router.delete("/api/v2/tasks/{task_id}/memories/{memory_id}")
    async def delete_memory(
        task_id: str,
        memory_id: str,
        request: MemoryDeleteRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        item = run(lambda: ledger().delete(
            task_id, memory_id, expected_version=request.expected_version,
            idempotency_key=idempotency_key, actor_id=actor(local_session),
            correlation_id=correlation(correlation_id),
        ))
        return {"code": 200, "message": "任务记忆已删除", "data": {"memory": _memory_data(item)}}

    @router.get("/api/v2/tasks/{task_id}/memory-candidates")
    async def list_memory_candidates(
        task_id: str, include_inactive: bool = Query(default=False),
        limit: int = Query(default=100, ge=1, le=200),
    ):
        items = run(lambda: candidates().list(task_id, include_inactive=include_inactive, limit=limit))
        return {"code": 200, "message": "记忆候选读取成功", "data": {"candidates": [_candidate_data(item) for item in items]}}

    @router.post("/api/v2/tasks/{task_id}/memory-candidates")
    async def propose_memory_candidate(
        task_id: str, request: MemoryCandidateCreateRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        item = run(lambda: candidates().propose(
            task_id, **request.model_dump(), idempotency_key=idempotency_key,
            actor_id=actor(local_session), correlation_id=correlation(correlation_id),
        ))
        return {"code": 200, "message": "记忆候选已存在" if item.replayed else "记忆候选等待确认", "data": {"candidate": _candidate_data(item)}}

    @router.post("/api/v2/tasks/{task_id}/memory-candidates/{candidate_id}/review")
    async def review_memory_candidate(
        task_id: str, candidate_id: str, request: MemoryCandidateReviewRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        item = run(lambda: candidates().review(
            task_id, candidate_id, **request.model_dump(), idempotency_key=idempotency_key,
            actor_id=actor(local_session), correlation_id=correlation(correlation_id),
        ))
        return {"code": 200, "message": "候选审查已重放" if item.replayed else "候选审查已完成", "data": {"candidate": _candidate_data(item)}}

    @router.post("/api/v2/tasks/{task_id}/context/compile")
    async def compile_context(
        task_id: str,
        request: ContextCompileRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        package = run(lambda: compiler().compile(
            task_id, **request.model_dump(), idempotency_key=idempotency_key,
            actor_id=actor(local_session), correlation_id=correlation(correlation_id),
        ))
        return {"code": 200, "message": "上下文已存在" if package.replayed else "上下文编译成功", "data": {"context": _context_data(package)}}

    @router.get("/api/v2/tasks/{task_id}/contexts")
    async def list_contexts(
        task_id: str,
        include_inactive: bool = Query(default=False),
        limit: int = Query(default=50, ge=1, le=100),
    ):
        packages = run(lambda: compiler().list_contexts(task_id, include_inactive=include_inactive, limit=limit))
        return {"code": 200, "message": "上下文包读取成功", "data": {"contexts": [_context_data(item) for item in packages]}}

    @router.delete("/api/v2/tasks/{task_id}/contexts/{context_id}")
    async def delete_context(
        task_id: str,
        context_id: str,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        package = run(lambda: compiler().delete_context(
            task_id, context_id, idempotency_key=idempotency_key,
            actor_id=actor(local_session), correlation_id=correlation(correlation_id),
        ))
        return {"code": 200, "message": "上下文正文已删除", "data": {"context": _context_data(package)}}

    return router
