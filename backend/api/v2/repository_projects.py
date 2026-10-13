"""Trusted local UI intake; absent consent has zero file-body reads."""
import hashlib
import os
import psutil
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from services.repository_intake_service import RepositoryIntakeService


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


def create_repository_project_router(*, store_provider, internal_roots_provider):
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

    @router.get('/api/v2/repository-projects/capabilities')
    def capabilities():
        return {'data': {'intake_enabled': os.environ.get('ASTRACORE_REPOSITORY_PROJECTS') == '1',
            'execution_enabled': False, 'publication_enabled': False, 'git_required': False}}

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
        return call(service().status, task_id)

    return router
