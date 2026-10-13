"""Trusted local UI intake; absent consent has zero file-body reads."""
import hashlib
import os
import psutil
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from services.repository_intake_service import RepositoryIntakeService
from api.v2.repository_evaluations import StartEvaluation, CancelEvaluation


class ProjectSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    root_path: str = Field(min_length=4, max_length=240)
    readable: list[str] = Field(min_length=1, max_length=128)
    writable: list[str] = Field(min_length=1, max_length=4)
    protected: list[str] = Field(min_length=1, max_length=128)
    executable: list[str] = Field(min_length=1, max_length=32)
    monitored: list[str] = Field(min_length=1, max_length=128)


class ProjectIntake(ProjectSelection):
    preview_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    confirmed: bool = Field(strict=True)
    tests_confirmed: bool = Field(strict=True)
    user_action_id: str = Field(pattern=r'^[A-Za-z0-9_-]{8,64}$')
    goal: str = Field(min_length=1, max_length=10000)


def create_repository_project_router(*, store_provider, internal_roots_provider, runtime_service=None):
    router = APIRouter(tags=['repository-projects'])

    def service():
        if os.environ.get('ASTRACORE_REPOSITORY_PROJECTS') != '1':
            raise HTTPException(409, 'LOCAL_PROJECT_INTAKE_DISABLED')
        store = store_provider()
        if store is None:
            raise HTTPException(503, 'TASK_LEDGER_UNAVAILABLE')
        return RepositoryIntakeService(store, internal_roots=internal_roots_provider())

    def call(method, *args, **kwargs):
        try:
            return {'data': method(*args, **kwargs)}
        except (ValueError, RuntimeError, PermissionError) as exc:
            code = str(exc)
            raise HTTPException(409, code if code.isascii() and code.replace('_', '').isalnum()
                else 'LOCAL_PROJECT_NOT_AVAILABLE') from exc

    def runtime():
        service()  # Feature gate applies to every run control as well as intake.
        if runtime_service is None:
            raise HTTPException(409, 'LOCAL_PROJECT_RUNTIME_UNAVAILABLE')
        return runtime_service

    @router.get('/api/v2/repository-projects/capabilities')
    def capabilities():
        return {'data': {'intake_enabled': os.environ.get('ASTRACORE_REPOSITORY_PROJECTS') == '1',
            'execution_enabled': runtime_service is not None and os.environ.get('ASTRACORE_REPOSITORY_PROJECTS') == '1',
            'publication_enabled': False, 'git_required': False}}

    @router.post('/api/v2/repository-projects/preview')
    def preview(request: ProjectSelection):
        return call(service().preview, **request.model_dump())

    @router.post('/api/v2/repository-projects/intake')
    def intake(request: ProjectIntake):
        principal = psutil.Process().username().casefold()
        issuer = 'local-ui:owner:' + hashlib.sha256(principal.encode()).hexdigest()[:32]
        return call(service().intake, **request.model_dump(), issuer=issuer)

    @router.get('/api/v2/repository-projects/{task_id}')
    def status(task_id: str):
        result = call(service().status, task_id)['data']
        if runtime_service is not None and result['status'] != 'awaiting_scope':
            result.update(call(runtime().get, task_id)['data'])
        return {'data': result}

    @router.get('/api/v2/repository-projects/{task_id}/run-preview')
    def run_preview(task_id: str):
        return call(runtime().project_preview, task_id, service())

    @router.post('/api/v2/repository-projects/{task_id}/run')
    def start(task_id: str, request: StartEvaluation):
        principal = psutil.Process().username().casefold()
        issuer = 'local-ui:owner:' + hashlib.sha256(principal.encode()).hexdigest()[:32]
        return call(runtime().start_project, task_id, service(), **request.model_dump(), issuer=issuer)

    @router.post('/api/v2/repository-projects/{task_id}/cancel')
    def cancel(task_id: str, request: CancelEvaluation):
        call(service().load, task_id)  # Cannot use this route to control an unrelated task.
        return call(runtime().cancel, task_id, **request.model_dump())

    @router.get('/api/v2/repository-projects/{task_id}/evidence')
    def evidence(task_id: str):
        call(service().load, task_id)
        return call(runtime().evidence, task_id)

    return router
