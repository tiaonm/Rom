"""S0.5 边界验收：验证真实拒绝和零副作用，不仅检查政策字符串。"""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runtime.execution_policy import ExecutionPolicy, PolicyDenied, require_capability
from services.project_inspection_service import ProjectInspectionService
from runtime.tool_adapters import ToolAdapterRegistry, ToolExecutionRequest


class StaticInspectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # Windows TEMP may contain an 8.3 username; policies bind the resolved root.
        self.root = Path(self.temp.name).resolve(strict=True)
        self.service = ProjectInspectionService()

    def test_repository_scripts_are_text_not_executed(self):
        (self.root / 'setup.py').write_text("raise RuntimeError('must never run')", encoding='utf-8')
        (self.root / 'main.py').write_text("open('owned.txt','w').write('bad')", encoding='utf-8')
        (self.root / 'package.json').write_text(json.dumps({'scripts': {'postinstall': 'touch owned.txt'}}), encoding='utf-8')
        (self.root / '.env').write_text('API_KEY=never-show', encoding='utf-8')
        with patch('subprocess.Popen', side_effect=AssertionError('subprocess forbidden')), patch('socket.socket', side_effect=AssertionError('network forbidden')):
            result = self.service.inspect(str(self.root), allow_read=True)
        self.assertFalse((self.root / 'owned.txt').exists())
        self.assertFalse(result['executed_repository_code'])
        self.assertIn('main.py', result['entry_candidates'])
        self.assertIn('package.json', result['dependency_manifests'])
        self.assertNotIn('never-show', json.dumps(result))
        self.assertTrue(all(len(row['sha256']) == 64 for row in result['sources']))

    def test_missing_read_consent_has_zero_reads(self):
        with patch('services.project_inspection_service.safe_directory') as probe:
            with self.assertRaises(PolicyDenied):
                self.service.inspect(str(self.root))
            probe.assert_not_called()

    def test_policy_cannot_expand_scope_or_execute(self):
        for policy in (ExecutionPolicy(self.root, (self.root,), allow_subprocess=True),
                       ExecutionPolicy(self.root, (self.root.parent,)),
                       ExecutionPolicy(self.root, (self.root,), allow_network=True),
                       ExecutionPolicy(self.root, (self.root,), writable_roots=(self.root,))):
            with self.assertRaises(PolicyDenied):
                self.service.inspect(str(self.root), allow_read=True, policy=policy)

    def test_large_files_and_entry_budget_return_partial(self):
        (self.root / 'big.txt').write_bytes(b'x' * 600000)
        result = self.service.inspect(str(self.root), allow_read=True)
        self.assertEqual('partial', result['status'])
        self.assertEqual(0, result['bytes_read'])
        self.assertEqual('SIZE_LIMIT', result['omitted'][0]['reason'])
        (self.root / 'more.txt').write_text('more', encoding='utf-8')
        result = self.service.inspect(str(self.root), allow_read=True,
            policy=ExecutionPolicy(self.root, (self.root,), max_entries=1))
        self.assertIn('BUDGET_EXHAUSTED', [r['reason'] for r in result['omitted']])

    def test_reparse_detection_does_not_require_symlink_privilege(self):
        (self.root / 'linked.py').write_text('secret', encoding='utf-8')
        with patch.object(self.service, '_is_link', return_value=True):
            result = self.service.inspect(str(self.root), allow_read=True)
        self.assertEqual([], result['sources'])
        self.assertEqual('LINK_DENIED', result['omitted'][0]['reason'])

    def test_real_directory_link_cannot_escape_scope(self):
        import os
        import subprocess
        target = self.root / 'private'
        scope = self.root / 'workspace'
        target.mkdir(); scope.mkdir()
        (target / 'secret.py').write_text('must stay outside', encoding='utf-8')
        link = scope / 'linked'
        if os.name == 'nt':
            # Junction 不需要开启开发者模式，避免关键边界验收因 symlink 权限长期跳过。
            process = subprocess.run(['cmd', '/d', '/c', 'mklink', '/J', str(link), str(target)],
                capture_output=True, timeout=5)
            self.assertEqual(0, process.returncode)
        else:
            link.symlink_to(target, target_is_directory=True)
        try:
            result = self.service.inspect(str(scope), allow_read=True)
            self.assertEqual([], result['sources'])
            self.assertEqual('LINK_DENIED', result['omitted'][0]['reason'])
            with self.assertRaises(ValueError):
                self.service.inspect(str(link), allow_read=True)
        finally:
            # Windows rmdir 只移除当前测试创建的 junction，不遍历目标目录。
            os.rmdir(link) if os.name == 'nt' else link.unlink()
        self.assertTrue((target / 'secret.py').exists())

    def test_unregistered_execution_cannot_reach_adapter(self):
        for name in ('process.test', 'shell.exec', 'dependency.install', 'process.build'):
            with self.assertRaises(PolicyDenied):
                require_capability(name)
            result = ToolAdapterRegistry().execute(ToolExecutionRequest('j', 't', name, '1', 1, {}, (), False, 10))
            self.assertEqual('POLICY_DENIED', result.error_code)

    def test_direct_legacy_service_calls_are_blocked(self):
        from services.windows_automation import WindowsAutomation, FileOp, ClickAction
        from services.automation_facade import WindowsAutomationService
        from runtime.local_tasks import LocalTaskRuntime
        with patch('subprocess.Popen', side_effect=AssertionError('must not launch')):
            for callback in (lambda: WindowsAutomation().execute_command('echo bypass'),
                             lambda: WindowsAutomation().launch_app('anything.exe'),
                             lambda: WindowsAutomationService(None).launch_app('settings', []),
                             lambda: FileOp('create', destination=str(self.root / 'owned.txt')).execute(),
                             lambda: ClickAction(1, 2).execute(),
                             lambda: LocalTaskRuntime(None, None, None).run_application_launch('x', 'y')):
                with self.assertRaises(PolicyDenied):
                    callback()
        self.assertFalse((self.root / 'owned.txt').exists())

    def test_application_dispatch_cannot_smuggle_code_execution(self):
        for path, args in [('C:/Python/python.exe', []), ('C:/apps/editor.exe', ['-c', 'command'])]:
            result = ToolAdapterRegistry().execute(ToolExecutionRequest('j', 't', 'application.launch', '1', 1,
                {'arguments': args, 'launch_manifest': {'executable_path': path}}, (), False, 10))
            self.assertEqual('POLICY_DENIED', result.error_code)

    def test_application_environment_drops_worker_and_model_secrets(self):
        import os
        from runtime.execution_policy import application_environment
        with patch.dict(os.environ, {'ASTRACORE_WORKER_TOKEN': 'test-only-token', 'DEEPSEEK__API_KEY': 'test-only-key'}):
            environment = application_environment()
        self.assertNotIn('ASTRACORE_WORKER_TOKEN', environment)
        self.assertNotIn('DEEPSEEK__API_KEY', environment)


