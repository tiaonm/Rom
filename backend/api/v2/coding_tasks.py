"""通用开发任务入口；会话鉴权由主应用统一执行。"""
import asyncio
from typing import Literal
from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from domain.sandbox import SandboxDenied
from services.coding_agent_service import CodingAgentService
from services.coding_workspace import MAX_FILES


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')


class CreateCodingRequest(StrictRequest):
    goal: str = Field(min_length=3, max_length=4000)
    profile: Literal['python', 'web']
    mode: Literal['new', 'existing', 'edit']
    target_path: str = Field(min_length=3, max_length=600)
    source_path: str = Field(default='', max_length=600)
    files: list[str] = Field(default_factory=list, max_length=MAX_FILES)
    allow_read: bool = Field(default=False, strict=True)


class StartCodingRequest(StrictRequest):
    plan_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    confirmed: bool = Field(default=False, strict=True)
    allow_cloud: bool = Field(default=False, strict=True)
    feedback: str = Field(default='', max_length=4000)


class ReviewCodingRequest(StrictRequest):
    review_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    confirmed: bool = Field(default=False, strict=True)


class PreviewFeedback(StrictRequest):
    revision: int = Field(ge=1)
    errors: list[str] = Field(max_length=10)


class DestinationRequest(ReviewCodingRequest):
    target_path: str = Field(min_length=3, max_length=600)


def create_coding_task_router(workspace_provider, settings_provider, *, service=None):
    router = APIRouter(tags=['coding-agent'])
    agent = service or CodingAgentService(workspace_provider, settings_provider)

    async def call(method, *args, **kwargs):
        try:
            return {'data': await asyncio.to_thread(method, *args, **kwargs)}
        except SandboxDenied as exc:
            raise HTTPException(409, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, '开发任务或文件不存在') from exc
        except (OSError, ValueError, TypeError) as exc:
            raise HTTPException(400, '路径、文件内容或任务状态无效：' + type(exc).__name__) from exc

    @router.get('/api/v2/coding/capabilities')
    async def capabilities():
        return await call(agent.capabilities)

    @router.get('/api/v2/coding/tasks')
    async def list_tasks():
        return await call(lambda: agent.store.list_tasks())

    @router.post('/api/v2/coding/tasks')
    async def create(request: CreateCodingRequest):
        return await call(agent.create, request.model_dump())

    @router.get('/api/v2/coding/tasks/{task_id}')
    async def get_task(task_id: str):
        return await call(agent.get, task_id)

    @router.post('/api/v2/coding/tasks/{task_id}/start')
    async def start(task_id: str, request: StartCodingRequest):
        return await call(agent.start, task_id, **request.model_dump())

    @router.post('/api/v2/coding/tasks/{task_id}/cancel')
    async def cancel(task_id: str):
        return await call(agent.cancel, task_id)

    @router.get('/api/v2/coding/tasks/{task_id}/preview')
    async def preview(task_id: str):
        return await call(agent.preview, task_id)

    @router.get('/api/v2/coding/tasks/{task_id}/evidence')
    async def download_evidence(task_id: str):
        result = await call(agent.download_evidence, task_id)
        return Response(result['data'], media_type='application/zip', headers={
            'Content-Disposition': 'attachment; filename="python-evidence.zip"', 'Cache-Control': 'no-store'})

    @router.post('/api/v2/coding/tasks/{task_id}/feedback')
    async def feedback(task_id: str, request: PreviewFeedback):
        return await call(agent.feedback, task_id, **request.model_dump())

    @router.post('/api/v2/coding/tasks/{task_id}/accept-preview')
    async def accept_preview(task_id: str, request: ReviewCodingRequest):
        return await call(agent.accept_preview, task_id, **request.model_dump())

    @router.post('/api/v2/coding/tasks/{task_id}/publish')
    async def publish(task_id: str, request: ReviewCodingRequest):
        return await call(agent.publish, task_id, **request.model_dump())

    @router.delete('/api/v2/coding/tasks/{task_id}')
    async def delete_history(task_id: str, request: ReviewCodingRequest):
        return await call(agent.archive, task_id, **request.model_dump())

    @router.post('/api/v2/coding/tasks/{task_id}/destination')
    async def destination(task_id: str, request: DestinationRequest):
        return await call(agent.destination, task_id, **request.model_dump())

    return router
