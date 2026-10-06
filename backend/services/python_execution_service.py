"""固定 Python 测试闭环：完整只读快照、用户确认、LPAC Runner、独立证据。"""
import hashlib
import json
from pathlib import Path
import secrets
import threading

from domain.execution_manifest import ExecutionAuthority, protected_test
from domain.sandbox import SandboxAuthority, SandboxDenied
from infrastructure.report_annotation_store import ReportAnnotationStore
from infrastructure.sandbox_audit_store import SandboxAuditStore
from runtime.appcontainer_backend import AppContainerPythonBackend
from services.runner_broker import RunnerBroker
from services.sandbox_manager import SandboxManager


class PythonExecutionService:
    def __init__(self, provider, workspace_provider):
        self.provider = provider
        self.workspace_provider = workspace_provider
        self.copy_authority = SandboxAuthority(secrets.token_bytes(32))
        self.execution_authority = ExecutionAuthority(secrets.token_bytes(32))
        self.backend = AppContainerPythonBackend.from_environment()
        self._brokers = {}
        self._broker_lock = threading.Lock()

    def _service(self):
        service = self.provider()
        if service is None:
            raise SandboxDenied('TASK_SERVICE_UNAVAILABLE')
        return service

    def _manager(self, service):
        root = Path(self.workspace_provider()).resolve()
        root.mkdir(parents=True, exist_ok=True)
        return SandboxManager(root, self.copy_authority, SandboxAuditStore(service.tasks.store).record)

    @staticmethod
    def _source_and_proposal(service, task_id, proposal_ref):
        store = service.tasks.store
        proposal = ReportAnnotationStore(store).latest(task_id)
        report = service.snapshot(task_id).get('report_result')
        if (not proposal or proposal.get('payload_ref') != proposal_ref or proposal.get('status') != 'proposal_ready'
                or not report or report.get('verification') != 'passed' or report.get('dry_run')
                or proposal.get('source_payload_ref') != report.get('payload_ref')):
            raise SandboxDenied('草案或报告已变化，请重新查看并确认')
        record = store.read_payload(report['payload_ref'])
        if record.status != 'available' or record.content is None or hashlib.sha256(record.content).hexdigest() != record.payload_hash:
            raise SandboxDenied('SOURCE_UNAVAILABLE')
        source = json.loads(record.content)
        if source.get('tool_id') != 'project.inspect' or not isinstance(source.get('sources'), list):
            raise SandboxDenied('PROJECT_REPORT_REQUIRED')
        edits = proposal.get('edits')
        if not isinstance(edits, list) or not 1 <= len(edits) <= 4:
            raise SandboxDenied('PROPOSAL_EDIT_BUDGET')
        files = {}
        for item in source['sources']:
            path = item.get('path') if isinstance(item, dict) else None
            digest = item.get('sha256') if isinstance(item, dict) else None
            if isinstance(path, str) and path.endswith('.py') and isinstance(digest, str):
                files[path] = digest
        if not 1 <= len(files) <= 32:
            raise SandboxDenied('PYTHON_SNAPSHOT_BUDGET')
        writable = []
        for edit in edits:
            path = edit.get('path') if isinstance(edit, dict) else None
            if path not in files or path in writable or protected_test(path):
                raise SandboxDenied('TEST_OR_UNSUPPORTED_FILE_MODIFICATION')
            if edit.get('source_sha256') != files[path]:
                raise SandboxDenied('PROPOSAL_SOURCE_MISMATCH')
            writable.append(path)
        if not any(Path(path).name.startswith('test_') for path in files):
            raise SandboxDenied('TEST_FILES_REQUIRED_IN_APPROVED_SNAPSHOT')
        return source, proposal, files, writable, report['payload_ref']

    def latest(self, task_id, run_id=None):
        service = self._service()
        store = service.tasks.store
        child_ids = [task_id]
        for entry in reversed(store.list_events(task_id)):
            if entry.event.event_type != 'sandbox.execution_link':
                continue
            record = store.read_payload(entry.event.payload_ref)
            if record.status == 'available' and record.content is not None:
                value = json.loads(record.content)
                if value.get('child_task_id') and value['child_task_id'] not in child_ids:
                    child_ids.append(value['child_task_id'])
        for child_id in child_ids:
            for entry in reversed(store.list_events(child_id)):
                if entry.event.event_type != 'sandbox.execution_result':
                    continue
                record = store.read_payload(entry.event.payload_ref)
                if record.status != 'available' or record.content is None:
                    continue
                value = json.loads(record.content)
                if run_id is None or value.get('run_id') == run_id:
                    return value
        return None

    def prepare(self, task_id, proposal_ref, request_key, allow_copy):
        if allow_copy is not True:
            raise SandboxDenied('请明确允许复制并修改草案列出的文件副本；不会修改原项目')
        service = self._service()
        source, proposal, files, writable, report_ref = self._source_and_proposal(service, task_id, proposal_ref)
        store = service.tasks.store
        key = hashlib.sha256((task_id + ':python-execution:' + request_key).encode()).hexdigest()
        goal = '真实 Python 隔离测试（不会写回原项目） ' + json.dumps(
            {'parent': task_id, 'proposal': proposal_ref, 'profile': 'windows-lpac-python-v1'}, ensure_ascii=False)
        child = service.tasks.create_task(goal=goal, idempotency_key=key, correlation_id=key,
                                          actor_id='local-ui:python-execution')
        child_id = child.task.task_id
        audit = SandboxAuditStore(store)
        if child.replayed:
            return self.latest(task_id) or {'status': 'interrupted', 'executed': False,
                                            'child_task_id': child_id, 'simulation': False}
        binding = {'child_task_id': child_id, 'proposal_ref': proposal_ref, 'source_ref': report_ref,
                   'simulation': False, 'status': 'preparing', 'executed': False}
        audit.record(task_id, child_id, 'execution_link', binding)
        try:
            manager = self._manager(service)
            ticket = self.copy_authority.issue(child_id, source['root_path'], files, writable)
            prepared = manager.prepare(ticket)
            run_id = prepared['run_id']
            manager.apply_draft(run_id, proposal['edits'])
            result = {'status': 'prepared', 'run_id': run_id, **binding,
                      'files': sorted(files), 'writable_files': sorted(writable),
                      'backend': self.backend.name, 'backend_status': self.backend.readiness().status,
                      'original_project_modified': False, 'execution_authorized': False}
        except Exception as exc:
            result = {'status': 'preparation_failed', **binding, 'reason': type(exc).__name__,
                      'original_project_modified': False}
        audit.record(task_id, child_id, 'execution_prepared', result)
        return result

    def preview(self, run_id):
        service = self._service()
        manager = self._manager(service)
        broker = RunnerBroker(manager, self.execution_authority, self.backend)
        return broker.preview(run_id)

    def approve(self, run_id, manifest_sha256, confirmed):
        service = self._service()
        manager = self._manager(service)
        broker = RunnerBroker(manager, self.execution_authority, self.backend)
        return broker.approve(run_id, manifest_sha256, confirmed=confirmed)

    def execute(self, run_id, permit):
        service = self._service()
        manager = self._manager(service)
        broker = RunnerBroker(manager, self.execution_authority, self.backend)
        with self._broker_lock:
            self._brokers[run_id] = broker
        try:
            return broker.execute(run_id, permit)
        finally:
            with self._broker_lock:
                self._brokers.pop(run_id, None)

    def cancel(self, run_id):
        with self._broker_lock:
            broker = self._brokers.get(run_id)
        if broker is None:
            raise SandboxDenied('NO_ACTIVE_RUN_IN_THIS_BROKER')
        return broker.cancel(run_id)
