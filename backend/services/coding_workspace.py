"""编程任务的有界文件快照、检查点和独立发布日志。不会执行项目代码。"""
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
import uuid

from domain.sandbox import SandboxDenied, canonical, relative_file
from services.report_understanding_service import redact_common_credentials

MAX_FILES = 128
MAX_BYTES = 512 * 1024
IGNORED = {'.git', '.venv', 'venv', 'node_modules', '__pycache__', 'dist', 'build', 'data', 'logs'}
EXTENSIONS = {'python': {'.py'}, 'web': {'.html', '.js', '.css'}}


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def hashes(files):
    return {name: digest(content) for name, content in files.items()}


def path_guard(path, *, directory=False, missing=False):
    path = Path(os.path.abspath(path))
    if str(path).startswith(('\\\\', '//')) or not path.is_absolute():
        raise SandboxDenied('只支持本机绝对路径')
    for item in (path, *path.parents):
        try:
            info = item.lstat()
        except FileNotFoundError:
            if missing:
                continue
            raise SandboxDenied('目录或文件不存在')
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise SandboxDenied('不接受符号链接或目录联接')
        if item == path and not stat.S_ISDIR(info.st_mode):
            if directory or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise SandboxDenied('只支持普通目录和非硬链接文件')
    return path


def file_name(name, profile):
    relative_file(name)
    if len(name.split('/')) > 8 or Path(name).suffix not in EXTENSIONS[profile]:
        raise SandboxDenied('文件类型或目录深度不在本次编程范围内')
    return name


def validate_files(files, profile, *, empty=False):
    if not isinstance(files, dict) or not (0 if empty else 1) <= len(files) <= MAX_FILES:
        raise SandboxDenied(f'最多支持 {MAX_FILES} 个源码文件')
    folded = set()
    for name, text in files.items():
        file_name(name, profile)
        if name.casefold() in folded or not isinstance(text, str) or '\x00' in text:
            raise SandboxDenied('文件名冲突或内容无效')
        folded.add(name.casefold())
        if redact_common_credentials(text) != text:
            raise SandboxDenied('源码包含疑似凭据，请移出密钥后重试')
    if sum(len(s.encode('utf-8')) for s in files.values()) > MAX_BYTES:
        raise SandboxDenied('源码快照最多 512 KiB；请拆分任务或选择较小的源码范围')


def read_source(root, profile):
    root = path_guard(root, directory=True)
    files = {}; count = 0
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in IGNORED and not d.startswith('.')]
        count += len(dirs)
        if count > 2000 or len(Path(folder).relative_to(root).parts) > 8:
            raise SandboxDenied('项目目录过多或过深，请缩小源码范围')
        for d in dirs:
            path_guard(Path(folder) / d, directory=True)
        for name in names:
            count += 1
            if count > 2000:
                raise SandboxDenied('项目过大，请选择更小的源码目录')
            if Path(name).suffix not in EXTENSIONS[profile]:
                continue
            p = Path(folder) / name
            relative = p.relative_to(root).as_posix()
            file_name(relative, profile)
            path_guard(p)
            if p.stat().st_size > MAX_BYTES:
                raise SandboxDenied('源码文件超过快照预算')
            # 保留 BOM 与换行；未修改文件的备份和最终哈希必须逐字节一致。
            files[relative] = p.read_bytes().decode('utf-8')
            validate_files(files, profile)
    validate_files(files, profile)
    return files


