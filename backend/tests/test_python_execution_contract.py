"""真实 Runner 的纯合同测试；不启动进程、不读取用户项目。"""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from domain.execution_manifest import ExecutionAuthority, ExecutionManifest, protected_test
from domain.sandbox import SandboxDenied
from runtime.appcontainer_backend import AppContainerPythonBackend, tree_digest


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class ExecutionManifestTests(unittest.TestCase):
    def manifest(self, **changes):
        values = dict(task_id='task', run_id='a' * 32,
                      input_hashes={'main.py': digest('main'), 'test_main.py': digest('test')},
                      work_hashes={'main.py': digest('main2'), 'test_main.py': digest('test')},
                      writable_files=('main.py',), runtime_sha256='b' * 64, helper_sha256='c' * 64)
        values.update(changes)
        return ExecutionManifest(**values)

    def test_only_fixed_profile_and_non_test_files_are_allowed(self):
        value = self.manifest()
        value.validate()
        self.assertTrue(protected_test('tests/test_main.py'))
        with self.assertRaises(SandboxDenied):
            self.manifest(writable_files=('test_main.py',)).validate()
        with self.assertRaises(SandboxDenied):
            self.manifest(network=True).validate()

    def test_approval_binds_manifest_and_expiration(self):
        authority = ExecutionAuthority(b'x' * 32)
        value = self.manifest()
        permit = authority.issue(value, confirmed=True)
        self.assertTrue(authority.verify(permit, value)['approval_id'])
        with self.assertRaises(SandboxDenied):
            authority.verify(permit, self.manifest(timeout_seconds=31))

    def test_backend_default_is_fail_closed_without_pinned_assets(self):
        with patch.dict(os.environ, {'ASTRACORE_APPCONTAINER_ENABLED': '0'}, clear=False):
            backend = AppContainerPythonBackend.from_environment()
        self.assertEqual('APPCONTAINER_NOT_ENABLED', backend.readiness().reason)


if __name__ == '__main__':
    unittest.main()
