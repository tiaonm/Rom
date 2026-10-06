"""报告理解入口。文件外发须本次明确允许，完成的 ToolCall 不因模型回答而改写。"""
import asyncio
import hashlib
import json
from urllib.parse import urlsplit
from typing import Literal
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from api.v2.tasks import _raise_task_error
from api.v2.planner import cloud_client
from integrations.model_clients import OllamaClient
from infrastructure.report_annotation_store import ReportAnnotationStore
from services.report_understanding_service import interpret_request, ReportUnderstandingService


class InterpretRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: str = Field(max_length=2000)


class SummaryRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    allow_model: bool = Field(default=False, strict=True)
    allow_cloud: bool = Field(default=False, strict=True)
    mode: Literal['analyze', 'propose_code'] = 'analyze'
    instruction: str = Field(default='', max_length=2000)


def create_report_understanding_router(*, service_provider, settings_provider, model_factory=None):
    router = APIRouter(tags=['report-understanding-v2'])
    from api.v2.sandbox_simulations import create_sandbox_simulation_router
    router.include_router(create_sandbox_simulation_router(service_provider))
    gate = asyncio.Lock()

    @router.post('/api/v2/report-requests/interpret')
    async def interpret(request: InterpretRequest):
        return {'data': interpret_request(request.text)}

    @router.get('/api/v2/tasks/{task_id}/report-summary')
    async def read_summary(task_id: str):
        try:
            service = service_provider()
            if service is None:
                raise HTTPException(503, '任务服务未就绪')
            return {'data': ReportAnnotationStore(service.tasks.store).latest(task_id)}
        except HTTPException:
            raise
        except Exception as exc:
            _raise_task_error(exc)

    @router.post('/api/v2/tasks/{task_id}/report-summary')
    async def summarize(task_id: str, request: SummaryRequest,
                        idempotency_key: str = Header(alias='Idempotency-Key', min_length=8, max_length=64)):
        if not request.allow_model:
            raise HTTPException(400, '请明确允许本次将目标与来源摘录发送给配置的模型')
        service = service_provider()
        if service is None:
            raise HTTPException(503, '任务服务未就绪')
        config = settings_provider()
        if config['provider'] == 'deepseek' and not request.allow_cloud:
            raise HTTPException(400, 'DeepSeek 需要单独允许本次资料外发')
        if config['provider'] == 'ollama':
            url = urlsplit(config['ollama_base_url'])
            if url.scheme != 'http' or url.hostname not in {'localhost', '127.0.0.1', '::1'} or url.username or url.password or url.query or url.fragment:
                raise HTTPException(400, '仅允许本机 Ollama 地址')
        elif config['provider'] != 'deepseek':
            raise HTTPException(400, '不支持的模型提供方')
        if gate.locked():
            raise HTTPException(429, '已有模型汇总进行中，请稍后查看')
        await gate.acquire()
        try:
            task = service.tasks.get_task(task_id)
            snapshot = service.snapshot(task_id)
            report = snapshot.get('report_result')
            if task.status.value != 'succeeded' or not report or not report.get('available') or report.get('verification') != 'passed' or not report.get('artifact'):
                raise HTTPException(409, '先完成已审批且验证通过的只读报告')
            annotations = ReportAnnotationStore(service.tasks.store)
            source_record = service.tasks.store.read_payload(report['payload_ref'])
            if source_record.content is None or hashlib.sha256(source_record.content).hexdigest() != source_record.payload_hash:
                raise HTTPException(409, '报告来源载荷校验失败')
            # 同一键结果不明也绝不再次调用收费 API；用户可显式发起新请求。
            binding = {'source_payload_ref': report['payload_ref'], 'source_hash': report['artifact']['sha256'],
                       'goal_payload_ref': task.goal_payload_ref,
                       'mode': request.mode, 'instruction': request.instruction,
                       'provider': config['provider'], 'model': config['model'], 'request_key': idempotency_key}
            digest = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
            client = model_factory(config) if model_factory else (
                cloud_client(config['model']) if config['provider'] == 'deepseek' else
                OllamaClient(config['ollama_base_url'], config['model'], timeout_seconds=30))
            client.max_output_tokens = 4000
            _, fresh = annotations.append(task_id, 'requested', idempotency_key, digest,
                {**binding, 'status': 'requested', 'allow_model': True, 'allow_cloud': request.allow_cloud}, 'local-ui:report-summary')
            if not fresh:
                gate.release()
                return {'data': annotations.latest(task_id, idempotency_key)}
            goal_record = service.tasks.store.read_payload(task.goal_payload_ref)
            if goal_record.status != 'available' or goal_record.content is None:
                raise HTTPException(409, '任务目标已删除')
            goal = request.instruction.strip() or goal_record.content.decode('utf-8')
            def run():
                if request.mode == 'propose_code':
                    from services.code_proposal_service import CodeProposalService
                    result = CodeProposalService(client).generate(goal, report)
                else:
                    result = ReportUnderstandingService(client).generate(goal, report)
                latest = service.tasks.store.read_payload(report['payload_ref'])
                goal_latest = service.tasks.store.read_payload(task.goal_payload_ref)
                if latest.status != 'available' or goal_latest.status != 'available':
                    result = {'status': 'source_deleted'}
                annotations.append(task_id, 'finished', idempotency_key, digest,
                    {**binding, **result}, 'system:report-summary')
                return annotations.latest(task_id, idempotency_key)
            pending = asyncio.create_task(asyncio.to_thread(run))
        except Exception as exc:
            gate.release()
            if isinstance(exc, HTTPException):
                raise
            _raise_task_error(exc)
        def finished(future):
            gate.release()
            if not future.cancelled():
                future.exception()
        pending.add_done_callback(finished)
        try:
            return {'data': await asyncio.wait_for(asyncio.shield(pending), timeout=35)}
        except asyncio.TimeoutError:
            raise HTTPException(504, '汇总仍可能在进行；请查看结果，不会自动重复收费调用')

    @router.post('/api/v2/tasks/{task_id}/report-summary/forget')
    async def forget_summary(task_id: str):
        """用户显式清除本任务模型附注；保留原始报告和不含正文的删除墓碑。"""
        if gate.locked():
            raise HTTPException(409, '请等待在途模型请求结束，再删除解读')
        service = service_provider()
        if service is None:
            raise HTTPException(503, '任务服务未就绪')
        try:
            store = service.tasks.store
            count = 0
            for entry in store.list_events(task_id):
                if not entry.event.event_type.startswith('report.summary.'):
                    continue
                ref = entry.event.payload_ref
                record = store.read_payload(ref)
                if record.status != 'available':
                    continue
                key = 'forget-' + hashlib.sha256(ref.encode()).hexdigest()[:32]
                store.delete_payload(task_id, ref, expected_version=store.get_task(task_id).version,
                    actor_type='user', actor_id='local-ui:report-summary', correlation_id=key,
                    idempotency_key=key, request_hash=hashlib.sha256(ref.encode()).hexdigest())
                count += 1
            return {'data': {'status': 'deleted', 'deleted_payloads': count}}
        except Exception as exc:
            _raise_task_error(exc)

    return router