def disk_hash(path):
    path_guard(path)
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class CodingWorkspace:
    def __init__(self, root):
        self.root = Path(root).absolute()
        path_guard(self.root, directory=True, missing=True)
        self.root.mkdir(parents=True, exist_ok=True)

    def directory(self, task_id):
        if not re.fullmatch('[0-9a-f]{32}', task_id or ''):
            raise SandboxDenied('无效编程任务 ID')
        path = self.root / task_id
        path_guard(path, directory=True, missing=True)
        return path

    def load(self, task_id, *, include_archived=False):
        p = self.directory(task_id) / 'state.json'
        path_guard(p)
        value = json.loads(p.read_text(encoding='utf-8'))
        if value.get('archived') and not include_archived:
            raise SandboxDenied('编程任务已从历史移除；审计证据仍保留')
        return value

    def save(self, state, event, *, tool='', operation=''):
        root = self.directory(state['task_id'])
        root.mkdir(exist_ok=True)
        previous = state.get('events', [])
        entry = {'sequence': len(previous) + 1, 'time': time.time(), 'message': event,
                 'previous_sha256': previous[-1]['sha256'] if previous else '', 'phase': state['phase']}
        if tool or operation:
            entry.update(tool=tool, operation=operation)
        # Snapshot metadata at event time, never substitute the task's latest
        # destination or checkpoint into historical events. No source contents.
        evidence = state.get('evidence') or {}
        entry['details'] = {
            'target_path': redact_common_credentials(state.get('target_path', '')),
            'source_path': redact_common_credentials(state.get('source_path', '')),
            'workspace_path': str(root), 'revision': state.get('revision', 0),
            'file_hashes': hashes(state.get('files', {})),
            'original_hashes': state.get('original_hashes', {}),
            'saved_files': list((state.get('publish_journal') or {}).get('completed', [])),
            'plan_sha256': state.get('plan_sha256'),
            'file_operations': [{'path': p, 'action': 'create' if p not in state.get('original_files', {})
                                else 'delete' if p not in state.get('files', {}) else 'modify'}
                for p in sorted(set(state.get('original_files', {})) | set(state.get('files', {})))
                if state.get('original_files', {}).get(p) != state.get('files', {}).get(p)],
        }
        if operation == 'verification.completed':
            entry['details'].update(invocation=evidence.get('invocation'),
                run_id=evidence.get('run_id'), evidence_sha256=evidence.get('evidence_sha256'),
                tests_passed=evidence.get('tests_passed'), verifier_passed=evidence.get('verifier_passed'),
                exit_code=(evidence.get('native') or {}).get('exit_code'))
        if operation == 'patch.rejected' and state.get('rounds'):
            entry['details']['rejected_edit'] = state['rounds'][-1].get('rejected_edit')
        entry['sha256'] = hashlib.sha256(canonical(entry)).hexdigest()
        state['events'] = previous + [entry]
        state['updated_at'] = entry['time']
        temporary = root / (uuid.uuid4().hex + '.tmp')
        with temporary.open('x', encoding='utf-8') as stream:
            json.dump(state, stream, ensure_ascii=False)
            stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, root / 'state.json')

    def list_tasks(self, *, include_archived=False):
        items = []
        for p in self.root.iterdir():
            if re.fullmatch('[0-9a-f]{32}', p.name):
                try:
                    s = self.load(p.name, include_archived=True)
                    if s.get('archived') and not include_archived:
                        continue
                    items.append({k: s[k] for k in ('task_id', 'goal', 'phase', 'updated_at', 'profile', 'mode')})
                except (OSError, ValueError, SandboxDenied):
                    continue
        return sorted(items, key=lambda s: s['updated_at'], reverse=True)

    def source_unchanged(self, state):
        if state['mode'] == 'new':
            return not Path(state['target_path']).exists()
        try:
            return all(disk_hash(Path(state['source_path']) / p) == h for p, h in state['original_hashes'].items())
        except (OSError, SandboxDenied):
            return False

    def changes(self, state):
        before, after = state['original_files'], state['files']
        return [{'path': p, 'action': 'create' if p not in before else 'delete' if p not in after else 'modify',
                 'sha256': digest(after[p]) if p in after else None,
                 'diff': ''.join(difflib.unified_diff(before.get(p, '').splitlines(True),
                                                     after.get(p, '').splitlines(True),
                                                     fromfile=p + ' (原始)', tofile=p + ' (工作副本)'))}
                for p in sorted(set(before) | set(after)) if before.get(p) != after.get(p)]

    def review_hash(self, state):
        return hashlib.sha256(canonical({'task_id': state['task_id'], 'revision': state['revision'],
            'target': state['target_path'], 'files': hashes(state['files']),
            'original': state['original_hashes'], 'evidence': state.get('evidence')})).hexdigest()

    def publish(self, state):
        """只接受已审查的快照。写入前持久化日志；失败保留备份，禁止自动重放。"""
        if not self.source_unchanged(state):
            raise SandboxDenied('原项目已变化或新目标已存在，请重新检查后再保存')
        target = path_guard(state['target_path'], directory=True, missing=True)
        if target == self.root or self.root in target.parents or target in self.root.parents:
            raise SandboxDenied('发布目录不能与任务内部工作区重叠')
        operations = self.changes(state)
        for op in operations:
            path_guard(target / op['path'], missing=True)
            if state['mode'] == 'edit' and op['action'] == 'create' and (target / op['path']).exists():
                raise SandboxDenied('新增文件发生并发冲突')
        state['phase'] = 'saving'
        state['publish_journal'] = {'operations': operations, 'completed': [], 'backup_files': state['original_files']}
        self.save(state, '保存前检查通过，已记录发布日志与原文备份')
        if state['mode'] == 'new':
            path_guard(target.parent, directory=True)
            staging = target.parent / ('.xingshu-' + state['task_id'])
            staging.mkdir(exist_ok=False)
            for name, content in state['files'].items():
                out = staging / name
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(content, encoding='utf-8', newline='')
            # Windows rename 拒绝已有目标；不覆盖并发创建的项目。
            if target.exists():
                raise SandboxDenied('目标目录被并发创建，保存已停止')
            staging.rename(target)
        else:
            for op in operations:
                out = target / op['path']
                path_guard(out, missing=True)
                expected = state['original_hashes'].get(op['path'])
                if (expected and disk_hash(out) != expected) or (expected is None and out.exists()):
                    raise SandboxDenied('保存期间检测到并发修改，请检查发布日志')
                if op['action'] == 'delete':
                    # 原文已在持久化任务中保留，可人工恢复。
                    out.unlink()
                else:
                    out.parent.mkdir(parents=True, exist_ok=True)
                    tmp = out.parent / ('.xingshu-' + uuid.uuid4().hex + '.tmp')
                    tmp.write_text(state['files'][op['path']], encoding='utf-8', newline='')
                    if expected is None:
                        if out.exists():
                            raise SandboxDenied('新增文件发生并发冲突')
                        tmp.rename(out)
                    else:
                        os.replace(tmp, out)
                state['publish_journal']['completed'].append(op['path'])
                self.save(state, '已保存 ' + op['path'])
        if any(disk_hash(target / name) != digest(content) for name, content in state['files'].items()):
            raise SandboxDenied('发布后的文件哈希不一致，请保留现场')
        state['phase'] = 'saved'
        state['publish_journal']['completed'] = [op['path'] for op in operations]
        self.save(state, '文件已保存到目标目录；写入后哈希核验通过')
