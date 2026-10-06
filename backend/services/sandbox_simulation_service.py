"""对话代码草案的模拟演练：副本修改真实发生，测试结果明确为模拟。

复用任务事件记录；绑定用户看到的草案载荷，重复请求不重新复制或修改。
不向 UI 接收命令、根目录、补丁或执行权限，不上传源码，也不回写原项目。
"""
import hashlib
import json
import os
from pathlib import Path
import secrets

from domain.sandbox import SandboxAuthority, SandboxDenied
from infrastructure.report_annotation_store import ReportAnnotationStore
from infrastructure.sandbox_audit_store import SandboxAuditStore
from runtime.simulated_sandbox import SimulatedSandboxBackend
from services.sandbox_manager import SandboxManager


class SandboxSimulationService:
    def __init__(self, provider, workspace=None):
        self.provider = provider
        self.workspace = workspace
        self.authority = SandboxAuthority(secrets.token_bytes(32))

    def latest(self, task_id, child_id=None):
        service = self.provider()
        store = service.tasks.store
        for entry in reversed(store.list_events(task_id)):
            if entry.event.event_type not in {'sandbox.simulation_result', 'sandbox.simulation_link'}:
                continue
            record = store.read_payload(entry.event.payload_ref)
            if record.status != 'available' or record.content is None:
                continue
            if hashlib.sha256(record.content).hexdigest() != record.payload_hash:
                raise SandboxDenied('SIMULATION_AUDIT_HASH_MISMATCH')
            value = json.loads(record.content)['details']
            if child_id and value['simulation_task_id'] != child_id:
                continue
            for ref in (value['proposal_ref'], value['source_ref']):
                if store.read_payload(ref).status != 'available':
                    return {'status': 'source_deleted', 'simulation': True, 'tests_executed': False}
            return value
        return None

    def run(self, task_id, proposal_ref, scenario, request_key, allow_copy):
        if allow_copy is not True:
            raise SandboxDenied('请明确允许复制并修改草案列出的文件副本；不会修改原项目')
        if scenario not in SimulatedSandboxBackend.SCENARIOS:
            raise SandboxDenied('UNKNOWN_SIMULATION_SCENARIO')
        service = self.provider()
        if service is None:
            raise SandboxDenied('TASK_SERVICE_UNAVAILABLE')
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
        if source.get('tool_id') != 'project.inspect':
            raise SandboxDenied('PROJECT_REPORT_REQUIRED')
        sources = {s['path']: s['sha256'] for s in source['sources']}
        edits = proposal['edits']
        if not 1 <= len(edits) <= 4 or any(sources.get(e['path']) != e['source_sha256'] for e in edits):
            raise SandboxDenied('PROPOSAL_SOURCE_MISMATCH')
        key = hashlib.sha256((task_id + ':' + request_key).encode()).hexdigest()
        goal = '沙箱模拟演练（不验证代码） ' + json.dumps({'parent': task_id, 'proposal': proposal_ref, 'scenario': scenario}, ensure_ascii=False)
        child = service.tasks.create_task(goal=goal, idempotency_key=key, correlation_id=key, actor_id='local-ui:sandbox-simulation')
        child_id = child.task.task_id
        if child.replayed:
            return self.latest(task_id, child_id) or {'status': 'interrupted', 'simulation': True, 'tests_executed': False}
        audit = SandboxAuditStore(store)
        binding = {'simulation_task_id': child_id, 'proposal_ref': proposal_ref, 'source_ref': report['payload_ref'],
                   'simulation': True, 'status': 'preparing', 'tests_executed': False}
        audit.record(task_id, child_id, 'simulation_link', binding)
        try:
            local_data = os.environ.get('LOCALAPPDATA')
            if self.workspace is None and not local_data:
                raise SandboxDenied('PERSISTENT_WORKSPACE_REQUIRED')
            root = Path(self.workspace) if self.workspace else Path(local_data) / 'XingShu' / 'sandbox-simulations'
            root.mkdir(parents=True, exist_ok=True)
            # 副本暂不自动删除，先限制保留数量，避免反复演练无限占用磁盘。
            if sum(1 for _ in root.iterdir()) >= 64:
                raise SandboxDenied('RETAINED_COPY_LIMIT')
            manager = SandboxManager(root, self.authority, audit.record)
            files = {e['path']: e['source_sha256'] for e in edits}
            ticket = self.authority.issue(child_id, source['root_path'], files, list(files))
            prepared = manager.prepare(ticket)
            run_id = prepared['run_id']
            if scenario == 'cancelled':
                manager.cancel(run_id)
                copied = False
            else:
                manager.apply_draft(run_id, edits)
                copied = True
            result = {**binding, **SimulatedSandboxBackend().execute(scenario), 'run_id': run_id,
                      'copy_modified': copied, 'files': list(files), 'copies_retained': True}
        except Exception as exc:
            # 不把库异常或源码正文写入诊断；失败也留存请求状态，不自动重试副作用。
            result = {**binding, 'status': 'preparation_failed', 'reason': type(exc).__name__,
                      'code_verified': False, 'original_project_modified': False}
        audit.record(task_id, child_id, 'simulation_result', result)
        audit.record(child_id, child_id, 'simulation_result', result)
        return result
