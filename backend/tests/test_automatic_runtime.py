"""真实后端和两个子 Worker 的整链路验收；只操作临时目录，不调用模型。"""
import json
import hashlib
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import urllib.error

import psutil


@unittest.skipUnless(os.environ.get("ASTRACORE_RUNTIME_SMOKE") == "1", "runtime smoke opt-in")
class AutomaticRuntimeTests(unittest.TestCase):
    app_module = 'main:app'
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        executable = Path(sys.executable).resolve()
        # 仅在临时白名单登记测试解释器，应用通路只做预演，不运行用户软件。
        (self.root / "application_preferences.json").write_text(json.dumps({
            "aliases": {}, "favorites": [], "manual_apps": {"test.python": str(executable)},
            "allowed_apps": {"test.python": {"path": str(executable),
                "sha256": hashlib.sha256(executable.read_bytes()).hexdigest(), "added_at": "test"}}
        }), encoding="utf-8")
        # Separate reader handles can retain diagnostics without moving the child
        # process's output offset. Only synthetic test traffic uses this file.
        self.log = tempfile.NamedTemporaryFile(mode="a+b", buffering=0, suffix="-runtime-smoke.log", delete=False)
        self.log_path = Path(self.log.name)
        self.addCleanup(self.log_path.unlink, missing_ok=True)
        self.addCleanup(self.log.close)
        self.workers = []
        self.process = None
        self.addCleanup(self.stop_backend)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.start_backend()

    def request(self, method, path, payload=None, key=None):
        headers = dict(getattr(self, "headers", {}))
        if key:
            headers["Idempotency-Key"] = key
        headers["Content-Type"] = "application/json"
        headers["Origin"] = "http://127.0.0.1:3000"
        data = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                return json.load(response)["data"]
        except urllib.error.HTTPError as exc:
            message = f"HTTP {exc.code}: {exc.read().decode()}"
            if exc.code >= 500:
                # These children use synthetic inputs and an empty provider key.
                # Preserve the server traceback before temporary logs are removed.
                with self.log_path.open("rb") as diagnostics:
                    diagnostics.seek(0, os.SEEK_END)
                    diagnostics.seek(max(0, diagnostics.tell() - 24000))
                    message += "\nisolated backend diagnostics:\n" + diagnostics.read().decode("utf-8", errors="replace")
            self.fail(message)
        except TimeoutError as exc:
            with self.log_path.open("rb") as diagnostics:
                diagnostics.seek(0, os.SEEK_END)
                diagnostics.seek(max(0, diagnostics.tell() - 24000))
                tail = diagnostics.read().decode("utf-8", errors="replace")
            raise TimeoutError(f"{method} {path} exceeded 5s; isolated backend diagnostics:\n{tail}") from exc

    def start_backend(self):
        env = os.environ.copy()
        env.update(DATABASE__URL=f"sqlite:///{(self.root / 'tasks.db').as_posix()}",
                   ASTRACORE_AUTO_WORKERS="1", ASTRACORE_WORKER_API_URL=f"http://127.0.0.1:{self.port}",
                   ASTRACORE_WORKER_ROOT_SECRET="isolated-auto-runtime-test-root",
                   DEEPSEEK__API_KEY="", PYTHONUNBUFFERED="1", ASTRACORE_LOG_DIR=str(self.root / "logs"))
        self.headers = {}
        # Several suites reuse these lifecycle methods without inheriting this class.
        app_module = getattr(self, 'app_module', 'main:app')
        if app_module == 'tools.p0_fixture_app:app':
            env['P0_FIXTURE_ROOT'] = str(self.root)
            env['ASTRACORE_TEST_DIAGNOSTIC_APP'] = 'p0'
        else:
            env.pop('ASTRACORE_TEST_DIAGNOSTIC_APP', None)
        if app_module in {'main:app', 'tools.p0_fixture_app:app'}:
            app_module = 'tools.runtime_diagnostics_app:app'
        self.process = subprocess.Popen([sys.executable, "-m", "uvicorn", app_module, "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=Path(__file__).resolve().parents[1], env=env, stdout=self.log, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                with self.log_path.open("rb") as diagnostics:
                    diagnostics.seek(0, os.SEEK_END)
                    diagnostics.seek(max(0, diagnostics.tell() - 12000))
                    tail = diagnostics.read().decode("utf-8", errors="replace")
                self.fail("isolated backend exited during startup:\n" + tail)
            try:
                auth = self.request("GET", "/api/v2/auth/bootstrap")
                self.headers = {"X-Local-Control-Token": auth["token"], "X-Local-Control-Session": auth["session_id"]}
                return
            except (OSError, ConnectionError):
                time.sleep(.2)
        # Keep the original 30s gate and preserve evidence before cleanup removes
        # this synthetic child's log. A timeout is a failure, never a retry.
        with self.log_path.open("rb") as diagnostics:
            diagnostics.seek(0, os.SEEK_END)
            diagnostics.seek(max(0, diagnostics.tell() - 24000))
            tail = diagnostics.read().decode("utf-8", errors="replace")
        self.fail("isolated backend startup exceeded 30s; diagnostics:\n" + tail)

    def stop_backend(self):
        if self.process and self.process.poll() is None:
            # 模拟后端硬退出；Worker 必须凭父进程身份自行退出，不能遗留孤儿。
            self.workers += psutil.Process(self.process.pid).children(recursive=True)
            self.process.terminate()
            self.process.wait(timeout=8)
        _, alive = psutil.wait_procs(self.workers, timeout=5)
        for child in alive:
            child.kill()  # 仅清理本测试后端的子进程，避免失败测试污染环境。
        self.assertFalse(alive, "managed workers survived backend termination")
        # Retain connection diagnostics even if a slow request eventually passes;
        # the per-test temporary log is otherwise deleted by cleanup.
        with self.log_path.open('rb') as diagnostics:
            diagnostics.seek(getattr(self, '_diagnostic_offset', 0))
            observed = diagnostics.read()
            self._diagnostic_offset = diagnostics.tell()
        for line in observed.decode('utf-8', errors='replace').splitlines():
            if line.startswith('RUNTIME_SMOKE_DATABASE_STATE'):
                print(line, flush=True)

    def wait_phase(self, task_id, phase):
        deadline = time.monotonic() + 25
        latest = None
        while time.monotonic() < deadline:
            latest = self.request("GET", f"/api/v2/tasks/{task_id}/orchestration")
            if latest["phase"] == phase:
                return latest
            time.sleep(.25)
        self.fail(f"expected {phase}; last snapshot={latest}")

    def test_dialogue_to_anchor_approval_acceptance_and_recovery(self):
        """从大白话开始，证明确认方案、执行审批和用户验收没有合并。"""
        source = self.root / 'report-2026-09.pdf'
        source.write_bytes(b'%PDF-1.4 dialogue evidence')
        (self.root / 'unknown.pdf').write_bytes(b'%PDF-1.4 unchanged')
        draft = self.request('POST', '/api/v2/action-dialogue/turn', {'text': '帮我整理 PDF'})
        self.assertEqual('root_path', draft['field'])
        draft = self.request('POST', '/api/v2/action-dialogue/turn', {'text': '', 'token': draft['token'], 'selections': {'root_path': str(self.root)}})
        self.assertEqual('date_source', draft['field'])
        draft = self.request('POST', '/api/v2/action-dialogue/turn', {'text': '按文件名年月', 'token': draft['token']})
        self.assertEqual('preview_ready', draft['status'])
        task = self.request('POST', '/api/v2/action-dialogue/confirm', {'token': draft['token']})
        task_id = task['task_id']
        replay = self.request('POST', '/api/v2/action-dialogue/confirm', {'token': draft['token']})
        self.assertEqual(task_id, replay['task_id'])
        awaiting = self.wait_phase(task_id, 'awaiting_approval')
        self.assertEqual('anchor', awaiting['contract_binding']['mode'])
        self.assertTrue(source.exists())
        self.request('POST', f'/api/v2/tasks/{task_id}/orchestration/approve', {}, 'dialogue-approve')
        verified = self.wait_phase(task_id, 'awaiting_acceptance')
        self.assertFalse(source.exists())
        self.assertTrue((self.root / '2026-09' / source.name).exists())
        self.request('POST', f'/api/v2/tasks/{task_id}/acceptance', {'expected_task_version': verified['task_version']}, 'dialogue-acceptance')
        completed = self.wait_phase(task_id, 'completed')
        recovery = self.request('POST', f'/api/v2/tasks/{task_id}/file-recovery', {'expected_version': completed['task_version']}, 'dialogue-recovery')
        self.wait_phase(recovery['task_id'], 'awaiting_approval')
        self.request('POST', f"/api/v2/tasks/{recovery['task_id']}/orchestration/approve", {}, 'dialogue-recovery-approve')
        self.wait_phase(recovery['task_id'], 'completed')
        self.assertEqual(b'%PDF-1.4 dialogue evidence', source.read_bytes())

    def test_dialogue_application_and_legacy_chat_do_not_launch(self):
        draft = self.request('POST', '/api/v2/action-dialogue/turn', {'text': '启动 test.python'})
        self.assertEqual('preview_ready', draft['status'])
        task = self.request('POST', '/api/v2/action-dialogue/confirm', {'token': draft['token']})
        self.wait_phase(task['task_id'], 'awaiting_approval')
        legacy = self.request('POST', '/api/v2/chat/completions', {'messages': [{'role': 'user', 'content': '启动 test.python'}], 'session_id': 'chat-dialogue-test'})
        self.assertEqual('preview_ready', legacy['trusted_dialogue']['status'])
        current = self.request('GET', f"/api/v2/tasks/{task['task_id']}")
        self.request('POST', f"/api/v2/tasks/{task['task_id']}/cancel", {'expected_version': current['version']}, 'dialogue-app-cancel')

    def test_automatic_approval_restart_and_verified_completion(self):
        source = self.root / "sample.txt"
        source.write_text("temporary controlled evidence", encoding="utf-8")
        start = self.request("POST", "/api/v2/orchestrations", {
            "goal": "仅整理测试文件", "template_id": "file.organize",
            "intent": {"root_path": str(self.root), "moves": [{"source": "sample.txt", "destination": "archive/sample.txt"}]},
            "max_runtime_seconds": 600}, "automatic-start-test")
        task_id = start["task_id"]
        awaiting = self.wait_phase(task_id, "awaiting_approval")
        self.assertTrue(awaiting["runtime"]["enabled"])
        self.assertEqual(2, len(awaiting["runtime"]["workers"]))
        self.assertTrue(source.exists())
        # 不发 advance、不批准；关闭页面或重启后端不能代替用户批准。
        self.stop_backend()
        self.start_backend()
        awaiting = self.wait_phase(task_id, "awaiting_approval")
        self.assertTrue(source.exists())
        self.assertFalse((self.root / "archive/sample.txt").exists())
        # 杀掉一个空闲 Worker，监督器应恢复它；不接触实际用户进程。
        # Windows 虚拟环境可能含解释器启动器，必须核对完整后代树和服务端托管 PID。
        children = psutil.Process(self.process.pid).children(recursive=True)
        worker_pid = awaiting["runtime"]["workers"][0]["pid"]
        self.assertIn(worker_pid, [child.pid for child in children])
        crashed = psutil.Process(worker_pid)
        crashed.kill()
        crashed.wait(timeout=5)
        self.request("POST", f"/api/v2/tasks/{task_id}/orchestration/approve", {"reason": "仅授权临时测试文件"}, "automatic-approve-test")
        completed = self.wait_phase(task_id, "completed")
        self.assertEqual("passed", completed["acceptance"]["status"])
        self.assertFalse(source.exists())
        self.assertEqual("temporary controlled evidence", (self.root / "archive/sample.txt").read_text(encoding="utf-8"))
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            workers = self.request("GET", f"/api/v2/tasks/{task_id}/orchestration")["runtime"]["workers"]
            if any(worker["restarts"] > 0 and worker["state"] == "running" for worker in workers):
                break
            time.sleep(.25)
        else:
            self.fail(f"crashed Worker did not restart: {workers}")
        apps = self.request("GET", "/api/v2/system/applications")
        app = next(item for item in apps if item["name"] == "test.python")
        application = self.request("POST", "/api/v2/orchestrations", {
            "goal": "仅预演测试解释器", "template_id": "application.launch",
            "intent": {"application_id": app["application_id"], "arguments": []},
            "max_runtime_seconds": 600}, "automatic-application-test")
        self.wait_phase(application["task_id"], "awaiting_approval")

    def test_pdf_user_flow_preview_approval_result_and_separate_recovery(self):
        """不写移动 JSON 的 HTTP 场景：明确日期规则、处理跳过项、审批及恢复。"""
        source = self.root / "report-2026-09.pdf"
        source.write_bytes(b"%PDF-1.4 controlled-user-flow")
        (self.root / "unknown.pdf").write_bytes(b"no date")
        created = self.request("POST", "/api/v2/tasks", {"goal": "按文件名月份整理当前目录 PDF，不覆盖"}, "pdf-user-task")
        task = created["task"]
        task_id = task["task_id"]
        preview = self.request("POST", f"/api/v2/tasks/{task_id}/pdf-preview", {
            "expected_version": task["version"], "root_path": str(self.root), "date_source": "filename",
            "missing_policy": "skip", "conflict_policy": "skip"})
        self.assertEqual((1, 1), (preview["planned"], preview["skipped"]))
        self.assertTrue(source.exists())
        confirmed = self.request("POST", f"/api/v2/tasks/{task_id}/pdf-confirm", {"ticket": preview["ticket"]}, "pdf-user-confirm")
        self.assertEqual(task_id, confirmed["task_id"])
        awaiting = self.wait_phase(task_id, "awaiting_approval")
        self.assertIn("organizer_metadata", awaiting["intent"])
        self.assertTrue(source.exists())
        self.request("POST", f"/api/v2/tasks/{task_id}/orchestration/approve", {"reason": "仅批准已预览文件"}, "pdf-user-approve")
        completed = self.wait_phase(task_id, "completed")
        self.assertEqual("passed", completed["acceptance"]["status"])
        self.assertFalse(source.exists())
        self.assertTrue((self.root / "unknown.pdf").exists())
        recovery = self.request("POST", f"/api/v2/tasks/{task_id}/file-recovery", {
            "expected_version": completed["task_version"]}, "pdf-user-restore")
        self.assertNotEqual(task_id, recovery["task_id"])
        self.wait_phase(recovery["task_id"], "awaiting_approval")
        self.assertFalse(source.exists())  # 恢复方案绝不继承原审批。
        self.request("POST", f"/api/v2/tasks/{recovery['task_id']}/orchestration/approve", {"reason": "批准恢复原位置"}, "pdf-restore-approve")
        self.wait_phase(recovery["task_id"], "completed")
        self.assertEqual(b"%PDF-1.4 controlled-user-flow", source.read_bytes())
        self.assertFalse((self.root / "2026-09/report-2026-09.pdf").exists())
