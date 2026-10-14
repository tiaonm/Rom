"""持久化 Worker 队列 V2 API。

这些端点只管理队列与租约；工具副作用必须由后续独立 Worker 进程执行。
"""

from __future__ import annotations

import hashlib
from typing import Any, Callable, Optional

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from infrastructure.task_event_store import ProjectionVersionConflict, TaskStoreError
from services.execution_queue_service import ExecutionQueueService
from services.file_operation_journal_service import FileOperationJournalService
from services.process_launch_journal_service import ProcessLaunchJournalService


class EnqueueRequest(BaseModel):
    expected_task_version: int = Field(ge=1)
    expected_step_version: int = Field(ge=1)
    expected_tool_call_version: int = Field(ge=1)


class LeaseRequest(BaseModel):
    worker_profile: str = Field(min_length=1, max_length=64)
    lease_seconds: int = Field(default=30, ge=10, le=300)
    orchestrated_only: bool = Field(default=False, strict=True)


class HeartbeatRequest(BaseModel):
    lease_token: str = Field(min_length=32, max_length=128)
    extend_seconds: int = Field(default=30, ge=10, le=300)


class SettleRequest(BaseModel):
    lease_token: str = Field(min_length=32, max_length=128)


class CompleteRequest(SettleRequest):
    output_payload: dict[str, Any]


class FailRequest(SettleRequest):
    error_code: str = Field(min_length=1, max_length=96)


class OperationSyncRequest(SettleRequest):
    """一个端点承载日志读取/状态推进，所有写入仍受租约和状态机约束。"""

    action: str = Field(min_length=1, max_length=32)
    ordinal: Optional[int] = Field(default=None, ge=0, le=99)
    source_path_hash: Optional[str] = Field(default=None, min_length=64, max_length=64)
    destination_path_hash: Optional[str] = Field(default=None, min_length=64, max_length=64)
    source_size: Optional[int] = Field(default=None, ge=0)
    source_mtime_ns: Optional[str] = Field(default=None, min_length=1, max_length=32)
    created_parent_count: int = Field(default=0, ge=0, le=32)
    error_code: Optional[str] = Field(default=None, max_length=96)


class ProcessSyncRequest(SettleRequest):
    """Worker 同步单次启动的恢复边界；路径和参数只允许上传哈希。"""

    action: str = Field(min_length=1, max_length=32)
    application_id: Optional[str] = Field(default=None, min_length=1, max_length=96)
    executable_path_hash: Optional[str] = Field(default=None, min_length=64, max_length=64)
    executable_sha256: Optional[str] = Field(default=None, min_length=64, max_length=64)
    arguments_hash: Optional[str] = Field(default=None, min_length=64, max_length=64)
    baseline_pids: list[int] = Field(default_factory=list, max_length=1024)
    pid: Optional[int] = Field(default=None, ge=1)
    process_create_time: Optional[str] = Field(default=None, min_length=1, max_length=32)
    error_code: Optional[str] = Field(default=None, max_length=96)


def _job_data(job) -> dict[str, Any]:
    """序列化队列投影，永远不返回租约令牌哈希。"""

    return {
        "job_id": job.job_id,
        "task_id": job.task_id,
        "step_id": job.step_id,
        "tool_call_id": job.tool_call_id,
        "worker_profile": job.worker_profile,
        "status": job.status.value,
        "attempt": job.attempt,
        "max_attempts": job.max_attempts,
        "available_at": job.available_at.isoformat(),
        "leased_at": job.leased_at.isoformat() if job.leased_at else None,
        "lease_expires_at": job.lease_expires_at.isoformat() if job.lease_expires_at else None,
        "worker_id": job.worker_id,
        "last_error_code": job.last_error_code,
        "version": job.version,
        "created_at": job.created_at.isoformat(),
        "updated_at": job.updated_at.isoformat(),
    }


def _operation_data(item) -> dict[str, Any]:
    return {
        "operation_id": item.operation_id,
        "job_id": item.job_id,
        "task_id": item.task_id,
        "tool_call_id": item.tool_call_id,
        "ordinal": item.ordinal,
        "source_path_hash": item.source_path_hash,
        "destination_path_hash": item.destination_path_hash,
        "source_size": item.source_size,
        "source_mtime_ns": item.source_mtime_ns,
        "created_parent_count": item.created_parent_count,
        "status": item.status,
        "error_code": item.error_code,
        "prepared_at": item.prepared_at.isoformat(),
        "moved_at": item.moved_at.isoformat() if item.moved_at else None,
        "rolled_back_at": item.rolled_back_at.isoformat() if item.rolled_back_at else None,
        "version": item.version,
    }


def _process_data(item) -> dict[str, Any] | None:
    if item is None:
        return None
    return {
        "launch_id": item.launch_id,
        "job_id": item.job_id,
        "task_id": item.task_id,
        "tool_call_id": item.tool_call_id,
        "application_id": item.application_id,
        "executable_path_hash": item.executable_path_hash,
        "executable_sha256": item.executable_sha256,
        "arguments_hash": item.arguments_hash,
        "baseline_pids": list(item.baseline_pids),
        "status": item.status,
        "pid": item.pid,
        "process_create_time": item.process_create_time,
        "error_code": item.error_code,
        "prepared_at": item.prepared_at.isoformat(),
        "started_at": item.started_at.isoformat() if item.started_at else None,
        "version": item.version,
    }


