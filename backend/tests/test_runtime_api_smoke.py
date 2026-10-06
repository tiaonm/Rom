"""Real-process API smoke tests for Milestone 1.

The suite is opt-in because it needs ``requirements-runtime.txt`` and starts a
Windows backend subprocess. Source-only tests remain dependency-free.
"""

from __future__ import annotations

import json
import hashlib
import hmac
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import psutil
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_SMOKE_ENABLED = os.environ.get("ASTRACORE_RUNTIME_SMOKE") == "1"


def _available_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@unittest.skipUnless(RUNTIME_SMOKE_ENABLED, "set ASTRACORE_RUNTIME_SMOKE=1 to run real API tests")
class RuntimeApiSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workspace = tempfile.TemporaryDirectory()
        cls.runtime_root = Path(cls.workspace.name)
        cls.authorized_root = cls.runtime_root / "authorized"
        cls.authorized_root.mkdir()
        cls.database_path = cls.runtime_root / "runtime-smoke.db"
        # V2 生产服务只接受持久白名单；测试把当前解释器登记到临时数据库目录，
        # 后续仅用于 dry-run，不会启动任何用户应用。
        controlled_executable = Path(sys.executable).resolve()
        (cls.runtime_root / "application_preferences.json").write_text(
            json.dumps(
                {
                    "aliases": {},
                    "favorites": [],
                    "manual_apps": {"test.python": str(controlled_executable)},
                    "allowed_apps": {
                        "test.python": {
                            "path": str(controlled_executable),
                            "sha256": hashlib.sha256(controlled_executable.read_bytes()).hexdigest(),
                            "added_at": "runtime-smoke",
                        }
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        cls.port = _available_port()
        environment = os.environ.copy()
        environment["DATABASE__URL"] = f"sqlite:///{cls.database_path.as_posix()}"
        cls.worker_root_secret = "runtime-worker-root-secret-32-characters"
        environment["ASTRACORE_WORKER_ROOT_SECRET"] = cls.worker_root_secret
        environment["PYTHONUNBUFFERED"] = "1"
        # 旧流程测试显式手动控制 Worker，不让后台推进改变其逐步断言。
        environment["ASTRACORE_AUTO_WORKERS"] = "0"
        environment["ASTRACORE_LOG_DIR"] = str(cls.runtime_root / "logs")
        # 后端持续产生日志；使用临时文件而非无人消费的 PIPE，防止填满管道后挂起。
        cls.log_file = tempfile.TemporaryFile(mode="w+b")
        cls.addClassCleanup(cls.log_file.close)
        cls.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(cls.port),
            ],
            cwd=BACKEND_ROOT,
            env=environment,
            stdout=cls.log_file,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if cls.process.poll() is not None:
                cls._fail_with_log(f"backend exited with {cls.process.returncode}")
            try:
                status, body, _ = cls.request("GET", "/health")
                if status == 200 and body.get("data", {}).get("status") == "healthy":
                    return
            except OSError:
                pass
            time.sleep(0.25)
        cls._fail_with_log("backend did not become healthy within 30 seconds")

    @classmethod
    def tearDownClass(cls) -> None:
        process = getattr(cls, "process", None)
        descendants = psutil.Process(process.pid).children(recursive=True) if process and process.poll() is None else []
        if process and process.poll() is None:
            process.terminate()
            try:
                cls.backend_output, _ = process.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                cls.backend_output, _ = process.communicate(timeout=3)
        elif process:
            cls.backend_output, _ = process.communicate(timeout=3)
        cls.backend_output = cls._read_log()
        # Windows 虚拟环境启动器可能先退出，实际测试后端仍占用 SQLite。
        # 仅回收本测试启动进程的已核对后代，不按进程名清理开发服务器。
        _, alive = psutil.wait_procs(descendants, timeout=3)
        for child in alive:
            try:
                child.terminate()
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs(alive, timeout=3)
        for child in alive:
            try:
                child.kill()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(alive, timeout=3)
        if hasattr(cls, "workspace"):
            cls.workspace.cleanup()

    @classmethod
    def _fail_with_log(cls, message: str) -> None:
        if getattr(cls, "process", None) and cls.process.poll() is None:
            cls.process.terminate()
        try:
            log, _ = cls.process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            cls.process.kill()
            log, _ = cls.process.communicate(timeout=3)
        raise RuntimeError(f"{message}\n--- backend log ---\n{cls._read_log()}")

    @classmethod
    def _read_log(cls) -> str:
        # 只在进程停止后读取末尾，限制失败报告长度和内存占用。
        cls.log_file.seek(0, os.SEEK_END)
        cls.log_file.seek(max(0, cls.log_file.tell() - 16000))
        return cls.log_file.read().decode("utf-8", errors="replace")

    @classmethod
    def request(cls, method: str, path: str, payload=None, headers=None):
        request_headers = dict(headers or {})
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            f"http://127.0.0.1:{cls.port}{path}",
            data=data,
            headers=request_headers,
            method=method,
        )
        try:
            response = urllib.request.urlopen(request, timeout=8)
        except urllib.error.HTTPError as error:
            response = error
        raw = response.read().decode("utf-8")
        body = json.loads(raw) if raw else None
        normalized_headers = {key.lower(): value for key, value in response.headers.items()}
        return response.status, body, normalized_headers

    def test_index_identity_enters_preflight_without_new_trust(self) -> None:
        """通过真实索引和 HTTP 编排入口检查稳定标识，不租用 Worker 或批准真实执行。"""
        status, body, _ = self.request("GET", "/api/v2/auth/bootstrap",
                                      headers={"Origin": "http://127.0.0.1:3000"})
        self.assertEqual(200, status)
        control = body["data"]
        headers = {"X-Local-Control-Token": control["token"],
                   "X-Local-Control-Session": control["session_id"]}
        status, body, _ = self.request("GET", "/api/v2/system/applications", headers=headers)
        self.assertEqual(200, status)
        app = next(item for item in body["data"] if item["name"] == "test.python")
        self.assertTrue(app["whitelisted"])
        self.assertRegex(app["application_id"], r"^app-[a-f0-9]{64}$")
        prefs = self.runtime_root / "application_preferences.json"
        before = prefs.read_bytes()
        status, body, _ = self.request("POST", "/api/v2/tasks", {"goal": "索引到预演的隔离测试"},
            {**headers, "Idempotency-Key": "index-preflight-task"})
        self.assertEqual(200, status)
        task = body["data"]["task"]
        status, body, _ = self.request("POST", f"/api/v2/tasks/{task['task_id']}/orchestration",
            {"expected_version": task["version"], "template_id": "application.launch",
             "intent": {"application_id": app["application_id"], "arguments": []},
             "max_runtime_seconds": 600}, {**headers, "Idempotency-Key": "index-preflight-plan"})
        self.assertEqual(200, status, body)
        self.assertEqual("queued", body["data"]["phase"])
        self.assertIsNone(body["data"]["pending_approval"])
        self.assertEqual(before, prefs.read_bytes())
        # 清理测试状态而非删除证据，避免残留队列影响同套测试的 Worker。
        status, _, _ = self.request("POST", f"/api/v2/tasks/{task['task_id']}/cancel",
            {"expected_version": body["data"]["task_version"]},
            {**headers, "Idempotency-Key": "index-preflight-cancel"})
        self.assertEqual(200, status)

    def test_trusted_local_workflows_and_audit_redaction(self) -> None:
        status, _, _ = self.request("GET", "/api/v2/auth/bootstrap")
        self.assertEqual(403, status)

        status, body, _ = self.request(
            "POST",
            "/api/v2/chat/completions",
            {"messages": [{"role": "user", "content": "not authorized"}]},
        )
        self.assertEqual(401, status)
        self.assertEqual(401, body["code"])

        # 新候选接口与执行接口共享会话鉴权，无凭据不能调用本机模型。
        status, _, _ = self.request("POST", "/api/v2/tasks/unknown/plan-candidate",
                                    {"expected_version": 1})
        self.assertEqual(401, status)

        status, body, response_headers = self.request(
            "GET",
            "/api/v2/auth/bootstrap",
            headers={"Origin": "http://127.0.0.1:3000"},
        )
        self.assertEqual(200, status)
        self.assertEqual("no-store", response_headers["cache-control"])
        control = body["data"]
        auth_headers = {
            "X-Local-Control-Token": control["token"],
            "X-Local-Control-Session": control["session_id"],
        }
        worker_id = "worker:smoke"
        worker_profile = "process"
        worker_identity = f"v1\n{worker_id}\n{worker_profile}".encode("utf-8")
        worker_token = hmac.new(
            self.worker_root_secret.encode("utf-8"), worker_identity, hashlib.sha256
        ).hexdigest()
        worker_headers = {
            "X-Worker-ID": worker_id,
            "X-Worker-Profile": worker_profile,
            "X-Worker-Token": worker_token,
        }

        # V2 任务读取也属于敏感本地数据，缺少控制会话时必须拒绝。
        status, _, _ = self.request("GET", "/api/v2/tasks/not-found")
        self.assertEqual(401, status)

        task_goal = "runtime-smoke-private-task-goal-82d1"
        create_headers = {**auth_headers, "Idempotency-Key": "runtime-create-task-001"}
        status, body, _ = self.request(
            "POST",
            "/api/v2/tasks",
            {"goal": task_goal},
            create_headers,
        )
        self.assertEqual(200, status)
        self.assertFalse(body["data"]["replayed"])
        trusted_task = body["data"]["task"]
        trusted_task_id = trusted_task["task_id"]
        self.assertEqual("created", trusted_task["status"])
        self.assertEqual(1, trusted_task["version"])
        self.assertNotIn("goal", trusted_task)
        # 审计 actor 只能保存会话摘要，不能泄露本地控制会话原文。
        self.assertNotIn(control["session_id"], body["data"]["event"]["actor_id"])

        status, replay_body, _ = self.request(
            "POST",
            "/api/v2/tasks",
            {"goal": task_goal},
            create_headers,
        )
        self.assertEqual(200, status)
        self.assertTrue(replay_body["data"]["replayed"])
        self.assertEqual(trusted_task_id, replay_body["data"]["task"]["task_id"])

        status, _, _ = self.request(
            "POST",
            "/api/v2/tasks",
            {"goal": "changed goal"},
            create_headers,
        )
        self.assertEqual(409, status)

        status, task_body, _ = self.request(
            "GET", f"/api/v2/tasks/{trusted_task_id}", headers=auth_headers
        )
        self.assertEqual(200, status)
        self.assertEqual(1, task_body["data"]["version"])

        status, events_body, _ = self.request(
            "GET", f"/api/v2/tasks/{trusted_task_id}/events", headers=auth_headers
        )
        self.assertEqual(200, status)
        self.assertEqual([1], [item["sequence"] for item in events_body["data"]["events"]])

        plan_headers = {**auth_headers, "Idempotency-Key": "runtime-plan-task-001"}
        plan_request = {
            "expected_version": 1,
            "steps": [
                {
                    "kind": "application.launch",
                    "acceptance_criteria": ["目标应用进程已出现"],
                    "timeout_seconds": 30,
                },
                {
                    "kind": "file.organize",
                    "acceptance_criteria": ["所有目标文件已验证"],
                    "dependency_ordinals": [0],
                    "max_attempts": 2,
                    "timeout_seconds": 120,
                },
            ],
        }
        status, plan_body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{trusted_task_id}/plan",
            plan_request,
            plan_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual("planning", plan_body["data"]["task"]["status"])
        self.assertEqual(2, plan_body["data"]["task"]["version"])
        planned_steps = plan_body["data"]["steps"]
        self.assertEqual(2, len(planned_steps))
        self.assertEqual([planned_steps[0]["step_id"]], planned_steps[1]["dependency_ids"])

        status, plan_replay, _ = self.request(
            "POST",
            f"/api/v2/tasks/{trusted_task_id}/plan",
            plan_request,
            plan_headers,
        )
        self.assertEqual(200, status)
        self.assertTrue(plan_replay["data"]["replayed"])
        self.assertEqual(planned_steps, plan_replay["data"]["steps"])

        status, steps_body, _ = self.request(
            "GET", f"/api/v2/tasks/{trusted_task_id}/steps", headers=auth_headers
        )
        self.assertEqual(200, status)
        self.assertEqual(planned_steps, steps_body["data"]["steps"])

        ready_headers = {**auth_headers, "Idempotency-Key": "runtime-step-ready-001"}
        status, ready_body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{trusted_task_id}/steps/{planned_steps[0]['step_id']}/ready",
            {"expected_task_version": 2, "expected_step_version": 1},
            ready_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual("ready", ready_body["data"]["step"]["status"])

        # 高风险 ToolCall 只进入可信控制面：提议、批准、单次消费，不执行真实工具。
        tool_headers = {**auth_headers, "Idempotency-Key": "runtime-tool-propose-001"}
        tool_request = {
            "expected_task_version": 2,
            "expected_step_version": 2,
            "step_id": planned_steps[0]["step_id"],
            "tool_id": "application.launch",
            "tool_version": "1",
            "input_schema_version": 1,
            "input_payload": {"application_id": "test.python"},
            "resource_scope": ["application:test.python"],
            "risk_level": "high",
            "dry_run": True,
            "timeout_seconds": 60,
            "worker_profile": "process",
        }
        status, tool_body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{trusted_task_id}/tool-calls",
            tool_request,
            tool_headers,
        )
        self.assertEqual(200, status)
        tool_call = tool_body["data"]["tool_call"]
        approval = tool_body["data"]["approval"]
        self.assertEqual("awaiting_approval", tool_call["status"])
        self.assertEqual("pending", approval["decision"])
        self.assertNotIn("input_payload", tool_call)
        self.assertNotIn("nonce", approval)

        status, tool_replay, _ = self.request(
            "POST",
            f"/api/v2/tasks/{trusted_task_id}/tool-calls",
            tool_request,
            tool_headers,
        )
        self.assertEqual(200, status)
        self.assertTrue(tool_replay["data"]["replayed"])
        self.assertEqual(tool_call["tool_call_id"], tool_replay["data"]["tool_call"]["tool_call_id"])

        approval_headers = {**auth_headers, "Idempotency-Key": "runtime-approval-001"}
        status, approval_body, _ = self.request(
            "POST",
            f"/api/v2/approvals/{approval['approval_id']}/approve",
            {
                "expected_approval_version": 1,
                "expected_tool_call_version": 1,
                "expected_step_version": 3,
                "reason": "仅允许 dry-run 范围",
            },
            approval_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual("approved_once", approval_body["data"]["approval"]["decision"])
        self.assertEqual("awaiting_approval", approval_body["data"]["tool_call"]["status"])
        authorization_nonce = approval_body["data"]["authorization_nonce"]
        self.assertGreaterEqual(len(authorization_nonce), 32)

        authorize_headers = {**auth_headers, "Idempotency-Key": "runtime-authorize-001"}
        status, authorize_body, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{tool_call['tool_call_id']}/authorize",
            {
                "expected_tool_call_version": 1,
                "expected_approval_version": 2,
                "expected_step_version": 3,
                "approval_nonce": authorization_nonce,
            },
            authorize_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual("consumed", authorize_body["data"]["approval"]["decision"])
        self.assertEqual("authorized", authorize_body["data"]["tool_call"]["status"])

        status, calls_body, _ = self.request(
            "GET", f"/api/v2/tasks/{trusted_task_id}/tool-calls", headers=auth_headers
        )
        self.assertEqual(200, status)
        self.assertEqual(1, len(calls_body["data"]["tool_calls"]))

        enqueue_headers = {**auth_headers, "Idempotency-Key": "runtime-enqueue-001"}
        status, enqueue_body, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{tool_call['tool_call_id']}/enqueue",
            {
                "expected_task_version": 2,
                "expected_step_version": 4,
                "expected_tool_call_version": 2,
            },
            enqueue_headers,
        )
        self.assertEqual(200, status)
        execution_job = enqueue_body["data"]["job"]
        self.assertEqual("queued", execution_job["status"])

        # UI 控制令牌不能冒充独立 Worker 身份领取执行任务。
        status, _, _ = self.request(
            "POST",
            "/api/v2/execution-jobs/lease",
            {"worker_profile": "process", "lease_seconds": 30},
            auth_headers,
        )
        self.assertEqual(401, status)

        status, lease_body, _ = self.request(
            "POST",
            "/api/v2/execution-jobs/lease",
            {"worker_profile": "process", "lease_seconds": 30},
            worker_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual("leased", lease_body["data"]["job"]["status"])
        lease_token = lease_body["data"]["lease_token"]
        self.assertNotIn("lease_token_hash", lease_body["data"]["job"])

        status, heartbeat_body, _ = self.request(
            "POST",
            f"/api/v2/execution-jobs/{execution_job['job_id']}/heartbeat",
            {"lease_token": lease_token, "extend_seconds": 30},
            worker_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual("leased", heartbeat_body["data"]["status"])

        status, complete_body, _ = self.request(
            "POST",
            f"/api/v2/execution-jobs/{execution_job['job_id']}/complete",
            {
                "lease_token": lease_token,
                "output_payload": {"dry_run": True, "executed": False},
            },
            worker_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual("completed", complete_body["data"]["status"])

        status, verifying_task, _ = self.request(
            "GET", f"/api/v2/tasks/{trusted_task_id}", headers=auth_headers
        )
        self.assertEqual(200, status)
        self.assertEqual("verifying", verifying_task["data"]["status"])
        self.assertEqual(4, verifying_task["data"]["version"])

        pause_headers = {**auth_headers, "Idempotency-Key": "runtime-pause-task-001"}
        status, pause_body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{trusted_task_id}/pause",
            {"expected_version": 4},
            pause_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual("paused", pause_body["data"]["task"]["status"])

        resume_headers = {**auth_headers, "Idempotency-Key": "runtime-resume-task-001"}
        status, resume_body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{trusted_task_id}/resume",
            {"expected_version": 5},
            resume_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual("running", resume_body["data"]["task"]["status"])

        cancel_headers = {**auth_headers, "Idempotency-Key": "runtime-cancel-task-001"}
        status, cancel_body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{trusted_task_id}/cancel",
            {"expected_version": 6},
            cancel_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual("cancelled", cancel_body["data"]["task"]["status"])
        self.assertEqual(7, cancel_body["data"]["task"]["version"])

        status, cancel_replay, _ = self.request(
            "POST",
            f"/api/v2/tasks/{trusted_task_id}/cancel",
            {"expected_version": 6},
            cancel_headers,
        )
        self.assertEqual(200, status)
        self.assertTrue(cancel_replay["data"]["replayed"])

        stale_headers = {**auth_headers, "Idempotency-Key": "runtime-stale-task-001"}
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tasks/{trusted_task_id}/pause",
            {"expected_version": 1},
            stale_headers,
        )
        self.assertEqual(409, status)

        status, _, _ = self.request(
            "POST",
            "/api/v2/applications/launch",
            {"app_path": "definitely-not-authorized.exe", "arguments": []},
            auth_headers,
        )
        self.assertEqual(403, status)

        status, _, _ = self.request(
            "POST",
            "/api/v2/chat/completions",
            {"messages": []},
            auth_headers,
        )
        self.assertEqual(400, status)

        secret_phrase = "runtime-smoke-user-content-47b9"
        status, body, _ = self.request(
            "POST",
            "/api/v2/chat/completions",
            {
                "session_id": control["session_id"],
                "conversation_id": "chat-runtime-smoke-001",
                "messages": [{"role": "user", "content": secret_phrase}],
            },
            auth_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual("chat.completion", body["data"]["object"])

        status, body, _ = self.request(
            "POST",
            "/api/v2/permissions/file_operations/grant",
            {"session_id": control["session_id"], "root_path": str(self.authorized_root)},
            auth_headers,
        )
        self.assertEqual(200, status)

        status, body, _ = self.request(
            "POST",
            "/api/v2/file_operations/create_directory",
            {"session_id": control["session_id"], "name": "created-by-smoke", "parent_path": ""},
            auth_headers,
        )
        # S0.5 目录授权只保留旧文件浏览，不再批准旧后台写入。
        self.assertEqual(403, status)
        self.assertEqual('POLICY_DENIED', body['error_code'])
        self.assertFalse((self.authorized_root / 'created-by-smoke').exists())

        query = urllib.parse.urlencode({"session_id": control["session_id"], "path": ""})
        status, body, _ = self.request("GET", f"/api/v2/file_operations/list?{query}", headers=auth_headers)
        self.assertEqual(200, status)
        self.assertNotIn("created-by-smoke", {entry["name"] for entry in body["data"]["entries"]})

        traversal_query = urllib.parse.urlencode({"session_id": control["session_id"], "path": ".."})
        status, _, _ = self.request("GET", f"/api/v2/file_operations/list?{traversal_query}", headers=auth_headers)
        self.assertEqual(400, status)

        with closing(sqlite3.connect(self.database_path)) as database:
            rows = database.execute("SELECT action, details FROM audit_logs ORDER BY id").fetchall()
            interactions = database.execute(
                "SELECT user_input FROM interactions WHERE session_id = ?",
                ("chat-runtime-smoke-001",),
            ).fetchall()
        self.assertGreaterEqual(len(rows), 5)
        audit_text = "\n".join(f"{action}\n{details}" for action, details in rows)
        self.assertNotIn(secret_phrase, audit_text)
        self.assertNotIn(task_goal, audit_text)
        self.assertEqual([(secret_phrase,)], interactions)

    def test_independent_worker_process_executes_application_dry_run(self) -> None:
        """真实子进程使用派生 Worker 令牌完成 dry-run，不能获得 UI 根凭据。"""

        status, body, _ = self.request(
            "GET", "/api/v2/auth/bootstrap", headers={"Origin": "http://127.0.0.1:3000"}
        )
        self.assertEqual(200, status)
        control = body["data"]
        auth_headers = {
            "X-Local-Control-Token": control["token"],
            "X-Local-Control-Session": control["session_id"],
        }
        status, body, _ = self.request(
            "POST",
            "/api/v2/tasks",
            {"goal": "独立 Worker dry-run"},
            {**auth_headers, "Idempotency-Key": "worker-process-create-001"},
        )
        self.assertEqual(200, status)
        task = body["data"]["task"]
        status, body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{task['task_id']}/plan",
            {
                "expected_version": 1,
                "steps": [
                    {
                        "kind": "application.launch",
                        "acceptance_criteria": ["dry-run 输出等待独立验证"],
                    }
                ],
            },
            {**auth_headers, "Idempotency-Key": "worker-process-plan-001"},
        )
        self.assertEqual(200, status)
        step = body["data"]["steps"][0]
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tasks/{task['task_id']}/steps/{step['step_id']}/ready",
            {"expected_task_version": 2, "expected_step_version": 1},
            {**auth_headers, "Idempotency-Key": "worker-process-ready-001"},
        )
        self.assertEqual(200, status)
        status, body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{task['task_id']}/tool-calls",
            {
                "expected_task_version": 2,
                "expected_step_version": 2,
                "step_id": step["step_id"],
                "tool_id": "application.launch",
                "tool_version": "1",
                "input_schema_version": 1,
                "input_payload": {"application_id": "test.python", "arguments": ["--safe"]},
                "resource_scope": ["application:test.python"],
                "risk_level": "low",
                "dry_run": True,
                "timeout_seconds": 30,
                "worker_profile": "process",
            },
            {**auth_headers, "Idempotency-Key": "worker-process-propose-001"},
        )
        self.assertEqual(200, status)
        tool = body["data"]["tool_call"]
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{tool['tool_call_id']}/enqueue",
            {
                "expected_task_version": 2,
                "expected_step_version": 2,
                "expected_tool_call_version": 1,
            },
            {**auth_headers, "Idempotency-Key": "worker-process-enqueue-001"},
        )
        self.assertEqual(200, status)

        worker_id = "worker:subprocess"
        worker_profile = "process"
        identity = f"v1\n{worker_id}\n{worker_profile}".encode("utf-8")
        token = hmac.new(
            self.worker_root_secret.encode("utf-8"), identity, hashlib.sha256
        ).hexdigest()
        environment = os.environ.copy()
        environment.update(
            {
                "ASTRACORE_WORKER_API_URL": f"http://127.0.0.1:{self.port}",
                "ASTRACORE_WORKER_ID": worker_id,
                "ASTRACORE_WORKER_PROFILE": worker_profile,
                "ASTRACORE_WORKER_TOKEN": token,
            }
        )
        completed = subprocess.run(
            [sys.executable, "-m", "runtime.worker_process", "--once"],
            cwd=BACKEND_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        status, body, _ = self.request(
            "GET", f"/api/v2/tasks/{task['task_id']}", headers=auth_headers
        )
        self.assertEqual(200, status)
        self.assertEqual("verifying", body["data"]["status"])

        # 客户端只能触发确定性验证，不能提交或伪造 verdict/Evidence。
        status, verification_body, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{tool['tool_call_id']}/verify",
            None,
            auth_headers,
        )
        self.assertEqual(200, status)
        verification = verification_body["data"]["verification"]
        self.assertEqual("passed", verification["verdict"])
        self.assertEqual("succeeded", verification_body["data"]["step_status"])
        self.assertEqual("succeeded", verification_body["data"]["task_status"])
        self.assertEqual(1, len(verification["evidence_refs"]))

        status, replay_body, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{tool['tool_call_id']}/verify",
            None,
            auth_headers,
        )
        self.assertEqual(200, status)
        self.assertTrue(replay_body["data"]["replayed"])
        self.assertEqual(
            verification["verification_id"],
            replay_body["data"]["verification"]["verification_id"],
        )

        status, stored_body, _ = self.request(
            "GET",
            f"/api/v2/tool-calls/{tool['tool_call_id']}/verification",
            headers=auth_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual(verification["payload_hash"], stored_body["data"]["payload_hash"])

    def test_task_anchor_api_preserves_versions_and_rejects_stale_edits(self) -> None:
        """真实 HTTP 验证任务选择、锚点修订、幂等回放和版本历史。"""

        status, bootstrap, _ = self.request(
            "GET", "/api/v2/auth/bootstrap", headers={"Origin": "http://127.0.0.1:3000"}
        )
        self.assertEqual(200, status)
        control = bootstrap["data"]
        auth = {
            "X-Local-Control-Token": control["token"],
            "X-Local-Control-Session": control["session_id"],
        }
        status, body, _ = self.request(
            "POST",
            "/api/v2/tasks",
            {"goal": "通过任务锚点保持用户理解"},
            {**auth, "Idempotency-Key": "anchor-api-task-001"},
        )
        self.assertEqual(200, status)
        task_id = body["data"]["task"]["task_id"]
        status, body, _ = self.request("GET", "/api/v2/tasks?limit=10", headers=auth)
        self.assertEqual(200, status)
        self.assertIn(task_id, [item["task_id"] for item in body["data"]["tasks"]])
        status, body, _ = self.request(
            "GET", f"/api/v2/tasks/{task_id}/anchor", headers=auth
        )
        self.assertEqual(200, status)
        self.assertIsNone(body["data"]["anchor"])

        revision = {
            "expected_anchor_version": 0,
            "frame": {
                "current_understanding": "整理正式报告，禁止删除原文件",
                "entities": [
                    {
                        "entity_id": "folder:reports",
                        "label": "报告目录",
                        "entity_type": "directory",
                        "value": "D:/Reports",
                        "source": "user",
                        "confidence": 1,
                    }
                ],
                "confirmed_decisions": ["按年份整理"],
                "hard_constraints": ["保持文件内容不变"],
                "soft_preferences": ["目录名使用中文"],
                "prohibitions": ["禁止删除"],
                "open_questions": ["草稿是否处理"],
                "source_refs": ["user:runtime-smoke"],
            },
            "contract": {
                "acceptance_conditions": ["文件数量与预演一致"],
                "expected_outputs": ["整理结果和 Evidence"],
                "completion_definition": "Verifier 逐项确认后完成",
            },
        }
        headers = {**auth, "Idempotency-Key": "anchor-api-revision-001"}
        status, body, _ = self.request(
            "POST", f"/api/v2/tasks/{task_id}/anchor", revision, headers
        )
        self.assertEqual(200, status)
        self.assertEqual(1, body["data"]["anchor"]["version"])
        self.assertEqual("禁止删除", body["data"]["anchor"]["frame"]["prohibitions"][0])
        status, replay, _ = self.request(
            "POST", f"/api/v2/tasks/{task_id}/anchor", revision, headers
        )
        self.assertEqual(200, status)
        self.assertTrue(replay["data"]["anchor"]["replayed"])

        stale = {
            **revision,
            "frame": {**revision["frame"], "current_understanding": "陈旧页面覆盖"},
        }
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tasks/{task_id}/anchor",
            stale,
            {**auth, "Idempotency-Key": "anchor-api-stale-001"},
        )
        self.assertEqual(409, status)
        second = {
            **revision,
            "expected_anchor_version": 1,
            "frame": {**revision["frame"], "current_understanding": "正式报告归档，草稿保持原位"},
        }
        status, body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{task_id}/anchor",
            second,
            {**auth, "Idempotency-Key": "anchor-api-revision-002"},
        )
        self.assertEqual(200, status)
        self.assertEqual(2, body["data"]["anchor"]["version"])
        status, body, _ = self.request(
            "GET", f"/api/v2/tasks/{task_id}/anchor/history", headers=auth
        )
        self.assertEqual(200, status)
        self.assertEqual([2, 1], [item["version"] for item in body["data"]["anchors"]])

    def test_memory_context_api_tracks_use_and_supports_privacy_delete(self) -> None:
        """真实 HTTP 验证显式记忆、确定性编译、使用记录和删除墓碑。"""

        status, bootstrap, _ = self.request(
            "GET", "/api/v2/auth/bootstrap", headers={"Origin": "http://127.0.0.1:3000"}
        )
        self.assertEqual(200, status)
        control = bootstrap["data"]
        auth = {
            "X-Local-Control-Token": control["token"],
            "X-Local-Control-Session": control["session_id"],
        }
        status, body, _ = self.request(
            "POST", "/api/v2/tasks", {"goal": "验证最小记忆账本"},
            {**auth, "Idempotency-Key": "memory-api-task-001"},
        )
        self.assertEqual(200, status)
        task_id = body["data"]["task"]["task_id"]
        memory_request = {
            "content": "所有输出目录使用中文名称",
            "kind": "preference",
            "source_type": "user",
            "source_ref": "user:runtime-smoke",
            "confidence": 0.95,
            "sensitivity": "private",
        }
        status, body, _ = self.request(
            "POST", f"/api/v2/tasks/{task_id}/memories", memory_request,
            {**auth, "Idempotency-Key": "memory-api-record-001"},
        )
        self.assertEqual(200, status)
        memory = body["data"]["memory"]
        self.assertEqual("available", memory["status"])

        status, body, _ = self.request(
            "POST", f"/api/v2/tasks/{task_id}/context/compile",
            {"purpose": "model_input", "max_chars": 4096},
            {**auth, "Idempotency-Key": "memory-api-compile-001"},
        )
        self.assertEqual(200, status)
        context = body["data"]["context"]
        self.assertIn("不构成工具调用、权限授予或安全审批", context["content"])
        self.assertIn(memory["memory_id"], context["memory_ids"])
        self.assertEqual("task_projection", context["source_manifest"][0]["source_type"])

        # 选择任务的普通聊天必须返回 context_id；该上下文只供模型读取，
        # 不改变任何 Approval 或 ToolCall 状态。
        status, body, _ = self.request(
            "POST", "/api/v2/chat/completions",
            {
                "session_id": control["session_id"],
                "conversation_id": "chat-memory-context-denied-001",
                "messages": [{"role": "user", "content": "请概括这一任务的背景"}],
                "task_id": task_id,
                "use_task_memory": True,
                "context_request_id": "chat-memory-context-denied-001",
            },
            auth,
        )
        self.assertEqual(400, status)
        self.assertIn("显式允许", body["detail"])
        status, body, _ = self.request(
            "POST", "/api/v2/chat/completions",
            {
                "session_id": control["session_id"],
                "conversation_id": "chat-memory-context-001",
                "messages": [{"role": "user", "content": "请概括这一任务的背景"}],
                "task_id": task_id,
                "use_task_memory": True,
                "allow_cloud_task_context": True,
                "context_retention_hours": 2,
                "context_request_id": "chat-memory-context-request-001",
            },
            auth,
        )
        self.assertEqual(200, status)
        chat_context = body["data"]["context"]
        self.assertEqual(task_id, chat_context["task_id"])
        self.assertIn(memory["memory_id"], chat_context["memory_ids"])

        status, body, _ = self.request(
            "GET", f"/api/v2/tasks/{task_id}/contexts?include_inactive=true", headers=auth
        )
        self.assertEqual(200, status)
        self.assertGreaterEqual(len(body["data"]["contexts"]), 2)
        status, body, _ = self.request(
            "DELETE", f"/api/v2/tasks/{task_id}/contexts/{chat_context['context_id']}",
            None, {**auth, "Idempotency-Key": "memory-api-context-delete-001"},
        )
        self.assertEqual(200, status)
        self.assertEqual("deleted", body["data"]["context"]["status"])

        status, body, _ = self.request(
            "GET", f"/api/v2/tasks/{task_id}/memories", headers=auth
        )
        self.assertEqual(200, status)
        self.assertEqual(2, body["data"]["memories"][0]["usage_count"])
        status, body, _ = self.request(
            "DELETE", f"/api/v2/tasks/{task_id}/memories/{memory['memory_id']}",
            {"expected_version": 1},
            {**auth, "Idempotency-Key": "memory-api-delete-001"},
        )
        self.assertEqual(200, status)
        self.assertEqual("deleted", body["data"]["memory"]["status"])
        self.assertIsNone(body["data"]["memory"]["content"])
        status, body, _ = self.request(
            "GET", f"/api/v2/tasks/{task_id}/memories?include_inactive=true", headers=auth
        )
        self.assertEqual(200, status)
        self.assertFalse(body["data"]["memories"][0]["available"])

    def test_memory_candidate_http_flow_requires_explicit_review(self) -> None:
        """真实 HTTP 证明模型建议先隔离，接受后才进入正式记忆账本。"""

        status, bootstrap, _ = self.request(
            "GET", "/api/v2/auth/bootstrap", headers={"Origin": "http://127.0.0.1:3000"}
        )
        self.assertEqual(200, status)
        control = bootstrap["data"]
        auth = {"X-Local-Control-Token": control["token"], "X-Local-Control-Session": control["session_id"]}
        status, body, _ = self.request(
            "POST", "/api/v2/tasks", {"goal": "验证记忆候选人工审查"},
            {**auth, "Idempotency-Key": "candidate-api-task-001"},
        )
        self.assertEqual(200, status)
        task_id = body["data"]["task"]["task_id"]
        status, body, _ = self.request(
            "POST", f"/api/v2/tasks/{task_id}/memory-candidates",
            {"content": "回答摘要候选", "subject_key": "chat.summary", "kind": "summary",
             "source_type": "model_suggestion", "source_ref": "chat:runtime", "confidence": 0.6,
             "sensitivity": "private", "retention_hours": 72},
            {**auth, "Idempotency-Key": "candidate-api-propose-001"},
        )
        self.assertEqual(200, status)
        candidate = body["data"]["candidate"]
        self.assertTrue(candidate["pending"])
        status, body, _ = self.request("GET", f"/api/v2/tasks/{task_id}/memories", headers=auth)
        self.assertEqual([], body["data"]["memories"])
        status, body, _ = self.request(
            "POST", f"/api/v2/tasks/{task_id}/memory-candidates/{candidate['candidate_id']}/review",
            {"expected_version": 1, "decision": "accept_new", "reason": "用户明确接受"},
            {**auth, "Idempotency-Key": "candidate-api-review-001"},
        )
        self.assertEqual(200, status)
        self.assertEqual("accepted", body["data"]["candidate"]["status"])
        self.assertIsNone(body["data"]["candidate"]["content"])
        status, body, _ = self.request("GET", f"/api/v2/tasks/{task_id}/memories", headers=auth)
        self.assertEqual("回答摘要候选", body["data"]["memories"][0]["content"])
        self.assertEqual("chat.summary", body["data"]["memories"][0]["subject_key"])

    def test_file_organize_dry_run_reaches_verified_success_without_moving_files(self) -> None:
        """真实 filesystem Worker 与独立 Verifier 跑通文件整理预演闭环。"""

        source = self.authorized_root / "worker-file-source.txt"
        destination = self.authorized_root / "organized" / "worker-file-source.txt"
        source.write_text("trusted dry-run", encoding="utf-8")
        status, body, _ = self.request(
            "GET", "/api/v2/auth/bootstrap", headers={"Origin": "http://127.0.0.1:3000"}
        )
        self.assertEqual(200, status)
        control = body["data"]
        auth_headers = {
            "X-Local-Control-Token": control["token"],
            "X-Local-Control-Session": control["session_id"],
        }
        status, body, _ = self.request(
            "POST",
            "/api/v2/tasks",
            {"goal": "文件整理可信预演"},
            {**auth_headers, "Idempotency-Key": "file-worker-create-001"},
        )
        self.assertEqual(200, status)
        task = body["data"]["task"]
        status, body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{task['task_id']}/plan",
            {
                "expected_version": 1,
                "steps": [
                    {
                        "kind": "file.organize",
                        "acceptance_criteria": ["预演计划无冲突且源文件保持不变"],
                    }
                ],
            },
            {**auth_headers, "Idempotency-Key": "file-worker-plan-001"},
        )
        self.assertEqual(200, status)
        step = body["data"]["steps"][0]
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tasks/{task['task_id']}/steps/{step['step_id']}/ready",
            {"expected_task_version": 2, "expected_step_version": 1},
            {**auth_headers, "Idempotency-Key": "file-worker-ready-001"},
        )
        self.assertEqual(200, status)
        root = self.authorized_root.resolve()
        status, body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{task['task_id']}/tool-calls",
            {
                "expected_task_version": 2,
                "expected_step_version": 2,
                "step_id": step["step_id"],
                "tool_id": "file.organize",
                "tool_version": "1",
                "input_schema_version": 1,
                "input_payload": {
                    "root_path": str(root),
                    "moves": [
                        {
                            "source": "worker-file-source.txt",
                            "destination": "organized/worker-file-source.txt",
                        }
                    ],
                },
                "resource_scope": [f"directory:{root}"],
                "risk_level": "low",
                "dry_run": True,
                "timeout_seconds": 30,
                "worker_profile": "filesystem",
            },
            {**auth_headers, "Idempotency-Key": "file-worker-propose-001"},
        )
        self.assertEqual(200, status)
        tool = body["data"]["tool_call"]
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{tool['tool_call_id']}/enqueue",
            {
                "expected_task_version": 2,
                "expected_step_version": 2,
                "expected_tool_call_version": 1,
            },
            {**auth_headers, "Idempotency-Key": "file-worker-enqueue-001"},
        )
        self.assertEqual(200, status)

        worker_id = "worker:filesystem-subprocess"
        worker_profile = "filesystem"
        identity = f"v1\n{worker_id}\n{worker_profile}".encode("utf-8")
        token = hmac.new(
            self.worker_root_secret.encode("utf-8"), identity, hashlib.sha256
        ).hexdigest()
        environment = os.environ.copy()
        environment.update(
            {
                "ASTRACORE_WORKER_API_URL": f"http://127.0.0.1:{self.port}",
                "ASTRACORE_WORKER_ID": worker_id,
                "ASTRACORE_WORKER_PROFILE": worker_profile,
                "ASTRACORE_WORKER_TOKEN": token,
            }
        )
        completed = subprocess.run(
            [sys.executable, "-m", "runtime.worker_process", "--once"],
            cwd=BACKEND_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertTrue(source.exists())
        self.assertFalse(destination.exists())

        status, body, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{tool['tool_call_id']}/verify",
            None,
            auth_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual("passed", body["data"]["verification"]["verdict"])
        self.assertEqual("succeeded", body["data"]["task_status"])
        self._complete_file_real_flow(
            source, destination, auth_headers, tool, root, body, environment
        )

    def test_interpreter_stays_denied_after_preflight_and_exact_approval(self) -> None:
        """保留预演和精确审批断言，同时证明应用授权不能解锁解释器执行。"""

        import psutil

        status, bootstrap, _ = self.request(
            "GET", "/api/v2/auth/bootstrap", headers={"Origin": "http://127.0.0.1:3000"}
        )
        self.assertEqual(200, status)
        control = bootstrap["data"]
        auth = {
            "X-Local-Control-Token": control["token"],
            "X-Local-Control-Session": control["session_id"],
        }
        arguments = ["-c", "import time; time.sleep(15)"]

        def create_ready_task(prefix: str):
            status, body, _ = self.request(
                "POST",
                "/api/v2/tasks",
                {"goal": f"{prefix} 受控应用启动"},
                {**auth, "Idempotency-Key": f"{prefix}-create-001"},
            )
            self.assertEqual(200, status)
            task = body["data"]["task"]
            status, body, _ = self.request(
                "POST",
                f"/api/v2/tasks/{task['task_id']}/plan",
                {
                    "expected_version": 1,
                    "steps": [
                        {
                            "kind": "application.launch",
                            "acceptance_criteria": ["PID、可执行路径和文件指纹通过独立验证"],
                            "timeout_seconds": 30,
                        }
                    ],
                },
                {**auth, "Idempotency-Key": f"{prefix}-plan-001"},
            )
            self.assertEqual(200, status)
            step = body["data"]["steps"][0]
            status, _, _ = self.request(
                "POST",
                f"/api/v2/tasks/{task['task_id']}/steps/{step['step_id']}/ready",
                {"expected_task_version": 2, "expected_step_version": 1},
                {**auth, "Idempotency-Key": f"{prefix}-ready-001"},
            )
            self.assertEqual(200, status)
            return task, step

        worker_id = "worker:application-e2e"
        worker_profile = "process"
        token = hmac.new(
            self.worker_root_secret.encode("utf-8"),
            f"v1\n{worker_id}\n{worker_profile}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        worker_environment = os.environ.copy()
        worker_environment.update(
            {
                "ASTRACORE_WORKER_API_URL": f"http://127.0.0.1:{self.port}",
                "ASTRACORE_WORKER_ID": worker_id,
                "ASTRACORE_WORKER_PROFILE": worker_profile,
                "ASTRACORE_WORKER_TOKEN": token,
            }
        )

        preflight_task, preflight_step = create_ready_task("app-preflight")
        status, body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{preflight_task['task_id']}/tool-calls",
            {
                "expected_task_version": 2,
                "expected_step_version": 2,
                "step_id": preflight_step["step_id"],
                "tool_id": "application.launch",
                "tool_version": "1",
                "input_schema_version": 1,
                "input_payload": {"application_id": "test.python", "arguments": arguments},
                "resource_scope": ["application:test.python"],
                "risk_level": "low",
                "dry_run": True,
                "timeout_seconds": 30,
                "worker_profile": "process",
            },
            {**auth, "Idempotency-Key": "app-preflight-propose-001"},
        )
        self.assertEqual(200, status)
        preflight_tool = body["data"]["tool_call"]
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{preflight_tool['tool_call_id']}/enqueue",
            {
                "expected_task_version": 2,
                "expected_step_version": 2,
                "expected_tool_call_version": 1,
            },
            {**auth, "Idempotency-Key": "app-preflight-enqueue-001"},
        )
        self.assertEqual(200, status)
        completed = subprocess.run(
            [sys.executable, "-m", "runtime.worker_process", "--once"],
            cwd=BACKEND_ROOT,
            env=worker_environment,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        status, body, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{preflight_tool['tool_call_id']}/verify",
            None,
            auth,
        )
        self.assertEqual(200, status)
        self.assertEqual("passed", body["data"]["verification"]["verdict"])
        manifest_hash = next(
            value.split(":", 1)[1]
            for value in body["data"]["verification"]["observations"]
            if value.startswith("launch_manifest_hash:")
        )

        real_task, real_step = create_ready_task("app-real")
        real_input = {
            "application_id": "test.python",
            "arguments": arguments,
            "preflight_tool_call_id": preflight_tool["tool_call_id"],
            "preflight_manifest_hash": manifest_hash,
        }
        proposal = {
            "expected_task_version": 2,
            "expected_step_version": 2,
            "step_id": real_step["step_id"],
            "tool_id": "application.launch",
            "tool_version": "1",
            "input_schema_version": 1,
            "input_payload": real_input,
            "resource_scope": ["application:test.python"],
            "risk_level": "high",
            "dry_run": False,
            "timeout_seconds": 5,
            "worker_profile": "process",
        }
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tasks/{real_task['task_id']}/tool-calls",
            {**proposal, "risk_level": "low"},
            {**auth, "Idempotency-Key": "app-real-low-risk-001"},
        )
        self.assertEqual(400, status)
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tasks/{real_task['task_id']}/tool-calls",
            {
                **proposal,
                "input_payload": {**real_input, "preflight_manifest_hash": "0" * 64},
            },
            {**auth, "Idempotency-Key": "app-real-forged-manifest-001"},
        )
        self.assertEqual(400, status)
        status, body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{real_task['task_id']}/tool-calls",
            proposal,
            {**auth, "Idempotency-Key": "app-real-propose-001"},
        )
        self.assertEqual(200, status)
        real_tool = body["data"]["tool_call"]
        approval = body["data"]["approval"]
        self.assertEqual("awaiting_approval", real_tool["status"])

        status, body, _ = self.request(
            "POST",
            f"/api/v2/approvals/{approval['approval_id']}/approve",
            {
                "expected_approval_version": 1,
                "expected_tool_call_version": 1,
                "expected_step_version": 3,
                "reason": "确认只启动已验证指纹的受控测试程序",
            },
            {**auth, "Idempotency-Key": "app-real-approve-001"},
        )
        self.assertEqual(200, status)
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{real_tool['tool_call_id']}/authorize",
            {
                "expected_tool_call_version": 1,
                "expected_approval_version": 2,
                "expected_step_version": 3,
                "approval_nonce": body["data"]["authorization_nonce"],
            },
            {**auth, "Idempotency-Key": "app-real-authorize-001"},
        )
        self.assertEqual(200, status)
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{real_tool['tool_call_id']}/enqueue",
            {
                "expected_task_version": 2,
                "expected_step_version": 4,
                "expected_tool_call_version": 2,
            },
            {**auth, "Idempotency-Key": "app-real-enqueue-001"},
        )
        self.assertEqual(200, status)

        # S0.5：即便精确审批已经消费，解释器仍不能借 application.launch 执行代码。
        # OS 进程启动/恢复的底层验证继续由 test_worker_boundary 和 test_verifier 覆盖。
        completed = subprocess.run(
            [sys.executable, "-m", "runtime.worker_process", "--once"],
            cwd=BACKEND_ROOT, env=worker_environment, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        status, body, _ = self.request(
            "GET", f"/api/v2/tool-calls/{real_tool['tool_call_id']}", headers=auth,
        )
        self.assertEqual(200, status)
        self.assertEqual("failed", body["data"]["status"])
        self.assertEqual("POLICY_DENIED", body["data"]["error_code"])
        # 第一次拒绝即终止，不重新排队；后续 Worker 轮询不能重放这个操作。
        status, body, _ = self.request("GET", f"/api/v2/tasks/{real_task['task_id']}", headers=auth)
        self.assertEqual(200, status)
        self.assertEqual("failed", body["data"]["status"])

    def _complete_file_real_flow(
        self, source, destination, auth_headers, tool, root, body, environment
    ) -> None:
        """继续文件预演之后的高风险审批、真实移动和独立验证。"""

        self.assertTrue(source.exists())
        self.assertFalse(destination.exists())

        manifest_observation = next(
            value
            for value in body["data"]["verification"]["observations"]
            if value.startswith("operation_manifest_hash:")
        )
        manifest_hash = manifest_observation.split(":", 1)[1]

        # 真实移动必须另建高风险 ToolCall，并绑定已验证预演及回滚要求。
        status, body, _ = self.request(
            "POST",
            "/api/v2/tasks",
            {"goal": "准备经过精确审批的文件移动"},
            {**auth_headers, "Idempotency-Key": "file-real-create-001"},
        )
        self.assertEqual(200, status)
        real_task = body["data"]["task"]
        status, body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{real_task['task_id']}/plan",
            {
                "expected_version": 1,
                "steps": [
                    {
                        "kind": "file.organize",
                        "acceptance_criteria": ["移动后逐文件验证并保留回滚能力"],
                    }
                ],
            },
            {**auth_headers, "Idempotency-Key": "file-real-plan-001"},
        )
        self.assertEqual(200, status)
        real_step = body["data"]["steps"][0]
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tasks/{real_task['task_id']}/steps/{real_step['step_id']}/ready",
            {"expected_task_version": 2, "expected_step_version": 1},
            {**auth_headers, "Idempotency-Key": "file-real-ready-001"},
        )
        self.assertEqual(200, status)
        real_input = {
            "root_path": str(root),
            "moves": [
                {
                    "source": "worker-file-source.txt",
                    "destination": "organized/worker-file-source.txt",
                }
            ],
            "preflight_tool_call_id": tool["tool_call_id"],
            "preflight_manifest_hash": manifest_hash,
            "rollback_required": True,
        }
        base_request = {
            "expected_task_version": 2,
            "expected_step_version": 2,
            "step_id": real_step["step_id"],
            "tool_id": "file.organize",
            "tool_version": "1",
            "input_schema_version": 1,
            "input_payload": real_input,
            "resource_scope": [f"directory:{root}"],
            "dry_run": False,
            "timeout_seconds": 30,
            "worker_profile": "filesystem",
        }
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tasks/{real_task['task_id']}/tool-calls",
            {**base_request, "risk_level": "low"},
            {**auth_headers, "Idempotency-Key": "file-real-low-risk-001"},
        )
        self.assertEqual(400, status)

        status, _, _ = self.request(
            "POST",
            f"/api/v2/tasks/{real_task['task_id']}/tool-calls",
            {
                **base_request,
                "risk_level": "high",
                "input_payload": {**real_input, "preflight_manifest_hash": "0" * 64},
            },
            {**auth_headers, "Idempotency-Key": "file-real-forged-manifest-001"},
        )
        self.assertEqual(400, status)

        status, body, _ = self.request(
            "POST",
            f"/api/v2/tasks/{real_task['task_id']}/tool-calls",
            {**base_request, "risk_level": "high"},
            {**auth_headers, "Idempotency-Key": "file-real-high-risk-001"},
        )
        self.assertEqual(200, status)
        self.assertEqual("awaiting_approval", body["data"]["tool_call"]["status"])
        self.assertEqual("pending", body["data"]["approval"]["decision"])
        real_tool = body["data"]["tool_call"]
        real_approval = body["data"]["approval"]
        self.assertTrue(source.exists())
        self.assertFalse(destination.exists())

        status, body, _ = self.request(
            "POST",
            f"/api/v2/approvals/{real_approval['approval_id']}/approve",
            {
                "expected_approval_version": 1,
                "expected_tool_call_version": 1,
                "expected_step_version": 3,
                "reason": "确认执行已验证清单并保留回滚能力",
            },
            {**auth_headers, "Idempotency-Key": "file-real-approve-001"},
        )
        self.assertEqual(200, status)
        nonce = body["data"]["authorization_nonce"]
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{real_tool['tool_call_id']}/authorize",
            {
                "expected_tool_call_version": 1,
                "expected_approval_version": 2,
                "expected_step_version": 3,
                "approval_nonce": nonce,
            },
            {**auth_headers, "Idempotency-Key": "file-real-authorize-001"},
        )
        self.assertEqual(200, status)
        status, _, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{real_tool['tool_call_id']}/enqueue",
            {
                "expected_task_version": 2,
                "expected_step_version": 4,
                "expected_tool_call_version": 2,
            },
            {**auth_headers, "Idempotency-Key": "file-real-enqueue-001"},
        )
        self.assertEqual(200, status)

        completed = subprocess.run(
            [sys.executable, "-m", "runtime.worker_process", "--once"],
            cwd=BACKEND_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertFalse(source.exists())
        self.assertTrue(destination.exists())
        self.assertEqual("trusted dry-run", destination.read_text(encoding="utf-8"))

        status, body, _ = self.request(
            "POST",
            f"/api/v2/tool-calls/{real_tool['tool_call_id']}/verify",
            None,
            auth_headers,
        )
        self.assertEqual(200, status)
        self.assertEqual("passed", body["data"]["verification"]["verdict"])
        self.assertEqual("succeeded", body["data"]["task_status"])


if __name__ == "__main__":
    unittest.main()
