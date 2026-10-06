"""显式配置的 LPAC 适配器。只启动固定签名哈希的宿主 helper，不运行 Shell。"""
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import subprocess
import threading
import time

from domain.sandbox import SandboxDenied
from runtime.sandbox_backend import SandboxResult


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def checked_tree(root, *, max_files=128, max_bytes=128 * 1024 * 1024):
    """只接受本地普通文件；拒绝符号链接、junction、硬链接和无界目录。"""
    root = Path(root).absolute()
    if str(root).startswith(('\\\\', '//')):
        raise SandboxDenied('LOCAL_RUNNER_PATH_REQUIRED')
    for part in (root, *root.parents):
        info = part.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise SandboxDenied('LINK_OR_SPECIAL_DIRECTORY')
    pending = [(root, 0)]; files = {}; total = 0; entries = 0
    while pending:
        folder, depth = pending.pop()
        if depth > 12:
            raise SandboxDenied('DIRECTORY_DEPTH_LIMIT')
        for path in folder.iterdir():
            entries += 1
            info = path.lstat()
            if entries > 256 or getattr(info, 'st_file_attributes', 0) & 0x400 or stat.S_ISLNK(info.st_mode):
                raise SandboxDenied('LINK_OR_TREE_LIMIT')
            if stat.S_ISDIR(info.st_mode):
                pending.append((path, depth + 1)); continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise SandboxDenied('LINK_OR_SPECIAL_FILE')
            total += info.st_size
            if len(files) >= max_files or total > max_bytes:
                raise SandboxDenied('FILE_BUDGET')
            files[path.relative_to(root).as_posix()] = file_digest(path)
    return files


def tree_digest(files):
    return hashlib.sha256(''.join(p + '\t' + files[p] + '\n' for p in sorted(files)).encode()).hexdigest()


