"""沙箱公共契约。策略由宿主签发，模型输出不能改变授权和执行后端。"""
from dataclasses import asdict, dataclass
import hashlib
import hmac
import json
from pathlib import PurePosixPath
import re
import time


class SandboxDenied(PermissionError):
    pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def relative_file(value):
    """统一使用相对 POSIX 路径；拒绝 Windows ADS、设备名和隐私目录。"""
    if not isinstance(value, str) or not value or len(value) > 240:
        raise SandboxDenied('INVALID_PATH')
    parts = value.split('/')
    forbidden = {'.git', '.venv', 'venv', 'node_modules', 'data', 'logs', 'build', 'dist', 'binaries'}
    if (PurePosixPath(value).is_absolute() or any(c in value for c in '\\:\x00<>"|?*')
            or any(ord(c) < 32 for c in value)
            or any(p in {'', '.', '..'} or p.startswith('.') or p.endswith((' ', '.')) for p in parts)
            or any(p.casefold() in forbidden or any(x in p.casefold() for x in ('secret', 'credential', 'password', 'token')) for p in parts)
            or any(re.fullmatch(r'(con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?', p, re.I) for p in parts)
            or PurePosixPath(value).suffix.lower() in {'.pem', '.key', '.pfx', '.p12', '.db', '.sqlite'}):
        raise SandboxDenied('PATH_OUTSIDE_SUPPORTED_SCOPE')
    return value


@dataclass(frozen=True)
class SandboxPolicy:
    timeout_seconds: int = 120
    memory_mb: int = 4096
    max_files: int = 32
    max_bytes: int = 2 * 1024 * 1024
    max_output_bytes: int = 1024 * 1024
    allow_network: bool = False

    def validate(self):
        limits = {'timeout_seconds': (1, 300), 'memory_mb': (512, 4096),
                  'max_files': (1, 32), 'max_bytes': (1, 2 * 1024 * 1024),
                  'max_output_bytes': (1, 1024 * 1024)}
        for key, (low, high) in limits.items():
            value = getattr(self, key)
            if type(value) is not int or not low <= value <= high:
                raise SandboxDenied('BUDGET_NOT_SUPPORTED')
        if self.allow_network is not False:
            raise SandboxDenied('NETWORK_NOT_SUPPORTED')


class SandboxAuthority:
    """进程内宿主授权签名器。不得向模型、Worker 或 HTTP 暴露 issue 方法。"""
    def __init__(self, secret):
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError('sandbox authority requires at least 32 secret bytes')
        self.key = hmac.new(secret, b'sandbox-grant-v1', hashlib.sha256).digest()

    def issue(self, task_id, root, files, writable, *, policy=None, lifetime=900):
        policy = policy or SandboxPolicy()
        policy.validate()
        if not task_id or not isinstance(task_id, str) or len(task_id) > 80:
            raise SandboxDenied('INVALID_TASK')
        if type(lifetime) is not int or not 1 <= lifetime <= 1800:
            raise SandboxDenied('INVALID_EXPIRY')
        if not isinstance(files, dict) or not 1 <= len(files) <= policy.max_files:
            raise SandboxDenied('FILE_BUDGET')
        for name, digest in files.items():
            relative_file(name)
            if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
                raise SandboxDenied('INVALID_SOURCE_HASH')
        if len({name.casefold() for name in files}) != len(files):
            raise SandboxDenied('CASE_COLLISION')
        if not set(writable) <= set(files):
            raise SandboxDenied('WRITE_SCOPE_NOT_IN_SNAPSHOT')
        grant = {'task_id': task_id, 'root': str(root), 'files': dict(files),
                 'writable': sorted(set(writable)), 'policy': asdict(policy),
                 'expires_at': int(time.time()) + lifetime, 'version': 1}
        return {'grant': grant, 'signature': hmac.new(self.key, canonical(grant), hashlib.sha256).hexdigest()}

    def verify(self, ticket):
        try:
            grant = ticket['grant']
            expected = hmac.new(self.key, canonical(grant), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, ticket['signature']) or time.time() >= grant['expires_at']:
                raise SandboxDenied('GRANT_INVALID_OR_EXPIRED')
            SandboxPolicy(**grant['policy']).validate()
            return json.loads(canonical(grant))
        except (KeyError, TypeError, ValueError) as exc:
            raise SandboxDenied('GRANT_INVALID_OR_EXPIRED') from exc
