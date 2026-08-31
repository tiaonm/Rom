"""Real-process API smoke tests for Milestone 1.

The suite is opt-in because it needs ``requirements-runtime.txt`` and starts a
Windows backend subprocess. Source-only tests remain dependency-free.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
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
        cls.port = _available_port()
        environment = os.environ.copy()
        environment["DATABASE__URL"] = f"sqlite:///{cls.database_path.as_posix()}"
        environment["PYTHONUNBUFFERED"] = "1"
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
            stdout=subprocess.PIPE,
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
        if process and process.poll() is None:
            process.terminate()
            try:
                cls.backend_output, _ = process.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                cls.backend_output, _ = process.communicate(timeout=3)
        elif process:
            cls.backend_output, _ = process.communicate(timeout=3)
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
        raise RuntimeError(f"{message}\n--- backend log ---\n{log[-8000:]}")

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

    def test_trusted_local_workflows_and_audit_redaction(self) -> None:
        status, _, _ = self.request("GET", "/api/v1/auth/bootstrap")
        self.assertEqual(403, status)

        status, body, _ = self.request(
            "POST",
            "/api/v1/chat/completions",
            {"messages": [{"role": "user", "content": "not authorized"}]},
        )
        self.assertEqual(401, status)
        self.assertEqual(401, body["code"])

        status, body, response_headers = self.request(
            "GET",
            "/api/v1/auth/bootstrap",
            headers={"Origin": "http://127.0.0.1:3000"},
        )
        self.assertEqual(200, status)
        self.assertEqual("no-store", response_headers["cache-control"])
        control = body["data"]
        auth_headers = {
            "X-Local-Control-Token": control["token"],
            "X-Local-Control-Session": control["session_id"],
        }

        status, _, _ = self.request(
            "POST",
            "/api/v1/applications/launch",
            {"app_path": "definitely-not-authorized.exe", "arguments": []},
            auth_headers,
        )
        self.assertEqual(403, status)

        status, _, _ = self.request(
            "POST",
            "/api/v1/chat/completions",
            {"messages": []},
            auth_headers,
        )
        self.assertEqual(400, status)

        secret_phrase = "runtime-smoke-user-content-47b9"
        status, body, _ = self.request(
            "POST",
            "/api/v1/chat/completions",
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
            "/api/v1/permissions/file_operations/grant",
            {"session_id": control["session_id"], "root_path": str(self.authorized_root)},
            auth_headers,
        )
        self.assertEqual(200, status)

        status, body, _ = self.request(
            "POST",
            "/api/v1/file_operations/create_directory",
            {"session_id": control["session_id"], "name": "created-by-smoke", "parent_path": ""},
            auth_headers,
        )
        self.assertEqual(200, status)
        task_id = body["data"]["task"]["task_id"]
        deadline = time.monotonic() + 8
        task = None
        while time.monotonic() < deadline:
            _, task_body, _ = self.request("GET", f"/api/v1/runtime/tasks/{task_id}")
            task = task_body["data"]
            if task["status"] in {"completed", "failed"}:
                break
            time.sleep(0.1)
        self.assertEqual("completed", task["status"])

        query = urllib.parse.urlencode({"session_id": control["session_id"], "path": ""})
        status, body, _ = self.request("GET", f"/api/v1/file_operations/list?{query}")
        self.assertEqual(200, status)
        self.assertIn("created-by-smoke", {entry["name"] for entry in body["data"]["entries"]})

        traversal_query = urllib.parse.urlencode({"session_id": control["session_id"], "path": ".."})
        status, _, _ = self.request("GET", f"/api/v1/file_operations/list?{traversal_query}")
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
        self.assertEqual([(secret_phrase,)], interactions)


if __name__ == "__main__":
    unittest.main()
