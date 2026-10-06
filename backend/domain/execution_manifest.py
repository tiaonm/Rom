"""宿主生成的固定 Python/unittest 清单；不接收模型命令，也不开放依赖安装。"""
from dataclasses import asdict, dataclass
import hashlib
import hmac
from pathlib import PurePosixPath
import re
import time
import uuid

from domain.sandbox import SandboxDenied, canonical, relative_file


def protected_test(name):
    path = PurePosixPath(name)
    return path.name.startswith('test_') or any(p.casefold() in {'test', 'tests'} for p in path.parts)


@dataclass(frozen=True)
class ExecutionManifest:
    task_id: str
    run_id: str
    input_hashes: dict
    work_hashes: dict
    writable_files: tuple
    runtime_sha256: str
    helper_sha256: str
    timeout_seconds: int = 30
    memory_mb: int = 512
    max_output_bytes: int = 32768
    schema_version: int = 1
    backend: str = 'windows-lpac-python-v1'
    language: str = 'python'
    test_template: str = 'unittest-discover-test-star-py-v1'
    dependency_profile: str = 'python-standard-unittest-v1'
    network: bool = False
    write_back: bool = False

    def validate(self):
        if (self.schema_version != 1 or self.backend != 'windows-lpac-python-v1'
                or self.language != 'python' or self.test_template != 'unittest-discover-test-star-py-v1'
                or self.dependency_profile != 'python-standard-unittest-v1'
                or self.network is not False or self.write_back is not False):
            raise SandboxDenied('EXECUTION_PROFILE_NOT_SUPPORTED')
        if not re.fullmatch('[0-9a-f]{32}', self.run_id) or not self.task_id:
            raise SandboxDenied('INVALID_EXECUTION_IDENTITY')
        for value, low, high in ((self.timeout_seconds, 1, 120), (self.memory_mb, 128, 512),
                                 (self.max_output_bytes, 1024, 32768)):
            if type(value) is not int or not low <= value <= high:
                raise SandboxDenied('EXECUTION_BUDGET_NOT_SUPPORTED')
        if not 1 <= len(self.input_hashes) <= 128 or set(self.input_hashes) != set(self.work_hashes):
            raise SandboxDenied('EXECUTION_FILE_SCOPE_MISMATCH')
        if len({p.casefold() for p in self.input_hashes}) != len(self.input_hashes):
            raise SandboxDenied('CASE_COLLISION')
        for name in self.input_hashes:
            relative_file(name)
            if PurePosixPath(name).suffix != '.py':
                raise SandboxDenied('ONLY_PURE_PYTHON_FILES_SUPPORTED')
        if not any(PurePosixPath(p).name.startswith('test_') for p in self.input_hashes):
            raise SandboxDenied('TEST_FILES_REQUIRED_IN_APPROVED_SNAPSHOT')
        if (not set(self.writable_files) <= set(self.input_hashes) or len(self.writable_files) > 4
                or any(protected_test(p) for p in self.writable_files)
                or any(self.work_hashes[p] != h and p not in self.writable_files for p, h in self.input_hashes.items())):
            raise SandboxDenied('TEST_OR_READ_ONLY_FILE_MODIFIED')
        for digest in (*self.input_hashes.values(), *self.work_hashes.values(), self.runtime_sha256, self.helper_sha256):
            if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
                raise SandboxDenied('INVALID_EXECUTION_HASH')

    def payload(self):
        self.validate()
        return asdict(self)

    def digest(self):
        return hashlib.sha256(canonical(self.payload())).hexdigest()


class ExecutionAuthority:
    """与复制授权分开签发；仅可信宿主在用户确认完整清单后调用 issue。"""
    def __init__(self, secret):
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError('execution authority needs 32 secret bytes')
        self.key = hmac.new(secret, b'python-execution-approval-v1', hashlib.sha256).digest()

    def issue(self, manifest, *, confirmed, lifetime=300):
        if confirmed is not True or type(lifetime) is not int or not 1 <= lifetime <= 900:
            raise SandboxDenied('EXPLICIT_EXECUTION_CONFIRMATION_REQUIRED')
        value = {'manifest_sha256': manifest.digest(), 'expires_at': int(time.time()) + lifetime,
                 'approval_id': uuid.uuid4().hex, 'version': 1}
        return {'approval': value, 'signature': hmac.new(self.key, canonical(value), hashlib.sha256).hexdigest()}

    def verify(self, permit, manifest):
        try:
            value = permit['approval']
            expected = hmac.new(self.key, canonical(value), hashlib.sha256).hexdigest()
            if (not hmac.compare_digest(expected, permit['signature']) or time.time() >= value['expires_at']
                    or value['manifest_sha256'] != manifest.digest() or value['version'] != 1):
                raise SandboxDenied('EXECUTION_APPROVAL_INVALID_OR_EXPIRED')
            return value
        except (TypeError, KeyError, ValueError) as exc:
            raise SandboxDenied('EXECUTION_APPROVAL_INVALID_OR_EXPIRED') from exc
