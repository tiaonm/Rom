"""有限模型候选入口；单进程门覆盖调用与确认，中断请求不会释放在途调用锁。"""
import asyncio
from urllib.parse import urlsplit
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from api.v2.tasks import _raise_task_error
from api.v2.pdf_organizer import local_owner
from api.v2.planner import cloud_client
from integrations.model_clients import OllamaClient
from services.capability_candidate_service import CapabilityCandidateService


class CandidateRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    actions: list[dict] | None = Field(default=None, min_length=1, max_length=3)
    feedback: str = Field(default='', max_length=1000)
    allow_model: bool = Field(default=False, strict=True)
    allow_cloud: bool = Field(default=False, strict=True)


def create_capability_candidate_router(*, service_provider, settings_provider, model_factory=None):
    router = APIRouter(tags=['capability-candidates-v2'])
    gate = asyncio.Lock()

    def service():
        value = service_provider()
        if value is None:
            raise HTTPException(503, '可信任务服务未就绪')
        return CapabilityCandidateService(value)

    @router.get('/api/v2/tasks/{task_id}/capability-candidates/latest')
    async def latest(task_id: str):
        try:
            return {'data': service().latest(task_id)}
        except Exception as exc:
            _raise_task_error(exc)

    @router.post('/api/v2/tasks/{task_id}/capability-candidates')
    async def generate(task_id: str, request: CandidateRequest,
                       idempotency_key: str = Header(alias='Idempotency-Key', min_length=8, max_length=64)):
        if not request.allow_model:
            raise HTTPException(400, '请允许本次模型规划调用')
        config = settings_provider()
        if config['provider'] == 'deepseek':
            if not request.allow_cloud:
                raise HTTPException(400, '请单独允许本次目标、反馈及状态摘要外发给 DeepSeek')
        elif config['provider'] == 'ollama':
            url = urlsplit(config['ollama_base_url'])
            if url.scheme != 'http' or url.hostname not in {'localhost', '127.0.0.1', '::1'} or url.username or url.password or url.query or url.fragment:
                raise HTTPException(400, '仅允许本机 Ollama 地址')
        else:
            raise HTTPException(400, '不支持的模型提供方')
        if gate.locked():
            raise HTTPException(429, '已有规划操作进行中，请稍后读取结果')
        await gate.acquire()
        try:
            planner = service()
            client = model_factory(config) if model_factory else (
                cloud_client(config['model']) if config['provider'] == 'deepseek' else
                OllamaClient(config['ollama_base_url'], config['model'], timeout_seconds=30))
            client.max_output_tokens = 1200
            pending = asyncio.create_task(asyncio.to_thread(planner.generate, task_id,
                request.actions, idempotency_key, client, config, request.feedback, local_owner()))
        except Exception as exc:
            gate.release()
            _raise_task_error(exc)

        def finished(future):
            gate.release()
            if not future.cancelled():
                future.exception()
        pending.add_done_callback(finished)
        try:
            return {'data': await asyncio.wait_for(asyncio.shield(pending), timeout=35)}
        except asyncio.TimeoutError:
            raise HTTPException(504, '规划可能仍在进行；请读取结果，不会自动重复调用')
        except Exception as exc:
            _raise_task_error(exc)

    @router.post('/api/v2/tasks/{task_id}/capability-candidates/{candidate_key}/confirm')
    async def confirm(task_id: str, candidate_key: str):
        if len(candidate_key) > 64:
            raise HTTPException(400, '候选键超长')
        if gate.locked():
            raise HTTPException(409, '请等待当前规划操作结束')
        async with gate:
            try:
                return {'data': service().confirm(task_id, candidate_key, local_owner())}
            except Exception as exc:
                _raise_task_error(exc)
    return router
