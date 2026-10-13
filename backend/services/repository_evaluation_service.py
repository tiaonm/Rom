"""Shared bounded runner for the pinned evaluation and consented local projects.

Restart freezes prior accounts and never resumes a model request. Recovery
reconciliation and independently approved publication remain Milestone B work.
"""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import secrets
import threading
import time

from sqlalchemy import select

from config import settings
from domain.repository_budget import BudgetError, vector
from domain.repository_snapshot import RepositorySnapshot, encoded, digest
from domain.task_kernel import Task, TaskStatus, new_uuid7, transition_task
from infrastructure.repository_authorization_store import RepositoryAuthorizationStore, TOOL_VERSIONS
from infrastructure.repository_budget_store import RepositoryBudgetStore, canonical
from infrastructure.repository_lifecycle_store import RepositoryLifecycleStore
from infrastructure.task_kernel_schema import (repository_budget_accounts as accounts, repository_task_projections as profiles,
    repository_control_commands as commands)
from integrations.repository_model import RepositoryDeepSeekClient
from runtime.appcontainer_backend import AppContainerPythonBackend
from services.repository_agent_loop import RepositoryAgentLoop
from services.repository_evaluation_tester import RepositoryEvaluationTester
from services.repository_invocations import RepositoryInvocations

GOAL = 'Investigate and repair the one defect exposed by the frozen original tests. Preserve the public API and all tests.'


def evaluation_snapshot():
    # Never open *.reference.json or send the historical upstream repair.
    catalog_root = Path(__file__).resolve().parents[1] / 'tests/fixtures/repository_agent'
    catalog = json.loads((catalog_root / 'stringcase.json').read_text(encoding='utf-8'))
    lock = json.loads((catalog_root / 'catalog.lock.json').read_text(encoding='utf-8'))
    source_hash = digest(encoded(catalog))
    if source_hash != lock['stringcase']['catalog_sha256']:
        raise ValueError('FROZEN_CATALOG_CHANGED')
    files = {**catalog['files'], **catalog['adapters']}
    snapshot = RepositorySnapshot.create({n: s.encode() for n, s in files.items()},
        writable=catalog['writable'], protected=catalog['protected'],
        executable=[name for name in files if name.endswith('.py')], source_digest=source_hash)
    acceptance = digest(encoded({'source_commit': catalog['source_commit'], 'tests_commit': catalog['tests_commit'],
        'protected': {f.file_id: f.sha256 for f in snapshot.files if f.file_id in snapshot.protected}}))
    return snapshot, acceptance


