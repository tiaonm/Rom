"""Authenticated local-owner evaluation controls; no model-visible authority API."""
import hashlib
import psutil
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from services.repository_evaluation_service import RepositoryEvaluationService


class StartEvaluation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    preview_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    confirmed: bool = Field(strict=True)
    allow_cloud: bool = Field(strict=True)
    user_action_id: str = Field(pattern=r'^[A-Za-z0-9_-]{8,64}$')


class CancelEvaluation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user_action_id: str = Field(pattern=r'^[A-Za-z0-9_-]{8,64}$')


def create_repository_evaluation_router(*, store_provider, workspace_provider, settings_provider, runtime_service=None):
    router = APIRouter(tags=['repository-evaluation'])
    service = runtime_service or RepositoryEvaluationService(store_provider=store_provider, workspace_provider=workspace_provider,
                                          settings_provider=settings_provider)

    def call(function, *args, **kwargs):
        try:
            return {'data': function(*args, **kwargs)}
        except (ValueError, RuntimeError) as exc:
            # Only host-defined fixed error codes leave the control adapter.
            code = str(exc)
            raise HTTPException(409, code if code.isascii() and code.replace('_', '').isalnum() else 'EVALUATION_NOT_AVAILABLE') from exc

    @router.get('/api/v2/repository-evaluations/preview')
    def preview():
        return call(service.preview)

    @router.post('/api/v2/repository-evaluations')
    def start(request: StartEvaluation):
        principal = psutil.Process().username().casefold()
        issuer = 'local-ui:owner:' + hashlib.sha256(principal.encode()).hexdigest()[:32]
        return call(service.start, **request.model_dump(), issuer=issuer)

    @router.get('/api/v2/repository-evaluations/{task_id}')
    def status(task_id: str):
        return call(service.get, task_id)

    @router.post('/api/v2/repository-evaluations/{task_id}/cancel')
    def cancel(task_id: str, request: CancelEvaluation):
        return call(service.cancel, task_id, **request.model_dump())

    @router.get('/api/v2/repository-evaluations/{task_id}/evidence')
    def evidence(task_id: str):
        return call(service.evidence, task_id)

    return router
