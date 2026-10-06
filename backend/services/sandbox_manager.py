"""任务副本管理：只改任务工作区，不合并原项目，不直接运行代码。

需要宿主授权签名与持久审计写入器。多文件修改中断时保留现场，不自动重试。
此模块尚未发布为执行能力；由后续可信任务适配器接入审批后调用。
"""
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import uuid

from domain.sandbox import SandboxDenied, SandboxPolicy, canonical, relative_file
from runtime.sandbox_backend import create_sandbox_backend
from services.pdf_organizer_service import safe_directory
from services.report_understanding_service import redact_common_credentials


class SandboxManager:
    def __init__(self, workspace, authority, audit, backend=None):
        self.workspace = safe_directory(str(workspace))
        self.authority = authority
        self.audit = audit  # 必须成功持久化，否则操作立即失败。
        # 后端必须由显式配置选择；默认仍然是拒绝真实执行的安全门。
        self.backend = backend or create_sandbox_backend()

    def _job(self, run_id):
        if not isinstance(run_id, str) or not re.fullmatch('[0-9a-f]{32}', run_id):
            raise SandboxDenied('INVALID_RUN_ID')
        return safe_directory(str(self.workspace / run_id))

    @contextmanager
    def _lock(self, job):
        lock = job / '.operation.lock'
        try:
            stream = lock.open('x')
        except FileExistsError as exc:
            raise SandboxDenied('RUN_BUSY_OR_INTERRUPTED') from exc
        try:
            stream.close()
            yield
        finally:
            # 只删除本次成功创建的锁；从不递归清理任何任务/项目目录。
            lock.unlink()

    def _save(self, job, value):
        encoded = canonical(value)
        signature = hmac.new(self.authority.key, b'sandbox-state-v1\n' + encoded, hashlib.sha256).hexdigest()
        temp = job / ('.state-' + uuid.uuid4().hex)
        with temp.open('xb') as stream:
            stream.write(canonical({'state': value, 'signature': signature}))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, job / 'state.json')

    def _load(self, job):
        raw = self._read(job, 'state.json', 64 * 1024)
        try:
            envelope = json.loads(raw)
            value = envelope['state']
            signature = hmac.new(self.authority.key, b'sandbox-state-v1\n' + canonical(value), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signature, envelope['signature']) or value['run_id'] != job.name:
                raise SandboxDenied('STATE_TAMPERED')
            return value
        except (TypeError, KeyError, ValueError) as exc:
            raise SandboxDenied('STATE_TAMPERED') from exc

    @staticmethod
    def _read(root, name, limit):
        relative_file(name)
        path = root / name
        safe_directory(str(path.parent)).relative_to(root)
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or getattr(before, 'st_file_attributes', 0) & 0x400:
            raise SandboxDenied('LINK_OR_SPECIAL_FILE')
        with path.open('rb') as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                raise SandboxDenied('SOURCE_CHANGED')
            data = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
        current = path.lstat()
        if (len(data) > limit or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                or (after.st_dev, after.st_ino, after.st_mtime_ns) != (current.st_dev, current.st_ino, current.st_mtime_ns)):
            raise SandboxDenied('SOURCE_CHANGED_OR_TOO_LARGE')
        return data

    def prepare(self, ticket):
        grant = self.authority.verify(ticket)
        source = safe_directory(grant['root'])
        if source == self.workspace or source in self.workspace.parents or self.workspace in source.parents:
            raise SandboxDenied('SOURCE_AND_SANDBOX_OVERLAP')
        run_id = uuid.uuid4().hex
        self.audit(grant['task_id'], run_id, 'prepare_requested', {'file_count': len(grant['files'])})
        job = self.workspace / run_id
        job.mkdir()
        state = {'run_id': run_id, 'ticket': ticket, 'phase': 'preparing', 'work_hashes': {}}
        self._save(job, state)
        try:
            total = 0
            for name, digest in grant['files'].items():
                data = self._read(source, name, grant['policy']['max_bytes'] - total)
                if hashlib.sha256(data).hexdigest() != digest:
                    raise SandboxDenied('SOURCE_HASH_CHANGED')
                text = data.decode('utf-8')
                if '\x00' in text or redact_common_credentials(text) != text:
                    raise SandboxDenied('BINARY_OR_CREDENTIAL_CONTENT')
                total += len(data)
                for folder in ('input', 'work'):
                    target = job / folder / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open('xb') as stream:
                        stream.write(data)
                state['work_hashes'][name] = digest
            state['phase'] = 'prepared'
            self.audit(grant['task_id'], run_id, 'prepared', {'files': state['work_hashes'], 'bytes': total})
            self._save(job, state)
        except Exception:
            state['phase'] = 'interrupted'
            self._save(job, state)
            raise
        return {'run_id': run_id, 'phase': state['phase'], 'original_project_modified': False}

    def apply_draft(self, run_id, edits):
        job = self._job(run_id)
        with self._lock(job):
            state = self._load(job)
            grant = self.authority.verify(state['ticket'])
            if state['phase'] != 'prepared' or not isinstance(edits, list) or not 1 <= len(edits) <= 4:
                raise SandboxDenied('DRAFT_STATE_OR_BUDGET')
            updates = {}
            for edit in edits:
                name = relative_file(edit['path'])
                if name not in grant['writable'] or name in updates or edit['source_sha256'] != grant['files'][name]:
                    raise SandboxDenied('WRITE_SCOPE_OR_SOURCE_MISMATCH')
                raw = self._read(job / 'work', name, grant['policy']['max_bytes'])
                if hashlib.sha256(raw).hexdigest() != state['work_hashes'][name]:
                    raise SandboxDenied('WORK_COPY_CHANGED')
                text = raw.decode('utf-8')
                old, new = edit['old_text'], edit['new_text']
                if (not isinstance(old, str) or not old or not isinstance(new, str) or len(new) > 8000
                        or text.count(old) != 1):
                    raise SandboxDenied('DRAFT_ORIGINAL_NOT_UNIQUE')
                changed = text.replace(old, new, 1)
                if '\x00' in changed or redact_common_credentials(changed) != changed:
                    raise SandboxDenied('BINARY_OR_CREDENTIAL_CONTENT')
                updates[name] = changed.encode('utf-8')
            total = sum(len(data) for data in updates.values())
            for name in set(grant['files']) - set(updates):
                total += len(self._read(job / 'work', name, grant['policy']['max_bytes']))
            if total > grant['policy']['max_bytes']:
                raise SandboxDenied('WORK_COPY_BUDGET')
            self.audit(grant['task_id'], run_id, 'patch_requested', {'files': list(updates)})
            state['phase'] = 'patching'
            self._save(job, state)
            for name, data in updates.items():
                target = job / 'work' / name
                safe_directory(str(target.parent)).relative_to(job)
                temp = target.parent / ('.patch-' + uuid.uuid4().hex)
                with temp.open('xb') as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp, target)
                state['work_hashes'][name] = hashlib.sha256(data).hexdigest()
            self.audit(grant['task_id'], run_id, 'draft_applied', {'hashes': state['work_hashes']})
            state['phase'] = 'draft_ready'
            self._save(job, state)
            return {'run_id': run_id, 'phase': state['phase'], 'original_project_modified': False, 'tests_executed': False}

    def execute(self, run_id):
        job = self._job(run_id)
        with self._lock(job):
            state = self._load(job)
            grant = self.authority.verify(state['ticket'])
            if state['phase'] not in {'prepared', 'draft_ready'}:
                raise SandboxDenied('RUN_NOT_EXECUTABLE')
            result = self.backend.readiness()
            # 本版本尚未发布可信执行适配器；即使注入一个声称 ready 的后端也不解锁。
            self.audit(grant['task_id'], run_id, 'execution_blocked', {'reason': result.reason})
            return {'run_id': run_id, 'phase': 'execution_blocked', 'executed': False,
                    'reason': result.reason or 'TRUSTED_EXECUTION_ADAPTER_NOT_RELEASED'}

    def cancel(self, run_id):
        job = self._job(run_id)
        with self._lock(job):
            state = self._load(job)
            self.audit(state['ticket']['grant']['task_id'], run_id, 'cancelled', {})
            state['phase'] = 'cancelled'
            self._save(job, state)
            return {'run_id': run_id, 'phase': 'cancelled', 'copies_retained': True}