class RepositoryEvaluationService:
    def __init__(self, *, store_provider, workspace_provider, settings_provider):
        self.store_provider, self.workspace_provider, self.settings_provider = store_provider, workspace_provider, settings_provider
        self._lock = threading.Lock()
        self._init_lock = threading.Lock()
        self._runs = {}
        self._budget, self._authorization = None, None
        self._lifecycle = None

    def _initialize(self):
        with self._init_lock:
            self._initialize_locked()

    def _initialize_locked(self):
        if self._budget is not None:
            return
        store = self.store_provider()
        if store is None:
            raise ValueError('TASK_LEDGER_UNAVAILABLE')
        budget = RepositoryBudgetStore(store)
        lifecycle = RepositoryLifecycleStore(budget)
        with store.engine.connect() as connection:
            roots = connection.execute(select(accounts.c.root_task_id)).scalars().all()
        for root in roots:
            try:
                budget.freeze_for_recovery(root, now_ms=self.now())
            except BudgetError:
                if budget.snapshot(root, now_ms=self.now())['blocked_reason'] != 'clock_rollback':
                    raise
                # The durable clock fence was recorded. Keep recovery readable;
                # no further writes may use this untrusted earlier timestamp.
                continue
            with store.engine.connect() as connection:
                profile = connection.execute(select(profiles).where(profiles.c.task_id == root)).mappings().one_or_none()
            if profile and profile['state'] not in ('saved', 'cancelled', 'execution_failed', 'source_conflict', 'publish_interrupted'):
                view = budget.recovery_view(root, now_ms=self.now())
                unknown = any(op['state'] == 'unknown' for op in view['operations']) or view['blocked_reason'] == 'clock_rollback'
                if profile['state'] == 'publishing':
                    target = 'publish_interrupted'
                elif profile['state'] == 'cancelling' and not unknown:
                    target = 'cancelled'
                else:
                    target = 'needs_verification' if unknown or profile['state'] in ('preparing', 'cancelling') else 'needs_authorization'
                if target != profile['state']:
                    lifecycle.transition(root, target, expected_version=profile['version'],
                        reason_code='PROCESS_RESTART_NO_AUTOMATIC_RESUME', now_ms=self.now())
        self._authorization = RepositoryAuthorizationStore(budget, secrets.token_bytes(32))
        self._lifecycle = lifecycle
        self._budget = budget

    @staticmethod
    def now():
        return int(time.time() * 1000)

    def _model(self):
        configured = self.settings_provider()
        if configured.get('provider') != 'deepseek':
            raise ValueError('CONFIGURED_PROVIDER_NOT_SUPPORTED_BY_EVALUATION')
        return RepositoryDeepSeekClient(api_key=settings.deepseek.api_key, model=configured['model'],
                                        base_url=settings.deepseek.base_url)

    def preview(self):
        snapshot, acceptance = evaluation_snapshot()
        return self._preview(snapshot, acceptance, GOAL, 'milestone-a-stringcase-v1')

    def _preview(self, snapshot, acceptance, goal, evaluation):
        provider = self._model().preview()
        backend = AppContainerPythonBackend.from_environment()
        ready = backend.readiness()
        value = {'evaluation': evaluation, 'goal': goal, 'context_mode': 'directory',
            'catalog': snapshot.catalog(), 'resource_manifest_sha256': snapshot.manifest_sha256,
            'acceptance_manifest_sha256': acceptance, 'provider': provider,
            'backend': {'name': backend.name, 'status': ready.status,
                        'helper_sha256': backend.helper_sha256, 'runtime_sha256': backend.runtime_sha256,
                        'network': False, 'child_processes': False, 'per_job_preflight_required': True,
                        'test_timeout_seconds': 30, 'memory_mb': 512},
            'limits': vector({'model_requests': 20, 'rounds': 20, 'tool_calls': 40,
                'source_read_bytes': 2097152, 'context_bytes': 2097152, 'model_output_bytes': 1048576,
                'tool_output_bytes': 1048576, 'evidence_bytes': 16777216, 'tool_time_ms': 600000,
                'test_time_ms': 180000, 'elapsed_ms': 1800000, 'cost_microunits': 1000000}),
            'disclosure': 'Only the selected public catalog, stated goal, host rules and bounded test results may be sent to DeepSeek.',
            'original_write_back': False, 'on_interrupt': 'stop_and_hold_unknown_no_automatic_resume',
            'phase3_complete': False}
        return {**value, 'preview_sha256': digest(encoded(value))}

    def project_preview(self, root, intake):
        snapshot, source, row = intake.load(root)
        payload = intake.store.read_payload(intake.store.get_task(root).goal_payload_ref)
        if payload.status != 'available' or payload.content is None or digest(payload.content) != payload.payload_hash:
            raise ValueError('PROJECT_GOAL_UNAVAILABLE')
        value = self._preview(snapshot, row['acceptance_sha256'], payload.content.decode(), 'local-project-v1')
        value.pop('preview_sha256')
        value.update(task_id=root, source_monitor={'file_names': source['H'],
            'maximum_source_bytes_per_operation': sum(len(s.encode()) for s in source['original'].values()),
            'locks_held_through_operation': True, 'time_reserved_ms': 30000},
            baseline_requirement='exactly_one_failure_in_user_confirmed_existing_tests',
            disclosure='The stated goal, selected R files, host rules and bounded test results may be sent to DeepSeek. '
                       'Absolute project paths and H-only files stay local.',
            preparation_usage_retained=True, runtime_deadline_starts_at_confirmation=True)
        return {**value, 'preview_sha256': digest(encoded(value))}

    def start_project(self, root, intake, *, preview_sha256, confirmed, allow_cloud, user_action_id, issuer):
        if confirmed is not True or allow_cloud is not True:
            raise ValueError('EXPLICIT_SCOPE_COST_AND_DISCLOSURE_CONFIRMATION_REQUIRED')
        with self._lock:
            self._initialize()
            with self._budget.store.engine.connect() as connection:
                previous = connection.execute(select(commands).where(commands.c.root_task_id == root,
                    commands.c.user_action_id == user_action_id)).mappings().one_or_none()
            if previous:
                payload = self._budget.store.read_payload(previous['payload_ref'])
                if payload.status != 'available' or payload.content is None or digest(payload.content) != payload.payload_hash:
                    raise ValueError('PROJECT_START_EVIDENCE_UNAVAILABLE')
                command = json.loads(payload.content)['details']['command']
                if (previous['kind'] != 'grant' or command.get('initial_preview_sha256') != preview_sha256
                        or command['grant']['issuer'] != issuer):
                    raise ValueError('USER_ACTION_CONFLICT')
                return self.get(root)  # Durable replay never starts another thread.
            if any(entry['thread'].is_alive() for entry in self._runs.values()):
                raise ValueError('ONE_EVALUATION_AT_A_TIME')
            preview = self.project_preview(root, intake)
            if preview['preview_sha256'] != preview_sha256:
                raise ValueError('PREVIEW_CHANGED')
            if not preview['provider']['credential_present'] or preview['backend']['status'] != 'candidate':
                raise ValueError('MODEL_OR_ISOLATION_UNAVAILABLE')
            snapshot, source, row = intake.load(root)
            model, now = self._model(), self.now()
            with self._budget.store.engine.connect() as connection:
                account = dict(self._budget._account(connection, root))
            deadline = now + preview['limits']['elapsed_ms']
            account.update(limits_json=canonical(preview['limits']), deadline_ms=deadline)
            grant = self._authorization.issue_grant(root, {'profile': 'repository-agent-v1',
                'resource_manifest_sha256': snapshot.manifest_sha256, 'tool_versions': TOOL_VERSIONS,
                'provider_id': 'deepseek', 'model_id': model.model, 'endpoint_config_digest': model.endpoint_digest,
                'disclosure_policy': {'mode': 'cloud', 'allow_external': True, 'file_ids': [f.file_id for f in snapshot.files]},
                'acceptance_manifest_sha256': row['acceptance_sha256'],
                'budget_policy_sha256': self._authorization.budget_policy(account), 'expires_at': deadline,
                'issuer': issuer, 'user_action_id': user_action_id}, now_ms=now,
                initial_limits=preview['limits'], initial_preview_sha256=preview_sha256)
            return self._launch(root, snapshot, row['acceptance_sha256'], preview['goal'], model, grant,
                user_action_id, preview_sha256, source_guard=lambda: intake.guard_source(source),
                source_read_bound=preview['source_monitor']['maximum_source_bytes_per_operation'])

    def _transition(self, root, target):
        store = self._budget.store
        task = store.get_task(root)
        updated = transition_task(task, target, expected_version=task.version)
        store.commit_task(updated, expected_version=task.version, event_type='task.repository_evaluation.' + target.value,
            actor_type='system', actor_id='repository-evaluation', correlation_id=root,
            idempotency_key=new_uuid7(), request_hash=digest(encoded({'version': task.version, 'target': target.value})))

    def start(self, *, preview_sha256, confirmed, allow_cloud, user_action_id, issuer):
        if confirmed is not True or allow_cloud is not True:
            raise ValueError('EXPLICIT_SCOPE_COST_AND_DISCLOSURE_CONFIRMATION_REQUIRED')
        with self._lock:
            self._initialize()
            replay = self._budget.store.replay_idempotency('task.create',
                'repository-evaluation:' + user_action_id, preview_sha256)
            if replay is not None:
                return self.get(replay.task.task_id)
            for root, entry in self._runs.items():
                if entry['user_action_id'] == user_action_id:
                    if entry['preview_sha256'] != preview_sha256:
                        raise ValueError('USER_ACTION_CONFLICT')
                    return self.get(root)
            if any(entry['thread'].is_alive() for entry in self._runs.values()):
                raise ValueError('ONE_EVALUATION_AT_A_TIME')
            preview = self.preview()
            if preview['preview_sha256'] != preview_sha256:
                raise ValueError('PREVIEW_CHANGED')
            if not preview['provider']['credential_present'] or preview['backend']['status'] != 'candidate':
                raise ValueError('MODEL_OR_ISOLATION_UNAVAILABLE')
            snapshot, acceptance = evaluation_snapshot()
            root, now = new_uuid7(), self.now()
            store = self._budget.store
            store.create_task(Task(task_id=root, goal_payload_ref='goal:' + root), GOAL.encode(),
                actor_type='user', actor_id=issuer, correlation_id=root,
                idempotency_key='repository-evaluation:' + user_action_id, request_hash=preview_sha256)
            self._transition(root, TaskStatus.PLANNING)
            self._budget.open_account(root, preview['limits'], currency='USD', now_ms=now)
            self._lifecycle.attach(root, snapshot.checkpoint_id, now_ms=now)
            self._profile_transition(root, 'awaiting_scope')
            with self._budget._transaction(root, self.now()) as connection:
                policy = self._authorization.budget_policy(self._budget._account(connection, root))
                self._budget._record(connection, root, 'agent.evaluation.confirmed',
                    {'user_action_id': user_action_id, 'issuer': issuer, 'preview': preview})
            model = self._model()
            grant = self._authorization.issue_grant(root, {'profile': 'repository-agent-v1',
                'resource_manifest_sha256': snapshot.manifest_sha256, 'tool_versions': TOOL_VERSIONS,
                'provider_id': 'deepseek', 'model_id': model.model, 'endpoint_config_digest': model.endpoint_digest,
                'disclosure_policy': {'mode': 'cloud', 'allow_external': True, 'file_ids': [f.file_id for f in snapshot.files]},
                'acceptance_manifest_sha256': acceptance, 'budget_policy_sha256': policy, 'expires_at': now + 1800000,
                'issuer': issuer, 'user_action_id': user_action_id}, now_ms=self.now())
            return self._launch(root, snapshot, acceptance, GOAL, model, grant, user_action_id, preview_sha256)

    def _launch(self, root, snapshot, acceptance, goal, model, grant, user_action_id, preview_sha256,
                *, source_guard=None, source_read_bound=0):
        tester = RepositoryEvaluationTester(AppContainerPythonBackend.from_environment(),
            Path(self.workspace_provider()) / root, root,
            **({'local_project': True} if source_guard is not None else {}))
        loop = None

        def facts():
            current = self._model()
            return {'resource_manifest_sha256': loop.snapshot.manifest_sha256,
                'checkpoint_id': loop.snapshot.checkpoint_id, 'provider_id': 'deepseek', 'model_id': current.model,
                'endpoint_config_digest': current.endpoint_digest, 'acceptance_manifest_sha256': acceptance,
                'backend_identity': tester.backend.name, 'facts_sha256': digest(encoded(tester.facts()))}

        invocations = RepositoryInvocations(root=root, budget=self._budget, authorization=self._authorization,
                                            grant=grant, facts_provider=facts, source_guard=source_guard, source_read_bound=source_read_bound)
        loop = RepositoryAgentLoop(snapshot=snapshot, invocations=invocations, model=model, tester=tester, goal=goal)
        self._profile_transition(root, 'running')
        finished = threading.Event()

        def run():
            result = loop.run()
            try:
                if invocations.cancel.is_set():
                    view = self._budget.recovery_view(root, now_ms=self.now())
                    loop.status = 'needs_verification' if any(op['state'] == 'unknown' for op in view['operations']) else 'cancelled'
                    result = loop.summary()
                evidence_ref = None
                if result['status'] == 'awaiting_review':
                    evidence_ref = next(item['receipt']['payload_ref'] for item in reversed(result['trace'])
                        if item.get('tool') == 'tests.run')
                committed = self._profile_transition(root, result['status'], evidence_ref=evidence_ref,
                    reason_code='LOOP_FINISHED', details=result, completion_event='agent.evaluation.finished', prefer_cancel=True)
                loop.status = committed['state']
            except Exception:
                loop.status, loop.reason = 'needs_verification', 'FINAL_LEDGER_WRITE_FAILED'
            finally:
                finished.set()

        thread = threading.Thread(target=run, daemon=True, name='repository-evaluation')
        self._runs[root] = {'loop': loop, 'thread': thread, 'invocations': invocations,
                            'user_action_id': user_action_id, 'preview_sha256': preview_sha256, 'finished': finished}
        thread.start()
        return self.get(root)

    def _profile_transition(self, root, target, **kwargs):
        from infrastructure.task_event_store import ProjectionVersionConflict
        for attempt in range(3):
            profile = self._lifecycle.get(root)
            try:
                return self._lifecycle.transition(root, target, expected_version=profile['version'], now_ms=self.now(), **kwargs)
            except ProjectionVersionConflict:
                if attempt == 2:
                    raise

    def get(self, root):
        self._initialize()
        entry = self._runs.get(root)
        if entry:
            result = entry['loop'].summary()
            if result['status'] not in ('ready', 'running') and not entry['finished'].is_set():
                result['status'], result['reason'] = 'finalizing', None
            if entry['finished'].is_set():
                profile = self._lifecycle.get(root)
                if profile['state'] not in ('running', 'cancelling', 'preparing', 'awaiting_scope'):
                    # A cancellation may commit after the runner computed its
                    # summary. The committed projection wins over stale memory.
                    result['status'] = profile['state']
        else:
            self._budget.store.get_task(root)
            with self._budget.store.engine.connect() as connection:
                profile = connection.execute(select(profiles).where(profiles.c.task_id == root)).mappings().one_or_none()
            result = {'status': profile['state'] if profile else 'needs_verification',
                      'reason': profile['reason_code'] if profile else 'LEGACY_EVALUATION_REQUIRES_VERIFICATION',
                      'checkpoint_id': profile['checkpoint_id'] if profile else None,
                      'cancel_requested': bool(profile['cancel_requested']) if profile else False,
                      'phase3_complete': False, 'published': False}
        recovery = self._budget.recovery_view(root, now_ms=self.now())
        if recovery['blocked_reason'] == 'clock_rollback' and result['status'] not in ('cancelled', 'saved'):
            result.update(status='needs_verification', reason='CLOCK_ROLLBACK')
        return {'task_id': root, **result, 'budget': self._budget.snapshot(root, now_ms=self.now()), 'recovery': recovery}

    def cancel(self, root, *, user_action_id):
        entry = self._runs.get(root)
        if entry is None:
            raise ValueError('NO_ACTIVE_EVALUATION_IN_THIS_PROCESS')
        if entry['finished'].is_set():
            raise ValueError('EVALUATION_ALREADY_FINISHED')
        entry['invocations'].revoke(user_action_id=user_action_id)
        # Dispatch is already durably fenced before this presentation transition.
        profile = self._lifecycle.get(root)
        if profile['state'] == 'running':
            from infrastructure.task_event_store import ProjectionVersionConflict
            try:
                self._lifecycle.transition(root, 'cancelling', expected_version=profile['version'],
                    reason_code='USER_CANCELLED', now_ms=self.now())
            except ProjectionVersionConflict:
                # The result transaction may have advanced the checkpoint while
                # cancellation was being committed. The grant is already fenced.
                profile = self._lifecycle.get(root)
                if profile['state'] == 'running':
                    self._lifecycle.transition(root, 'cancelling', expected_version=profile['version'],
                        reason_code='USER_CANCELLED', now_ms=self.now())
        elif profile['state'] == 'awaiting_review':
            # Candidate finalization won the transaction race, but this cancel
            # was accepted before its response. Cancel the candidate explicitly.
            self._profile_transition(root, 'cancelled', reason_code='USER_CANCELLED')
            entry['loop'].status, entry['loop'].reason = 'cancelled', 'AUTHORIZATION_REVOKED'
        return self.get(root)

    def evidence(self, root):
        self._initialize()
        entry = self._runs.get(root)
        if entry and not entry['finished'].is_set():
            raise ValueError('EVALUATION_EVIDENCE_NOT_FINAL')
        store = self._budget.store
        result = {'task_id': root, 'chain_valid': store.verify_chain(root).valid, 'phase3_complete': False,
                  'events': [], 'operation_results': []}
        for row in store.list_events(root):
            event = asdict(row.event)
            event['occurred_at'] = event['occurred_at'].isoformat()
            payload = store.read_payload(row.event.payload_ref) if row.event.payload_ref else None
            result['events'].append({'event': event, 'envelope_hash': row.envelope_hash,
                'payload': payload.content.decode('utf-8') if payload and payload.content else None})
            if row.event.event_type == 'agent.operation.result' and payload and payload.content:
                details = json.loads(payload.content)
                for ref in details.get('evidence_refs', []):
                    artifact = store.read_payload(ref)
                    if artifact.task_id != root:
                        raise ValueError('EVIDENCE_ROOT_MISMATCH')
                    result['operation_results'].append({'payload_ref': ref, 'status': artifact.status,
                        'payload_sha256': artifact.payload_hash,
                        'payload': json.loads(artifact.content) if artifact.content else None})
        return result
