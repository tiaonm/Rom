import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch


BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from domain.sandbox import SandboxDenied
from runtime.sandbox_backend import Wsl2SandboxBackend, WindowsSandboxBackend, create_sandbox_backend


class Wsl2SandboxBackendTests(unittest.TestCase):
    def _runner(self, outputs):
        calls = []

        def run(args, **kwargs):
            calls.append(args)
            value = outputs.get(tuple(args[1:]), (b'', 0))
            return SimpleNamespace(stdout=value[0], stderr=b'', returncode=value[1])

        return calls, run

    def test_non_windows_is_rejected_without_invoking_wsl(self):
        calls, runner = self._runner({})
        result = Wsl2SandboxBackend(runner=runner, platform_name='Linux').readiness()
        self.assertEqual('WSL_REQUIRES_WINDOWS', result.reason)
        self.assertEqual([], calls)

    def test_no_distribution_is_not_ready(self):
        calls, runner = self._runner({('--status',): (b'', 0), ('--list', '--quiet'): (b'', 0)})
        result = Wsl2SandboxBackend(runner=runner, platform_name='Windows').readiness()
        self.assertEqual('WSL_NO_DISTRIBUTION', result.reason)
        self.assertEqual(2, len(calls))

    def test_distribution_requires_hardening_attestation(self):
        calls, runner = self._runner({
            ('--status',): (b'', 0),
            ('--list', '--quiet'): ('Ubuntu\n'.encode('utf-8'), 0),
        })
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('ASTRACORE_WSL_SANDBOX_ATTESTED', None)
            result = Wsl2SandboxBackend('Ubuntu', runner=runner, platform_name='Windows').readiness()
        self.assertEqual('WSL_ISOLATION_NOT_ATTESTED', result.reason)

    def test_attestation_does_not_unlock_unreleased_executor(self):
        _, runner = self._runner({
            ('--status',): (b'', 0),
            ('--list', '--quiet'): (b'Ubuntu\n', 0),
        })
        with patch.dict(os.environ, {'ASTRACORE_WSL_SANDBOX_ATTESTED': '1'}):
            backend = Wsl2SandboxBackend('Ubuntu', runner=runner, platform_name='Windows')
            result = backend.execute('unused-job-directory', __import__('domain.sandbox', fromlist=['SandboxPolicy']).SandboxPolicy())
        self.assertEqual('WSL_EXECUTOR_NOT_RELEASED', result.reason)
        self.assertFalse(result.executed)

    def test_backend_selection_is_explicit_and_fail_closed(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('ASTRACORE_SANDBOX_BACKEND', None)
            self.assertIsInstance(create_sandbox_backend(), WindowsSandboxBackend)
        with patch.dict(os.environ, {'ASTRACORE_SANDBOX_BACKEND': 'wsl2'}):
            self.assertIsInstance(create_sandbox_backend(), Wsl2SandboxBackend)
        with patch.dict(os.environ, {'ASTRACORE_SANDBOX_BACKEND': 'host-process'}):
            with self.assertRaisesRegex(SandboxDenied, 'UNKNOWN_SANDBOX_BACKEND'):
                create_sandbox_backend()


if __name__ == '__main__':
    unittest.main()
