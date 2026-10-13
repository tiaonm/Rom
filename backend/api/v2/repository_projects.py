"""Trusted local UI intake; absent consent has zero file-body reads."""
import hashlib
import os
import psutil
from typing import Literal
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from services.repository_intake_service import RepositoryIntakeService
from services.repository_publication_service import RepositoryPublicationService
from services.repository_recovery_service import RepositoryRecoveryService
from services.repository_approval_metrics import RepositoryApprovalMetrics
from services.repository_evidence_service import export_bundle, verify_bundle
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
    parent_task_id: str | None = Field(default=None, min_length=1, max_length=64)
    budget_increment: dict = Field(default_factory=dict)
    prepared_task_id: str | None = Field(default=None, min_length=1, max_length=64)


class PrepareIntake(ProjectSelection):
    goal: str = Field(min_length=1, max_length=10000)
    user_action_id: str = Field(pattern=r'^[A-Za-z0-9_-]{8,64}$')
    parent_task_id: str | None = Field(default=None, min_length=1, max_length=64)


class ReviewDecision(CancelEvaluation):
    review_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    confirmed: bool = Field(strict=True)


class RecoveryDecision(CancelEvaluation):
    recovery_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    confirmed: bool = Field(strict=True)


class RestoreDecision(CancelEvaluation):
    publication_id: str = Field(min_length=1, max_length=64)
    restore_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    confirmed: bool = Field(strict=True)


class AdoptReview(CancelEvaluation):
    confirmed: bool = Field(strict=True)


class AdoptPatch(AdoptReview):
    request_id: str = Field(min_length=1, max_length=128)
    receipt_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


class ExportEvidence(BaseModel):
    model_config = ConfigDict(extra='forbid')
    include_private: bool = Field(strict=True, default=False)


class ManualIncident(CancelEvaluation):
    approval_id: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=2000)