def create_execution_job_router(
    *,
    service_provider: Callable[[], Optional[ExecutionQueueService]],
    journal_service_provider: Callable[[], Optional[FileOperationJournalService]],
    process_journal_service_provider: Callable[[], Optional[ProcessLaunchJournalService]],
) -> APIRouter:
    # SQLite commits and process inspection are blocking; FastAPI dispatches
    # sync endpoints to its worker pool so a busy writer cannot freeze HTTP.
    router = APIRouter(tags=["execution-jobs-v2"])

    def service() -> ExecutionQueueService:
        value = service_provider()
        if value is None:
            raise HTTPException(status_code=503, detail="执行队列尚未初始化")
        return value

    def journal_service() -> FileOperationJournalService:
        value = journal_service_provider()
        if value is None:
            raise HTTPException(status_code=503, detail="逐文件操作日志服务尚未初始化")
        return value

    def process_journal_service() -> ProcessLaunchJournalService:
        value = process_journal_service_provider()
        if value is None:
            raise HTTPException(status_code=503, detail="进程启动日志服务尚未初始化")
        return value

    def context(local_session: str, correlation_id: Optional[str]) -> tuple[str, str]:
        actor = "local-ui:" + hashlib.sha256(local_session.encode("utf-8")).hexdigest()[:16]
        correlation = (correlation_id or "").strip()
        if len(correlation) > 64:
            raise HTTPException(status_code=400, detail="关联 ID 不能超过 64 个字符")
        if not correlation:
            from domain.task_kernel import new_uuid7

            correlation = new_uuid7()
        return actor, correlation

    def run(operation):
        try:
            return operation()
        except ProjectionVersionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except TaskStoreError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/v2/tool-calls/{tool_call_id}/enqueue")
    def enqueue(
        tool_call_id: str,
        request: EnqueueRequest,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        actor, correlation = context(local_session, correlation_id)
        result = run(
            lambda: service().enqueue(
                tool_call_id,
                expected_task_version=request.expected_task_version,
                expected_step_version=request.expected_step_version,
                expected_tool_call_version=request.expected_tool_call_version,
                idempotency_key=idempotency_key,
                correlation_id=correlation,
                actor_id=actor,
            )
        )
        return {
            "code": 200,
            "message": "执行任务已存在" if result.replayed else "执行任务已入队",
            "data": {"job": _job_data(result.job), "replayed": result.replayed},
        }

    @router.get("/api/v2/tasks/{task_id}/execution-jobs")
    def list_jobs(task_id: str):
        jobs = run(lambda: service().list_jobs(task_id))
        return {"code": 200, "message": "执行任务读取成功", "data": {"jobs": [_job_data(item) for item in jobs]}}

    @router.get("/api/v2/execution-jobs/{job_id}")
    def get_job(job_id: str):
        job = run(lambda: service().get_job(job_id))
        return {"code": 200, "message": "执行任务读取成功", "data": _job_data(job)}

    @router.post("/api/v2/execution-jobs/lease")
    def lease(
        request: LeaseRequest,
        http_request: Request,
        worker_id: str = Header(alias="X-Worker-ID", min_length=1, max_length=128),
        worker_profile: str = Header(alias="X-Worker-Profile", min_length=1, max_length=64),
    ):
        if request.worker_profile != worker_profile:
            raise HTTPException(status_code=403, detail="Worker 不能跨 profile 领取任务")
        result = run(
            lambda: service().lease_next(
                worker_profile, worker_id, lease_seconds=request.lease_seconds,
                orchestrated_only=request.orchestrated_only or worker_id.startswith("managed:"),
            )
        )
        if result is None:
            # This authenticated poll made no change. Only the trusted handler
            # can classify it; headers/body fields must never suppress auditing.
            http_request.state.empty_execution_lease = True
            return {"code": 200, "message": "当前没有可领取任务", "data": None}
        return {
            "code": 200,
            "message": "执行任务领取成功",
            "data": {
                "job": _job_data(result.job),
                "lease_token": result.lease_token,
                # 输入正文只在 Worker 专用端点通过独立身份验证后交付。
                "execution": service().execution_envelope(result),
            },
        }

    @router.post("/api/v2/execution-jobs/{job_id}/heartbeat")
    def heartbeat(
        job_id: str,
        request: HeartbeatRequest,
        worker_id: str = Header(alias="X-Worker-ID", min_length=1, max_length=128),
        worker_profile: str = Header(alias="X-Worker-Profile", min_length=1, max_length=64),
    ):
        result = run(
            lambda: service().heartbeat(
                job_id,
                worker_id,
                request.lease_token,
                extend_seconds=request.extend_seconds,
            )
        )
        return {"code": 200, "message": "租约已续期", "data": _job_data(result.job)}

    @router.post("/api/v2/execution-jobs/{job_id}/complete")
    def complete(
        job_id: str,
        request: CompleteRequest,
        worker_id: str = Header(alias="X-Worker-ID", min_length=1, max_length=128),
        worker_profile: str = Header(alias="X-Worker-Profile", min_length=1, max_length=64),
    ):
        result = run(
            lambda: service().complete(
                job_id,
                worker_id,
                request.lease_token,
                output_payload=request.output_payload,
            )
        )
        return {"code": 200, "message": "执行完成，等待独立验证", "data": _job_data(result.job)}

    @router.post("/api/v2/execution-jobs/{job_id}/fail")
    def fail(
        job_id: str,
        request: FailRequest,
        worker_id: str = Header(alias="X-Worker-ID", min_length=1, max_length=128),
        worker_profile: str = Header(alias="X-Worker-Profile", min_length=1, max_length=64),
    ):
        result = run(
            lambda: service().fail(
                job_id,
                worker_id,
                request.lease_token,
                error_code=request.error_code,
            )
        )
        return {"code": 200, "message": "执行失败已处理", "data": _job_data(result.job)}

    @router.post("/api/v2/execution-jobs/{job_id}/operations/sync")
    def sync_file_operation(
        job_id: str,
        request: OperationSyncRequest,
        worker_id: str = Header(alias="X-Worker-ID", min_length=1, max_length=128),
        worker_profile: str = Header(alias="X-Worker-Profile", min_length=1, max_length=64),
    ):
        """Worker 在每个文件副作用前后同步日志，支持崩溃后的精确对账。"""

        if worker_profile != "filesystem":
            raise HTTPException(status_code=403, detail="只有 filesystem Worker 可以写文件日志")
        if request.action == "list":
            records = run(lambda: journal_service().list(job_id, worker_id, request.lease_token))
        elif request.action == "prepare":
            required = (
                request.ordinal,
                request.source_path_hash,
                request.destination_path_hash,
                request.source_size,
                request.source_mtime_ns,
            )
            if any(value is None for value in required):
                raise HTTPException(status_code=400, detail="prepare 缺少逐文件指纹")
            record = run(
                lambda: journal_service().prepare(
                    job_id,
                    worker_id,
                    request.lease_token,
                    ordinal=request.ordinal,
                    source_path_hash=request.source_path_hash,
                    destination_path_hash=request.destination_path_hash,
                    source_size=request.source_size,
                    source_mtime_ns=request.source_mtime_ns,
                    created_parent_count=request.created_parent_count,
                )
            )
            records = [record]
        else:
            if request.ordinal is None:
                raise HTTPException(status_code=400, detail="状态推进缺少 ordinal")
            record = run(
                lambda: journal_service().transition(
                    job_id,
                    worker_id,
                    request.lease_token,
                    ordinal=request.ordinal,
                    target=request.action,
                    error_code=request.error_code,
                )
            )
            records = [record]
        return {"code": 200, "message": "逐文件日志已同步", "data": {"operations": [_operation_data(item) for item in records]}}

    @router.post("/api/v2/execution-jobs/{job_id}/process/sync")
    def sync_process_launch(
        job_id: str,
        request: ProcessSyncRequest,
        worker_id: str = Header(alias="X-Worker-ID", min_length=1, max_length=128),
        worker_profile: str = Header(alias="X-Worker-Profile", min_length=1, max_length=64),
    ):
        """Worker 在 Popen 前后同步进程身份，支持租约恢复后的精确对账。"""

        if worker_profile != "process":
            raise HTTPException(status_code=403, detail="只有 process Worker 可以写启动日志")
        if request.action == "get":
            record = run(
                lambda: process_journal_service().get(job_id, worker_id, request.lease_token)
            )
        elif request.action == "prepare":
            required = (
                request.application_id,
                request.executable_path_hash,
                request.executable_sha256,
                request.arguments_hash,
            )
            if any(value is None for value in required):
                raise HTTPException(status_code=400, detail="prepare 缺少启动指纹")
            record = run(
                lambda: process_journal_service().prepare(
                    job_id,
                    worker_id,
                    request.lease_token,
                    application_id=request.application_id,
                    executable_path_hash=request.executable_path_hash,
                    executable_sha256=request.executable_sha256,
                    arguments_hash=request.arguments_hash,
                    baseline_pids=request.baseline_pids,
                )
            )
        else:
            record = run(
                lambda: process_journal_service().transition(
                    job_id,
                    worker_id,
                    request.lease_token,
                    target=request.action,
                    pid=request.pid,
                    process_create_time=request.process_create_time,
                    error_code=request.error_code,
                )
            )
        return {
            "code": 200,
            "message": "进程启动日志已同步",
            "data": {"launch": _process_data(record)},
        }

    @router.post("/api/v2/execution-jobs/recover-expired")
    def recover_expired():
        results = run(lambda: service().recover_expired())
        return {
            "code": 200,
            "message": "过期租约恢复完成",
            "data": {"recovered": len(results), "jobs": [_job_data(item.job) for item in results]},
        }

    return router
