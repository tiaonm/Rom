"""复制/修改授权与执行授权分离的调度层；仅处理固定清单，没有 Shell 或自动合并。"""
import threading

from domain.execution_manifest import ExecutionManifest
from domain.sandbox import SandboxDenied
from runtime.appcontainer_backend import checked_tree
from runtime.python_runner_verifier import verify_result
from runtime.runner_evidence import persist_evidence
from services.report_understanding_service import redact_common_credentials


class RunnerBroker:
    def __init__(self, manager, execution_authority, backend):
        self.manager = manager
        self.authority = execution_authority
        self.backend = backend
        self._active = {}
        self._gate = threading.Lock()
        self._quarantined = False

    def _manifest(self, state, grant):
        policy = grant['policy']
        manifest = ExecutionManifest(
            task_id=grant['task_id'], run_id=state['run_id'], input_hashes=grant['files'],
            work_hashes=state['work_hashes'], writable_files=tuple(grant['writable']),
            runtime_sha256=self.backend.runtime_sha256, helper_sha256=self.backend.helper_sha256,
            timeout_seconds=min(policy['timeout_seconds'], 120), memory_mb=min(policy['memory_mb'], 512),
            max_output_bytes=min(policy['max_output_bytes'], 32768))
        manifest.validate()
        return manifest

    def _state(self, run_id):
        job = self.manager._job(run_id)
        state = self.manager._load(job)
        grant = self.manager.authority.verify(state['ticket'])
        if state['phase'] not in {'prepared', 'draft_ready'}:
            raise SandboxDenied('RUN_ALREADY_EXECUTED_CANCELLED_OR_INTERRUPTED')
        return job, state, grant

    def preview(self, run_id):
        job, state, grant = self._state(run_id)
        manifest = self._manifest(state, grant)
        self._check_copies(job, manifest)
        return {'manifest': manifest.payload(), 'manifest_sha256': manifest.digest(),
                'approval_required': True, 'simulation': False, 'original_project_modified': False,
                'backend_status': self.backend.readiness().status}

    def approve(self, run_id, manifest_sha256, *, confirmed=False):
        """可信 UI/CLI 宿主在展示完整 preview 后调用；不向模型注册此方法。"""
        job, state, grant = self._state(run_id)
        manifest = self._manifest(state, grant)
        self._check_copies(job, manifest)
        if manifest.digest() != manifest_sha256:
            raise SandboxDenied('MANIFEST_CHANGED_SINCE_PREVIEW')
        return self.authority.issue(manifest, confirmed=confirmed)

    @staticmethod
    def _check_copies(job, manifest):
        for folder, expected in (('input', manifest.input_hashes), ('work', manifest.work_hashes)):
            if checked_tree(job / folder, max_files=128, max_bytes=2097152) != expected:
                raise SandboxDenied('SNAPSHOT_OR_WORK_COPY_CHANGED')

    def _source_unchanged(self, grant):
        import hashlib
        from pathlib import Path
        try:
            return all(hashlib.sha256(self.manager._read(Path(grant['root']), name, 2097152)).hexdigest() == digest
                       for name, digest in grant['files'].items())
        except (OSError, SandboxDenied):
            return False

    def cancel(self, run_id):
        with self._gate:
            cancel = self._active.get(run_id)
            if cancel is not None:
                cancel.set()
                return {'run_id': run_id, 'status': 'cancellation_requested'}
        raise SandboxDenied('NO_ACTIVE_RUN_IN_THIS_BROKER')

    def execute(self, run_id, permit):
        job = self.manager._job(run_id)
        with self.manager._lock(job):
            _, state, grant = self._state(run_id)
            manifest = self._manifest(state, grant)
            approval = self.authority.verify(permit, manifest)
            self._check_copies(job, manifest)
            if not self._source_unchanged(grant):
                raise SandboxDenied('ORIGINAL_SCOPE_CHANGED_BEFORE_EXECUTION')
            if self.backend.readiness().status != 'candidate':
                raise SandboxDenied('ISOLATED_RUNNER_NOT_AVAILABLE')
            cancel = threading.Event()
            with self._gate:
                if self._active or self._quarantined:
                    raise SandboxDenied('RUNNER_BUSY_OR_REQUIRES_CLEANUP_REVIEW')
                self._active[run_id] = cancel
            try:
                self.manager.audit(grant['task_id'], run_id, 'execution_requested',
                                   {'manifest_sha256': manifest.digest(), 'approval_id': approval['approval_id']})
                state.update(phase='executing', manifest_sha256=manifest.digest())
                self.manager._save(job, state)  # 先持久化；崩溃重启后绝不自动重跑。
                try:
                    result = self.backend.execute_manifest(job, manifest, cancel)
                    input_ok = checked_tree(job / 'input', max_files=128, max_bytes=2097152) == manifest.input_hashes
                    work_ok = checked_tree(job / 'work', max_files=128, max_bytes=2097152) == manifest.work_hashes
                    evidence = verify_result(manifest, result, input_unchanged=input_ok, work_unchanged=work_ok,
                                             original_scope_unchanged=self._source_unchanged(grant))
                    persist_evidence(job, evidence)
                    if not result.get('native', {}).get('cleanup_verified') or not result.get('native', {}).get('profile_deleted'):
                        self._quarantined = True
                    details = {**evidence, 'stdout_excerpt': redact_common_credentials(result.get('stdout', ''))[:2000],
                               'stderr_excerpt': redact_common_credentials(result.get('stderr', ''))[:2000],
                               'logs_retained_in_task_copy': True}
                    self.manager.audit(grant['task_id'], run_id, 'execution_result', details)
                    state['phase'] = 'execution_complete'
                    state['evidence_sha256'] = evidence['evidence_sha256']
                    self.manager._save(job, state)
                    return evidence
                except Exception:
                    # 运行过与否不明时只保留现场；禁止自动重试、自动放权或自动写回。
                    self._quarantined = True
                    state['phase'] = 'execution_interrupted'
                    self.manager._save(job, state)
                    raise
            finally:
                with self._gate:
                    self._active.pop(run_id, None)
