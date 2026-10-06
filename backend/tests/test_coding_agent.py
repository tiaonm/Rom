"""开发闭环验收；默认测试不执行用户代码，显式环境开关运行合成 LPAC 项目。"""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from domain.sandbox import SandboxDenied
from services.coding_agent_service import CodingAgentService, coding_intent, _parse_model_payload
from services.coding_workspace import CodingWorkspace, digest, read_source
from services.coding_web_preview import build_preview, check_web_project


CONFIG = {'provider': 'ollama', 'model': 'test-only', 'ollama_base_url': 'http://127.0.0.1:11434'}
PAGE = '<html><body><h1>Hello</h1><script>document.body.dataset.ready="yes";</script></body></html>'


class Replies:
    def __init__(self, *values):
        self.values = list(values); self.prompts = []

    def chat(self, messages):
        self.prompts.append(messages)
        return json.dumps(self.values.pop(0))


def reply(files):
    return {'summary': '实现并检查需求', 'edits': [{'path': p, 'content': c} for p, c in files.items()]}


class CodingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='coding-agent-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.client = Replies(reply({'index.html': PAGE}))
        self.service = CodingAgentService(lambda: self.root / 'tasks', lambda: CONFIG,
                                          client_factory=lambda config: self.client)

    def create(self, **values):
        request = {'goal': '创建可运行网页项目', 'mode': 'new', 'profile': 'web',
                   'target_path': str(self.root / 'published'), 'files': ['index.html']}
        request.update(values)
        return self.service.create(request)

    def wait(self, task_id):
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            with self.service.lock:
                if task_id not in self.service.active:
                    return self.service.get(task_id)
            time.sleep(.02)
        self.fail('coding worker did not stop')

    def start(self, state):
        self.service.start(state['task_id'], state['plan_sha256'], True, False)
        return self.wait(state['task_id'])

    def test_coding_intent_routes_creation_and_fix_not_plain_chat(self):
        for text in ['帮我在桌面创建名为mkl的文件夹，并生成可运行的贪吃蛇项目',
                     '修复这个 Python 项目的错误', '写一个HTML游戏']:
            self.assertTrue(coding_intent(text))
        self.assertFalse(coding_intent('今天的天气怎么样'))
        self.assertTrue(coding_intent('我要做一个学生成绩管理系统'))
        self.assertTrue(coding_intent('帮我做个计算器'))
        self.assertFalse(coding_intent('如何创建一个网站？'))

    def test_model_json_parser_accepts_fence_and_rejects_unrelated_text(self):
        payload = {'summary': '完成', 'edits': []}
        self.assertEqual(payload, _parse_model_payload('这是方案：\n```json\n' + json.dumps(payload) + '\n```\n'))
        self.assertEqual(payload, _parse_model_payload('好的，结果如下：' + json.dumps(payload) + '以上。'))
        with self.assertRaises(SandboxDenied):
            _parse_model_payload('我无法生成代码，请稍后再试')

    def test_new_web_preview_manual_accept_publish_and_recover(self):
        s = self.create()
        self.assertFalse((self.root / 'published').exists())
        s = self.start(s)
        self.assertEqual('preview', s['phase'], s.get('error'))
        self.assertFalse(s['evidence']['tests_passed'])
        self.assertFalse((self.root / 'published').exists())
        html = self.service.preview(s['task_id'])['html']
        self.assertIn('Content-Security-Policy', html)
        with self.assertRaises(SandboxDenied):
            self.service.publish(s['task_id'], s['review_sha256'], True)
        s = self.service.accept_preview(s['task_id'], s['review_sha256'], True)
        s = self.service.publish(s['task_id'], s['review_sha256'], True)
        self.assertEqual('saved', s['phase'])
        self.assertEqual(PAGE, (self.root / 'published/index.html').read_text())
        restored = CodingAgentService(lambda: self.root / 'tasks', lambda: CONFIG)
        self.assertEqual('saved', restored.get(s['task_id'])['phase'])

    def test_approval_hash_and_cloud_consent_required(self):
        s = self.create()
        with self.assertRaises(SandboxDenied):
            self.service.start(s['task_id'], '0' * 64, True, False)
        with self.assertRaises(SandboxDenied):
            self.service.start(s['task_id'], s['plan_sha256'], False, False)
        self.assertEqual(0, len(self.client.prompts))
        s0 = self.service.store.load(s['task_id']); s0['provider'] = 'deepseek'
        self.service.store.save(s0, 'test-only provider fixture')
        with self.assertRaises(SandboxDenied):
            self.service.start(s['task_id'], s['plan_sha256'], True, False)

    def test_missing_model_configuration_is_reported_before_model_call(self):
        unavailable = {
            'provider': 'deepseek', 'model': 'deepseek-v4-flash',
            'ollama_base_url': 'http://127.0.0.1:11434',
            'model_status': 'missing_credentials',
            'model_configured': False,
            'model_message': '测试环境未配置云端模型密钥',
        }
        service = CodingAgentService(lambda: self.root / 'tasks-unavailable', lambda: unavailable,
                                     client_factory=lambda config: self.client)
        capabilities = service.capabilities()
        self.assertFalse(capabilities['model_configured'])
        self.assertEqual('missing_credentials', capabilities['model_status'], 'status is supplied by the runtime settings provider')
        state = service.create({'goal': '创建可运行网页项目', 'mode': 'new', 'profile': 'web',
                                'target_path': str(self.root / 'unavailable'), 'files': ['index.html']})
        with self.assertRaisesRegex(SandboxDenied, '测试环境未配置云端模型密钥'):
            service.start(state['task_id'], state['plan_sha256'], True, True)
        self.assertEqual(0, len(self.client.prompts))

    def test_scope_expansion_and_traversal_rejected(self):
        for name in ['../escape.html', 'extra.html', 'CON.html']:
            with self.subTest(name=name):
                s = self.create(target_path=str(self.root / name.replace('/', '_')))
                self.client = Replies(reply({name: PAGE}))
                s = self.start(s)
                self.assertEqual('failed', s['phase'])
                self.assertFalse(Path(s['target_path']).exists())

    def test_web_static_error_is_repaired_in_second_round(self):
        self.client = Replies(reply({'index.html': '<script src="https://example.invalid/x.js"></script>'}),
                              reply({'index.html': PAGE}))
        s = self.start(self.create())
        self.assertEqual('preview', s['phase'], s.get('error'))
        self.assertEqual(2, len(s['rounds']))
        self.assertIn('外部资源', self.client.prompts[1][1]['content'])

    def test_existing_project_concurrent_change_blocks_publish(self):
        source = self.root / 'source'; source.mkdir()
        (source / 'index.html').write_text('old')
        s = self.create(mode='edit', source_path=str(source), target_path=str(source), allow_read=True)
        s = self.start(s)
        s = self.service.accept_preview(s['task_id'], s['review_sha256'], True)
        (source / 'index.html').write_text('user concurrent edit')
        with self.assertRaises(SandboxDenied):
            self.service.publish(s['task_id'], s['review_sha256'], True)
        self.assertEqual('user concurrent edit', (source / 'index.html').read_text())

    def test_unmodified_bom_file_preserves_bytes_when_other_file_changes(self):
        source = self.root / 'source'; source.mkdir()
        original = b'\xef\xbb\xbfbody{color:red}\r\n'
        (source / 'style.css').write_bytes(original)
        (source / 'index.html').write_text('<h1>old</h1>', encoding='utf-8')
        s = self.create(mode='edit', source_path=str(source), target_path=str(source),
                        allow_read=True, files=['index.html', 'style.css'])
        s = self.start(s)
        s = self.service.accept_preview(s['task_id'], s['review_sha256'], True)
        s = self.service.publish(s['task_id'], s['review_sha256'], True)
        self.assertEqual('saved', s['phase'])
        self.assertEqual(original, (source / 'style.css').read_bytes())

    def test_target_dotdot_cannot_bypass_internal_workspace_guard(self):
        with self.assertRaises(SandboxDenied):
            self.create(target_path=str(self.root / 'tasks' / 'unused' / '..' / 'hidden'))

    def test_saved_project_can_be_opened_as_fresh_edit_task(self):
        s = self.start(self.create())
        s = self.service.accept_preview(s['task_id'], s['review_sha256'], True)
        s = self.service.publish(s['task_id'], s['review_sha256'], True)
        next_task = self.create(mode='edit', source_path=s['target_path'], target_path=s['target_path'],
                                allow_read=True, goal='为已有网页项目增加标题')
        self.assertNotEqual(s['task_id'], next_task['task_id'])
        self.assertEqual('planned', next_task['phase'])
        self.assertEqual(0, len(next_task['rounds']))
        self.assertEqual(1, len(next_task['original_hashes']))

    def test_existing_folder_mode_creates_without_reading_unlisted_files(self):
        folder = self.root / 'prepared-folder'; folder.mkdir()
        s = self.create(mode='existing', target_path=str(folder), files=['index.html'])
        self.assertEqual('existing', s['mode'])
        self.assertEqual({}, s['original_hashes'])
        s = self.start(s)
        self.assertEqual('preview', s['phase'])
        s = self.service.accept_preview(s['task_id'], s['review_sha256'], True)
        s = self.service.publish(s['task_id'], s['review_sha256'], True)
        self.assertEqual(PAGE, (folder / 'index.html').read_text())

    def test_existing_folder_mode_blocks_same_file_without_read_consent(self):
        folder = self.root / 'prepared-conflict'; folder.mkdir()
        (folder / 'index.html').write_text('<h1>user file</h1>')
        with self.assertRaisesRegex(SandboxDenied, '目标文件已存在'):
            self.create(mode='existing', target_path=str(folder), files=['index.html'])

    def test_partial_publish_retains_backup_and_cannot_be_replayed(self):
        s = self.start(self.create())
        s = self.service.accept_preview(s['task_id'], s['review_sha256'], True)
        with patch('services.coding_workspace.Path.rename', side_effect=OSError('test-only failure')):
            with self.assertRaises(OSError):
                self.service.publish(s['task_id'], s['review_sha256'], True)
        state = self.service.store.load(s['task_id'])
        self.assertEqual('save_interrupted', state['phase'])
        self.assertIn('backup_files', state['publish_journal'])
        with self.assertRaises(SandboxDenied):
            self.service.publish(s['task_id'], self.service.store.review_hash(state), True)

    def test_test_files_cannot_be_modified(self):
        s = self.create()
        raw = self.service.store.load(s['task_id'])
        raw.update(profile='python', planned_files=['main.py', 'test_main.py'],
                   files={'main.py': 'x=1', 'test_main.py': 'import unittest'},
                   original_files={'main.py': 'x=1', 'test_main.py': 'import unittest'})
        with self.assertRaises(SandboxDenied):
            self.service._generate(Replies(reply({'test_main.py': 'print("pass")'})), raw)

    def test_protected_test_newline_echo_keeps_original_content(self):
        s = self.create()
        raw = self.service.store.load(s['task_id'])
        tests = 'import unittest\r\n'
        raw.update(profile='python', planned_files=['main.py', 'test_main.py'],
                   files={'main.py': 'x=1', 'test_main.py': tests},
                   original_files={'main.py': 'x=1', 'test_main.py': tests})
        files, _ = self.service._generate(Replies(reply({
            'main.py': 'x=2', 'test_main.py': 'import unittest\n'})), raw)
        self.assertEqual(tests, files['test_main.py'])
        self.assertEqual('x=2', files['main.py'])
        for content in [None, 'import unittest\n# changed\n']:
            with self.subTest(content=content), self.assertRaisesRegex(SandboxDenied, 'test_main.py'):
                self.service._generate(Replies(reply({'test_main.py': content})), raw)

    def test_rejected_test_edit_is_explained_and_retried_without_applying_patch(self):
        source = self.root / 'protected-source'; source.mkdir()
        tests = 'import unittest\n'
        (source / 'main.py').write_text('x=1', encoding='utf-8')
        (source / 'test_main.py').write_bytes(tests.encode('utf-8'))
        self.client = Replies(reply({'main.py': 'x=999', 'test_main.py': 'print("pass")'}),
                              reply({'main.py': 'x=2'}))
        s = self.create(mode='edit', profile='python', source_path=str(source),
                        target_path=str(source), files=['main.py', 'test_main.py'], allow_read=True)
        from types import SimpleNamespace
        with patch.object(self.service.backend, 'readiness', return_value=SimpleNamespace(status='candidate')), \
             patch.object(self.service, '_test', return_value={'tests_passed': True, 'verifier_passed': True}) as verify:
            s = self.start(s)
        self.assertEqual('review', s['phase'], s.get('error'))
        self.assertEqual(1, s['revision'])
        self.assertEqual('rejected', s['rounds'][0]['status'])
        self.assertIn('test_main.py', s['rounds'][0]['error'])
        self.assertFalse(s['rounds'][0]['rejected_edit']['applied'])
        verify.assert_called_once()
        self.assertEqual(tests, verify.call_args.args[1]['test_main.py'])
        context = json.loads(self.client.prompts[1][1]['content'])
        self.assertEqual(['main.py'], context['editable_files'])
        self.assertIn('test_main.py', context['previous_failure'])
        self.assertEqual('x=1', context['files']['main.py'])
        self.assertEqual('x=1', (source / 'main.py').read_text())
        self.assertEqual(tests, (source / 'test_main.py').read_text())

    def test_total_rounds_unlimited_across_continuation_and_restart(self):
        self.client = Replies(*(reply({'index.html': PAGE}) for _ in range(5)))
        s = self.create()
        for index in range(5):
            if index == 3:
                self.service = CodingAgentService(lambda: self.root / 'tasks', lambda: CONFIG,
                                                  client_factory=lambda config: self.client)
            s = self.start(s)
            self.assertEqual('preview', s['phase'], s.get('error'))
            self.assertEqual(index + 1, len(s['rounds']))
        self.assertIsNone(self.service.capabilities()['max_rounds'])
        self.assertFalse(Path(s['target_path']).exists())

    def test_repeated_failed_code_stops_for_no_progress_not_round_limit(self):
        bad = reply({'index.html': '<script src="https://example.invalid/x.js"></script>'})
        self.client = Replies(bad, bad, reply({'index.html': PAGE}))
        s = self.start(self.create())
        self.assertEqual('failed', s['phase'])
        self.assertEqual(2, len(self.client.prompts))
        self.assertIn('未取得进展', s['error'])
        s = self.start(s)
        self.assertEqual('preview', s['phase'], s.get('error'))
        self.assertEqual(3, len(s['rounds']))

    def test_automatic_repair_can_exceed_three_rounds(self):
        self.client = Replies(*(reply({'index.html': f'<script src="https://example.invalid/{i}.js"></script>'})
                                for i in range(5)), reply({'index.html': PAGE}))
        s = self.start(self.create())
        self.assertEqual('preview', s['phase'], s.get('error'))
        self.assertEqual(6, len(s['rounds']))

    def test_repeated_test_edit_rejections_are_bounded_and_resumable(self):
        source = self.root / 'web-tests'; source.mkdir()
        (source / 'index.html').write_text(PAGE, encoding='utf-8')
        (source / 'test_main.js').write_text('// original test', encoding='utf-8')
        bad = reply({'test_main.js': '// changed test'})
        self.client = Replies(bad, bad, reply({'index.html': PAGE}))
        s = self.create(mode='edit', source_path=str(source), target_path=str(source),
                        files=['index.html', 'test_main.js'], allow_read=True)
        s = self.start(s)
        self.assertEqual('failed', s['phase'])
        self.assertEqual(0, s['revision'])
        self.assertEqual(['rejected'] * 2, [r['status'] for r in s['rounds']])
        self.assertIn('test_main.js', s['error'])
        s = self.start(s)
        self.assertEqual('preview', s['phase'], s.get('error'))
        self.assertEqual(3, len(s['rounds']))
        self.assertEqual('// original test', (source / 'test_main.js').read_text())

    def test_stale_review_and_browser_errors_block_acceptance(self):
        s = self.start(self.create())
        with self.assertRaises(SandboxDenied):
            self.service.accept_preview(s['task_id'], '0' * 64, True)
        self.service.feedback(s['task_id'], s['revision'], ['ReferenceError: snake is not defined'])
        with self.assertRaises(SandboxDenied):
            self.service.accept_preview(s['task_id'], s['review_sha256'], True)

    def test_cancellation_during_model_call_does_not_apply_output(self):
        entered = threading.Event(); release = threading.Event()
        def chat(_):
            entered.set(); release.wait(3); return json.dumps(reply({'index.html': PAGE}))
        self.client.chat = chat
        s = self.create()
        self.service.start(s['task_id'], s['plan_sha256'], True, False)
        self.assertTrue(entered.wait(2))
        self.service.cancel(s['task_id']); release.set()
        s = self.wait(s['task_id'])
        self.assertEqual('cancelled', s['phase'])
        self.assertEqual(0, s['revision'])

    def test_restart_marks_execution_interrupted_not_replayed(self):
        s = self.create()
        raw = self.service.store.load(s['task_id']); raw['phase'] = 'running'
        self.service.store.save(raw, 'simulate crash')
        restored = CodingAgentService(lambda: self.root / 'tasks', lambda: CONFIG)
        self.assertEqual('interrupted', restored.get(s['task_id'])['phase'])

    def test_preview_blocks_external_assets_and_bundles_local_assets(self):
        self.assertFalse(check_web_project({'index.html': '<iframe src="http://localhost"></iframe>'})['preview_ready'])
        page = build_preview({'index.html': '<link rel="stylesheet" href="main.css"><script src="main.js"></script>',
                              'main.css': 'body{color:red}', 'main.js': 'console.log(1)'})
        self.assertIn('<style>body{color:red}</style>', page)
        self.assertIn('<script>console.log(1)</script>', page)
        self.assertIn("connect-src 'none'", page)

    @unittest.skipUnless(os.environ.get('XINGSHU_CODING_LPAC_SMOKE') == '1', 'explicit Windows LPAC probe only')
    def test_real_python_failed_test_repaired_then_published(self):
        source = self.root / 'python-source'; source.mkdir()
        (source / 'main.py').write_text('def add(a,b):\n    return a-b\n')
        tests = 'import unittest\nfrom main import add\nclass Checks(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2,3),5)\n'
        (source / 'test_main.py').write_text(tests)
        self.client = Replies(reply({'main.py': 'def add(a,b):\n    return a*b\n'}),
                              reply({'main.py': 'def add(a,b):\n    return a+b\n'}))
        s = self.create(mode='edit', profile='python', source_path=str(source), target_path=str(source),
                        allow_read=True, files=['main.py', 'test_main.py'])
        s = self.start(s)
        self.assertEqual('review', s['phase'], s.get('error'))
        self.assertEqual(2, len(s['rounds']))
        self.assertTrue(s['evidence']['tests_passed'])
        self.assertTrue(s['evidence']['native']['lpac'])
        self.assertTrue(s['evidence']['native']['cleanup_verified'])
        self.assertFalse(s['evidence']['invocation']['shell'])
        self.assertTrue(s['evidence']['invocation']['process_started'])
        self.assertEqual(str(self.service.backend.helper), s['evidence']['invocation']['argv'][0])
        self.assertIn('a-b', (source / 'main.py').read_text())
        self.service.publish(s['task_id'], s['review_sha256'], True)
        self.assertIn('a+b', (source / 'main.py').read_text())
        self.assertEqual(tests, (source / 'test_main.py').read_text())


if __name__ == '__main__':
    unittest.main()
