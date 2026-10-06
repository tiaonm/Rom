"""真实 Python 测试入口；模拟演练与真实执行接口分开。"""
import asyncio
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from domain.sandbox import SandboxDenied
from services.python_execution_service import PythonExecutionService


class PrepareRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    proposal_ref: str = Field(min_length=1, max_length=160)
    allow_copy: bool = Field(default=False, strict=True)


class ApproveRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    manifest_sha256: str = Field(min_length=64, max_length=64, pattern=r'^[0-9a-f]{64}$')
    confirmed: bool = Field(default=False, strict=True)


class ExecuteRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    permit: dict[str, Any]


def create_python_execution_router(service_provider, workspace_provider):
    router = APIRouter(tags=['python-execution-v1'])
    service = PythonExecutionService(service_provider, workspace_provider)
    gate = asyncio.Lock()

    def fail(exc):
        if isinstance(exc, SandboxDenied):
            raise HTTPException(403, str(exc))
        raise HTTPException(409, '真实执行状态不明，请保留任务现场并重新查看')

    @router.get('/api/v2/tasks/{task_id}/python-execution')
    async def latest(task_id: str, run_id: str | None = None):
        try:
            return {'data': service.latest(task_id, run_id)}
        except Exception as exc:
            fail(exc)

    @router.post('/api/v2/tasks/{task_id}/python-execution/prepare')
    async def prepare(task_id: str, request: PrepareRequest,
                      idempotency_key: str = Header(alias='Idempotency-Key', min_length=8, max_length=64)):
        if gate.locked():
            raise HTTPException(409, '已有真实执行准备或测试正在进行')
        await gate.acquire()
        try:
            return {'data': await asyncio.to_thread(service.prepare, task_id, request.proposal_ref,
                                                      idempotency_key, request.allow_copy)}
        except Exception as exc:
            fail(exc)
        finally:
            gate.release()

    @router.get('/api/v2/python-executions/{run_id}/preview')
    async def preview(run_id: str):
        try:
            return {'data': await asyncio.to_thread(service.preview, run_id)}
        except Exception as exc:
            fail(exc)

    @router.post('/api/v2/python-executions/{run_id}/approve')
    async def approve(run_id: str, request: ApproveRequest):
        try:
            return {'data': await asyncio.to_thread(service.approve, run_id, request.manifest_sha256,
                                                      request.confirmed)}
        except Exception as exc:
            fail(exc)

    @router.post('/api/v2/python-executions/{run_id}/execute')
    async def execute(run_id: str, request: ExecuteRequest):
        if gate.locked():
            raise HTTPException(409, '已有真实执行准备或测试正在进行')
        await gate.acquire()
        try:
            return {'data': await asyncio.to_thread(service.execute, run_id, request.permit)}
        except Exception as exc:
            fail(exc)
        finally:
            gate.release()

    @router.post('/api/v2/python-executions/{run_id}/cancel')
    async def cancel(run_id: str):
        try:
            return {'data': await asyncio.to_thread(service.cancel, run_id)}
        except Exception as exc:
            fail(exc)

    return router