class PresentApproval(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: str = Field(pattern=r'^(intake|scope|publish|restore|renewal)$')
    summary_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    expires_at_ms: int = Field(strict=True)
    budget_increment: dict = Field(default_factory=dict)
    clarification: str = Field(default='', max_length=10000)
    publication_id: str | None = Field(default=None, min_length=1, max_length=64)
    context_mode: Literal['directory','repository'] = 'repository'


class ContinuationPreview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    budget_increment: dict = Field(default_factory=dict)
    clarification: str = Field(default='', max_length=10000)
    context_mode: Literal['directory','repository'] = 'repository'


class StartProject(StartEvaluation):
    context_mode: Literal['directory','repository'] = 'repository'


class ContinueProject(StartEvaluation):
    budget_increment: dict = Field(default_factory=dict)
    clarification: str = Field(default='', max_length=10000)
    context_mode: Literal['directory','repository'] = 'repository'


class DecideApproval(CancelEvaluation):
    approval_id: str = Field(min_length=1, max_length=64)
    decision: str = Field(pattern=r'^(approved|denied|revoked)$')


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
        except (ValueError, RuntimeError, OSError) as exc:
            code = str(exc)
            raise HTTPException(409, code if code.isascii() and code.replace('_', '').isalnum()
                else 'LOCAL_PROJECT_NOT_AVAILABLE') from exc

    def runtime():
        service()  # Feature gate applies to every run control as well as intake.
        if runtime_service is None:
            raise HTTPException(409, 'LOCAL_PROJECT_RUNTIME_UNAVAILABLE')
        return runtime_service

    def owner():
        principal = psutil.Process().username().casefold()
        return 'local-ui:owner:' + hashlib.sha256(principal.encode()).hexdigest()[:32]

    def controls(task_id, require_intake=True):
        current = runtime()
        call(current._initialize)
        intake = service()
        if require_intake: call(intake.load, task_id)
        else: call(current._budget.account_for_task, task_id)
        return current, intake

    @router.get('/api/v2/repository-projects/capabilities')
    def capabilities():
        return {'data': {'intake_enabled': os.environ.get('ASTRACORE_REPOSITORY_PROJECTS') == '1',
            'execution_enabled': runtime_service is not None and os.environ.get('ASTRACORE_REPOSITORY_PROJECTS') == '1',
            'publication_enabled': runtime_service is not None and os.environ.get('ASTRACORE_REPOSITORY_PROJECTS') == '1', 'git_required': False}}

    @router.post('/api/v2/repository-projects/preview')
    def preview(request: ProjectSelection):
        return call(service().preview, **request.model_dump())

    @router.post('/api/v2/repository-projects/prepare-intake')
    def prepare_intake(request: PrepareIntake):
        call(runtime()._initialize)
        return call(service().prepare, **request.model_dump(), issuer=owner())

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
    def run_preview(task_id: str, context_mode: Literal['directory','repository'] = 'repository'):
        return call(runtime().project_preview, task_id, service(),context_mode=context_mode)

    @router.post('/api/v2/repository-projects/{task_id}/run')
    def start(task_id: str, request: StartProject):
        principal = psutil.Process().username().casefold()
        issuer = 'local-ui:owner:' + hashlib.sha256(principal.encode()).hexdigest()[:32]
        return call(runtime().start_project, task_id, service(), **request.model_dump(), issuer=issuer)

    @router.post('/api/v2/repository-projects/{task_id}/resume-preview')
    def resume_preview(task_id: str, request: ContinuationPreview):
        current, intake = controls(task_id)
        return call(current.resume_preview, task_id, intake, **request.model_dump())

    @router.post('/api/v2/repository-projects/{task_id}/resume')
    def resume(task_id: str, request: ContinueProject):
        current, intake = controls(task_id)
        return call(current.resume_project, task_id, intake, **request.model_dump(), issuer=owner())

    @router.post('/api/v2/repository-projects/{task_id}/cancel')
    def cancel(task_id: str, request: CancelEvaluation):
        call(service().load, task_id)  # Cannot use this route to control an unrelated task.
        return call(runtime().cancel, task_id, **request.model_dump())

    @router.get('/api/v2/repository-projects/{task_id}/evidence')
    def evidence(task_id: str):
        call(service().load, task_id)
        return call(runtime().evidence, task_id)

    @router.get('/api/v2/repository-projects/{task_id}/review')
    def review(task_id: str):
        current, intake = controls(task_id)
        return call(RepositoryPublicationService(current._budget, intake, task_id=task_id).preview, task_id)

    @router.get('/api/v2/repository-projects/{task_id}/publication')
    def publication(task_id: str):
        current, intake = controls(task_id)
        return call(RepositoryPublicationService(current._budget, intake, task_id=task_id).latest, task_id)

    @router.post('/api/v2/repository-projects/{task_id}/publish')
    def publish(task_id: str, request: ReviewDecision):
        current, intake = controls(task_id)
        return call(RepositoryPublicationService(current._budget, intake, task_id=task_id).publish, task_id,
            **request.model_dump(), issuer=owner())

    @router.get('/api/v2/repository-projects/{task_id}/recovery')
    def recovery(task_id: str):
        current, intake = controls(task_id, False)
        return call(RepositoryRecoveryService(current._budget, intake, current.workspace_provider(), task_id=task_id).inspect, task_id)

    @router.post('/api/v2/repository-projects/{task_id}/reconcile')
    def reconcile(task_id: str, request: RecoveryDecision):
        current, intake = controls(task_id, False)
        return call(RepositoryRecoveryService(current._budget, intake, current.workspace_provider(), task_id=task_id).settle_unknown,
            task_id, **request.model_dump(), issuer=owner())

    @router.post('/api/v2/repository-projects/{task_id}/adopt-review')
    def adopt_review(task_id: str, request: AdoptReview):
        current, intake = controls(task_id)
        return call(RepositoryRecoveryService(current._budget, intake, current.workspace_provider(), task_id=task_id).adopt_review,
            task_id, **request.model_dump(), issuer=owner())

    @router.post('/api/v2/repository-projects/{task_id}/adopt-patch')
    def adopt_patch(task_id: str, request: AdoptPatch):
        current, intake = controls(task_id)
        return call(RepositoryRecoveryService(current._budget, intake, current.workspace_provider(), task_id=task_id).adopt_patch,
            task_id, **request.model_dump(), issuer=owner())

    @router.post('/api/v2/repository-projects/{task_id}/adopt-intake')
    def adopt_intake(task_id: str, request: AdoptPatch):
        current, intake = controls(task_id, False)
        return call(intake.recover, task_id, **request.model_dump(), issuer=owner())

    @router.get('/api/v2/repository-projects/{task_id}/restore-preview/{publication_id}')
    def restore_preview(task_id: str, publication_id: str):
        current, intake = controls(task_id)
        return call(RepositoryPublicationService(current._budget, intake, task_id=task_id).restore_preview, task_id, publication_id)

    @router.post('/api/v2/repository-projects/{task_id}/restore')
    def restore(task_id: str, request: RestoreDecision):
        current, intake = controls(task_id)
        return call(RepositoryPublicationService(current._budget, intake, task_id=task_id).restore, task_id,
            **request.model_dump(), issuer=owner())

    @router.post('/api/v2/repository-projects/{task_id}/evidence-bundle')
    def evidence_bundle(task_id: str, request: ExportEvidence):
        current, intake = controls(task_id, False)
        bundle = export_bundle(current._budget.store, task_id, **request.model_dump())
        return {'data': {'bundle': bundle, 'verification': verify_bundle(bundle)}}

    @router.get('/api/v2/repository-projects/{task_id}/approval-metrics')
    def approval_metrics(task_id: str):
        current, intake = controls(task_id, False)
        return call(RepositoryApprovalMetrics(current._budget, task_id=task_id).report, task_id, now_ms=current.now())

    @router.post('/api/v2/repository-projects/{task_id}/approval-incident')
    def approval_incident(task_id: str, request: ManualIncident):
        current, intake = controls(task_id, False)
        return call(RepositoryApprovalMetrics(current._budget, task_id=task_id).incident, task_id,
            approval_id=request.approval_id, incident_id=request.user_action_id,
            reason='user_annotation: ' + request.reason, now_ms=current.now())

    @router.post('/api/v2/repository-projects/{task_id}/approval-presented')
    def approval_presented(task_id: str, request: PresentApproval):
        current, intake = controls(task_id, request.kind != 'intake')
        if request.kind == 'publish':
            summary = call(RepositoryPublicationService(current._budget, intake, task_id=task_id).preview, task_id)['data']['review_sha256']
        elif request.kind == 'scope':
            summary = call(current.project_preview, task_id, intake,context_mode=request.context_mode)['data']['preview_sha256']
        elif request.kind == 'renewal':
            summary = call(current.resume_preview, task_id, intake, budget_increment=request.budget_increment,
                clarification=request.clarification,context_mode=request.context_mode)['data']['preview_sha256']
        elif request.kind == 'intake':
            summary = call(intake.pending_preview, task_id, issuer=owner())['data']['preview_sha256']
        elif request.kind == 'restore' and request.publication_id:
            summary = call(RepositoryPublicationService(current._budget, intake, task_id=task_id).restore_preview,
                task_id, request.publication_id)['data']['restore_sha256']
        else:
            raise HTTPException(409, 'APPROVAL_CARD_TYPE_NOT_AVAILABLE')
        if summary != request.summary_sha256 or not current.now() < request.expires_at_ms <= current.now() + 1800000:
            raise HTTPException(409, 'APPROVAL_CARD_CHANGED')
        from sqlalchemy import select
        from infrastructure.task_kernel_schema import repository_scope_grants as grants
        import json
        with current._budget.store.engine.connect() as connection:
            row = connection.execute(select(grants.c.body_json).where(grants.c.root_task_id == current._budget.account_for_task(task_id))
                .order_by(grants.c.version.desc())).scalar()
        body = json.loads(row) if row else {}
        if request.kind in ('scope','renewal'):
            body = {'model_id': current._model().model}
        origin = 'synthetic' if 'SCRIPTED' in body.get('provider_id', '') or 'SCRIPTED' in body.get('model_id', '') else (
            'real' if body.get('model_id') in ('deepseek-flash', 'deepseek-v4-flash') else 'unclassified')
        return call(RepositoryApprovalMetrics(current._budget, task_id=task_id).present, task_id,
            **request.model_dump(exclude={'budget_increment', 'clarification', 'publication_id','context_mode'}),
            issuer=owner(), origin=origin, now_ms=current.now())

    @router.post('/api/v2/repository-projects/{task_id}/approval-decision')
    def approval_decision(task_id: str, request: DecideApproval):
        current, intake = controls(task_id, False)
        from sqlalchemy import select
        from infrastructure.task_kernel_schema import repository_control_commands as commands
        import json
        with current._budget.store.engine.connect() as connection:
            card = connection.execute(select(commands.c.result_json).where(commands.c.root_task_id == current._budget.account_for_task(task_id),
                commands.c.user_action_id == request.approval_id, commands.c.kind == 'present')).scalar_one_or_none()
        if card is None: raise HTTPException(409, 'APPROVAL_CARD_NOT_ACKNOWLEDGED')
        return call(RepositoryApprovalMetrics(current._budget, task_id=task_id).decide, task_id, json.loads(card),
            decision=request.decision, user_action_id=request.user_action_id, issuer=owner(), now_ms=current.now())

    return router
