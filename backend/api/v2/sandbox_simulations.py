"""仅开放明确标记的模拟演练；DTO 不接受代码、路径或真实执行命令。"""
import asyncio
from typing import Literal
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from domain.sandbox import SandboxDenied
from api.v2.tasks import _raise_task_error
from services.sandbox_simulation_service import SandboxSimulationService


class SimulationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    proposal_ref: str = Field(min_length=1, max_length=100)
    allow_copy: bool = Field(default=False, strict=True)
    scenario: Literal['success', 'failure', 'timeout', 'cancelled', 'retry_exhausted', 'retry_success'] = 'success'


def create_sandbox_simulation_router(service_provider, workspace=None):
    router = APIRouter(tags=['sandbox-simulation-v2'])
    service = SandboxSimulationService(service_provider, workspace)
    gate = asyncio.Lock()

    @router.get('/api/v2/tasks/{task_id}/sandbox-simulation')
    async def latest(task_id: str):
        try:
            return {'data': service.latest(task_id)}
        except Exception as exc:
            _raise_task_error(exc)

    @router.post('/api/v2/tasks/{task_id}/sandbox-simulation')
    async def simulate(task_id: str, request: SimulationRequest,
                       request_key: str = Header(alias='Idempotency-Key', min_length=8, max_length=64)):
        if gate.locked():
            raise HTTPException(409, '已有模拟演练正在准备副本，请稍后查看结果')
        await gate.acquire()
        pending = asyncio.create_task(asyncio.to_thread(service.run, task_id, request.proposal_ref,
                            request.scenario, request_key, request.allow_copy))
        def finished(future):
            gate.release()
            if not future.cancelled(): future.exception()
        pending.add_done_callback(finished)
        try:
            return {'data': await asyncio.shield(pending)}
        except SandboxDenied as exc:
            raise HTTPException(403, str(exc))
        except Exception as exc:
            _raise_task_error(exc)
    return router