class AppContainerPythonBackend:
    name = 'windows-lpac-python-v1'
    _execution_gate = threading.Lock()
    _quarantined = False

    def __init__(self, helper=None, runtime=None, helper_sha256='', runtime_sha256='', *, enabled=False):
        self.helper = Path(helper).absolute() if helper else None
        self.runtime = Path(runtime).absolute() if runtime else None
        self.helper_sha256 = helper_sha256
        self.runtime_sha256 = runtime_sha256
        self.enabled = enabled is True

    @classmethod
    def from_environment(cls):
        asset_root = Path(__file__).resolve().parents[1] / 'native' / 'appcontainer'
        integrity_path = asset_root / 'appcontainer-integrity.json'
        configured = {}
        try:
            configured = json.loads(integrity_path.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            configured = {}
        enabled_value = os.environ.get('ASTRACORE_APPCONTAINER_ENABLED')
        enabled = enabled_value != '0' and (enabled_value == '1' or bool(configured))
        return cls(os.environ.get('ASTRACORE_APPCONTAINER_HELPER') or
                   str(asset_root / 'XingShu.AppContainerRunner.exe'),
                   os.environ.get('ASTRACORE_APPCONTAINER_RUNTIME') or
                   str(asset_root / 'python-runtime'),
                   os.environ.get('ASTRACORE_APPCONTAINER_HELPER_SHA256') or configured.get('helper_sha256', ''),
                   os.environ.get('ASTRACORE_APPCONTAINER_RUNTIME_SHA256') or configured.get('runtime_sha256', ''),
                   enabled=enabled)

    def readiness(self):
        if type(self)._quarantined:
            return SandboxResult('unavailable', 'RUNNER_REQUIRES_CLEANUP_REVIEW')
        if not self.enabled:
            return SandboxResult('unavailable', 'APPCONTAINER_NOT_ENABLED')
        if platform.system() != 'Windows' or platform.machine().lower() not in {'amd64', 'x86_64'}:
            return SandboxResult('unavailable', 'APPCONTAINER_REQUIRES_WINDOWS_X64')
        try:
            if not self.helper or not self.runtime or len(self.helper_sha256) != 64 or len(self.runtime_sha256) != 64:
                raise SandboxDenied('PINNED_RUNNER_CONFIGURATION_REQUIRED')
            info = self.helper.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or getattr(info, 'st_file_attributes', 0) & 0x400 or file_digest(self.helper) != self.helper_sha256):
                raise SandboxDenied('HELPER_INTEGRITY_FAILED')
            files = checked_tree(self.runtime)
            files.pop('runtime-lock.json', None)
            if (not {'python.exe', 'runner_bootstrap.py', 'python312.dll', 'python312.zip'} <= set(files)
                    or tree_digest(files) != self.runtime_sha256):
                raise SandboxDenied('RUNTIME_INTEGRITY_FAILED')
        except (OSError, SandboxDenied) as exc:
            return SandboxResult('unavailable', str(exc) if isinstance(exc, SandboxDenied) else 'RUNNER_FILES_UNAVAILABLE')
        return SandboxResult('candidate', 'PER_RUN_ISOLATION_PREFLIGHT_REQUIRED')

    def execute_manifest(self, directory, manifest, cancel):
        if not type(self)._execution_gate.acquire(blocking=False):
            raise SandboxDenied('RUNNER_BUSY')
        self._native_attempt_started = False
        try:
            result = self._execute_manifest(directory, manifest, cancel)
            if result.get('status') != 'cancelled':
                native = result.get('native', {})
                if not native.get('cleanup_verified') or not native.get('profile_deleted'):
                    type(self)._quarantined = True
            return result
        except Exception:
            if self._native_attempt_started:
                type(self)._quarantined = True
            raise
        finally:
            type(self)._execution_gate.release()

    def _execute_manifest(self, directory, manifest, cancel):
        manifest.validate()
        if (manifest.helper_sha256 != self.helper_sha256 or manifest.runtime_sha256 != self.runtime_sha256
                or self.readiness().status != 'candidate'):
            raise SandboxDenied('RUNNER_NOT_READY_OR_MANIFEST_MISMATCH')
        if cancel.is_set():
            return {'status': 'cancelled', 'executed': False, 'cleanup_verified': True}
        root = Path(directory).absolute()
        if checked_tree(root / 'work', max_files=128, max_bytes=2097152) != manifest.work_hashes:
            raise SandboxDenied('WORK_COPY_CHANGED')
        (root / 'control').mkdir()  # 重试/残留不会覆盖前一份证据。
        command = [str(self.helper), str(self.runtime), str(root), str(manifest.timeout_seconds),
                   str(manifest.memory_mb), str(manifest.max_output_bytes), self.runtime_sha256]
        self._native_attempt_started = True
        child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 shell=False, close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW)
        protocol = []; diagnostics = []; overflow = threading.Event()
        def drain(stream, target):
            try:
                size = 0
                while block := stream.read(1024):
                    size += len(block)
                    if size > 8192:
                        overflow.set(); return
                    target.append(block)
            finally:
                stream.close()
        readers = [threading.Thread(target=drain, args=(child.stdout, protocol), daemon=True),
                   threading.Thread(target=drain, args=(child.stderr, diagnostics), daemon=True)]
        for reader in readers: reader.start()
        deadline = time.monotonic() + manifest.timeout_seconds + 15
        try:
            while child.poll() is None:
                if cancel.is_set() or overflow.is_set() or time.monotonic() >= deadline:
                    child.stdin.close()
                    try: child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        child.kill(); child.wait(timeout=5)
                    break
                time.sleep(0.02)
        finally:
            child.stdin.close()
            if child.poll() is None:
                child.kill(); child.wait(timeout=5)
            for reader in readers: reader.join(5)
        if overflow.is_set() or any(reader.is_alive() for reader in readers):
            raise SandboxDenied('RUNNER_PROTOCOL_OR_CLEANUP_UNKNOWN')
        try:
            native = json.loads(b''.join(protocol))
            if not isinstance(native, dict): raise ValueError()
        except (ValueError, TypeError) as exc:
            raise SandboxDenied('RUNNER_PROTOCOL_OR_CLEANUP_UNKNOWN') from exc
        result = {'native': native, 'helper_exit_code': child.returncode, 'simulation': False,
                  'invocation': {'argv': command, 'shell': False, 'process_started': True,
                                 'pid': child.pid, 'helper_exit_code': child.returncode,
                                 'work_directory': str(root / 'work')},
                  'stdout': '', 'stderr': ''}
        total = 0
        for name in ('stdout', 'stderr'):
            path = root / 'control' / (name + '.txt')
            if not path.exists(): continue
            raw = path.read_bytes()
            total += len(raw)
            if total > manifest.max_output_bytes:
                raise SandboxDenied('OUTPUT_BOUND_EXCEEDED')
            result[name] = raw.decode('utf-8', errors='replace')
        return result

    def execute(self, job_directory, policy):
        policy.validate()
        return SandboxResult('unavailable', 'RUNNER_BROKER_APPROVAL_REQUIRED')
