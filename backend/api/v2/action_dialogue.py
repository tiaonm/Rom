"""对话候选接口：用户输入只形成草案，模型没有队列或审批依赖。"""
import asyncio
import time
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

from api.v2.pdf_organizer import local_owner
from api.v2.planner import cloud_client
from api.v2.tasks import _raise_task_error
from integrations.model_clients import OllamaClient
from services.plan_candidate_service import PlanningContext
from services.planner_generation_service import PlannerGenerationService


class DialogueSelections(BaseModel):
    model_config = ConfigDict(extra='forbid')
    template_id: Literal['application.launch', 'file.organize', 'materials.digest', 'project.inspect'] | None = None
    allow_read: bool | None = Field(default=None, strict=True)
    application_id: str | None = Field(default=None, max_length=96)
    root_path: str | None = Field(default=None, max_length=1024)
    date_source: Literal['filename', 'modified_time'] | None = None
    missing_policy: Literal['skip', 'stop'] | None = None
    conflict_policy: Literal['skip', 'stop'] | None = None


class DialogueTurn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: str = Field(default='', max_length=4000)
    token: str | None = Field(default=None, max_length=160000)
    selections: DialogueSelections = Field(default_factory=DialogueSelections)
    use_model: bool = Field(default=False, strict=True)
    allow_cloud: bool = Field(default=False, strict=True)
    conversation_id: str | None = Field(default=None, pattern=r'^chat-[A-Za-z0-9_-]{8,80}$')


class DialogueConfirm(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: str = Field(min_length=20, max_length=160000)


def create_action_dialogue_router(*, service, settings_provider, history_provider=lambda: None):
    router = APIRouter(tags=['action-dialogue-v2'])
    gate = asyncio.Lock()
    model_calls = {}

    @router.post('/api/v2/action-dialogue/turn')
    async def turn(request: DialogueTurn):
        try:
            result = await asyncio.to_thread(service.turn, request.text, request.token,
                request.selections.model_dump(exclude_none=True))
            if request.use_model and result.get('status') == 'preview_ready':
                if result['template_id'] in {'materials.digest', 'project.inspect'}:
                    raise ValueError('报告先在本机完成；模型解读需另行明确许可，不使用应用/文件规划器')
                draft = service.tickets.verify(result['token'])
                if draft.get('model_calls', 0) >= 1:
                    raise ValueError('本草案的模型调用预算已用完；可直接核对确定性方案或重新提出任务')
                # 服务端计数阻止旧签名票据回放重复付费；到期清理并限制容量。
                for key in list(model_calls):
                    if model_calls[key] < time.time() - 1800:
                        del model_calls[key]
                if draft['id'] in model_calls or len(model_calls) >= 512:
                    raise ValueError('模型调用预算已用完，请核对现有方案')
                config = settings_provider()
                if config['provider'] == 'deepseek':
                    if not request.allow_cloud:
                        raise ValueError('请勾选本次允许发送目标和操作范围到 DeepSeek')
                    client = cloud_client(config['model'])
                else:
                    from urllib.parse import urlsplit
                    url = urlsplit(config['ollama_base_url'])
                    if url.scheme != 'http' or url.hostname not in {'127.0.0.1', 'localhost', '::1'} or url.username or url.password:
                        raise ValueError('仅支持本机 Ollama 地址')
                    client = OllamaClient(config['ollama_base_url'], config['model'], timeout_seconds=30)
                if gate.locked():
                    raise HTTPException(429, '已有模型请求，请稍后重试')
                await gate.acquire()
                model_calls[draft['id']] = time.time()
                p = draft['preview']['intent']
                context = PlanningContext(draft['id'], 1,
                    (p['application_id'],) if 'application_id' in p else (), p.get('root_path'),
                    tuple((m['source'], m['destination']) for m in p.get('moves', [])))
                pending = asyncio.create_task(asyncio.to_thread(PlannerGenerationService(client).generate, draft['goal'], context))
                def finished(future):
                    gate.release()
                    if not future.cancelled():
                        future.exception()
                pending.add_done_callback(finished)
                draft['model_calls'] = 1
                result['token'] = service.tickets.sign(draft)
                try:
                    result['model'] = await asyncio.wait_for(asyncio.shield(pending), 35)
                except asyncio.TimeoutError:
                    result['model'] = {'status': 'unavailable', 'reason': 'MODEL_TIMEOUT'}
                # 即使模型提出不同内容，也不能替换用户看到的确定性文件清单和参数。
            history = history_provider()
            if result.get('handled') and request.conversation_id and request.text and history:
                await asyncio.to_thread(history.save_interaction, {'session_id': request.conversation_id,
                    'user_input': request.text, 'ai_response': result['message'], 'quality_score': 1.0})
            return {'data': result}
        except HTTPException:
            raise
        except (OSError, ValueError) as exc:
            raise HTTPException(400, str(exc) if isinstance(exc, ValueError) else '无法读取目录，请检查权限和文件状态')

    @router.post('/api/v2/action-dialogue/confirm')
    async def confirm(request: DialogueConfirm):
        try:
            result = await asyncio.to_thread(service.confirm, request.token, local_owner())
        except Exception as exc:
            _raise_task_error(exc)
        return {'data': result}

    return router