class EntryPointHttpTests(unittest.TestCase):
    def test_http_denial_precedes_handler_including_trailing_slash(self):
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from api.entrypoint_governance import install_entrypoint_governance
        app = Starlette()
        invoked = []
        @app.route('/api/v1/automation/retry/{task_id}', methods=['POST'])
        async def dangerous(request):
            invoked.append(request.path_params['task_id'])
            return JSONResponse({'executed': True})
        @app.route('/api/v2/system/software_scans', methods=['POST'])
        async def scanned(request):
            return JSONResponse({'scan': True})
        install_entrypoint_governance(app)
        async def request(path):
            events = []
            async def receive():
                return {'type': 'http.request', 'body': b'{}', 'more_body': False}
            async def send(event):
                events.append(event)
            await app({'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1',
                'method': 'POST', 'scheme': 'http', 'server': ('test', 80), 'client': ('127.0.0.1', 1),
                'root_path': '', 'query_string': b'', 'path': path, 'headers': []}, receive, send)
            return events[0]['status']
        for path in ('/api/v1/automation/retry/1', '/api/v1/automation/retry/1/', '/api/v1/unreviewed'):
            self.assertEqual(410, asyncio.run(request(path)))
        self.assertEqual(403, asyncio.run(request('/api/v2/automation/retry/1')))
        self.assertEqual(403, asyncio.run(request('/api/v2/unreviewed')))
        self.assertEqual([], invoked)
        self.assertEqual(200, asyncio.run(request('/api/v2/system/software_scans')))


if __name__ == '__main__':
    unittest.main()
