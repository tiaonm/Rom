"""独立进程测试真实 FastAPI DTO，避免旧测试安装的模块替身污染。"""
import os
import subprocess
import sys
import unittest
from pathlib import Path


@unittest.skipUnless(os.environ.get("ASTRACORE_RUNTIME_SMOKE") == "1", "requires runtime dependencies")
class PlannerHTTPTests(unittest.TestCase):
    def test_http_candidate_boundaries(self):
        if os.environ.get("PLANNER_HTTP_CHILD") != "1":
            result = subprocess.run([sys.executable, str(Path(__file__).resolve())],
                env={**os.environ, "PLANNER_HTTP_CHILD": "1"}, capture_output=True, text=True,
                encoding='utf-8', errors='replace', timeout=60)
            self.assertEqual(0, result.returncode, (result.stdout or '') + (result.stderr or ''))
            return
        import hashlib
        import json
        from types import SimpleNamespace
        from unittest.mock import Mock
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from fastapi import FastAPI
        import asyncio
        from contextlib import nullcontext
        from api.v2.planner import create_planner_router
        goal = b"open notepad"
        task = SimpleNamespace(version=1, status=SimpleNamespace(value="created"), goal_payload_ref="goal")
        record = SimpleNamespace(task_id="task", status="available", content=goal,
                                 payload_hash=hashlib.sha256(goal).hexdigest())
        service = Mock()
        service.get_task.return_value = task
        service.store.read_payload.return_value = record
        config = {"provider": "ollama", "ollama_base_url": "http://127.0.0.1:11434", "model": "test"}
        model = Mock()
        factory = Mock(return_value=model)
        cloud = Mock(return_value=model)
        app = FastAPI()
        app.include_router(create_planner_router(service_provider=lambda: service,
                           settings_provider=lambda: config, client_factory=factory, cloud_factory=cloud))
        body = {"expected_version": 1, "application_id": "notepad"}
        plan = {"schema_version": 1, "template_id": "application.launch",
                "intent": {"application_id": "notepad", "arguments": []}, "max_runtime_seconds": 300}
        async def asgi_post(payload):
            output = []
            async def receive():
                return {"type": "http.request", "body": json.dumps(payload).encode(), "more_body": False}
            async def send(event):
                output.append(event)
            await app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "POST", "scheme": "http", "server": ("test", 80),
                "client": ("127.0.0.1", 1234), "root_path": "", "query_string": b"",
                "path": "/api/v2/tasks/task/plan-candidate",
                "headers": [(b"content-type", b"application/json")]}, receive, send)
            data = json.loads(b"".join(event.get("body", b"") for event in output))
            return SimpleNamespace(status_code=output[0]["status"], text=str(data), json=lambda: data)
        with nullcontext():
            def post(payload=body):
                return asyncio.run(asgi_post(payload))
            model.chat.return_value = json.dumps({"kind": "candidate", "plan": plan})
            response = post()
            self.assertEqual(200, response.status_code, response.text)
            self.assertFalse(response.json()["data"]["execution_authorized"])
            self.assertEqual("candidate_ready", response.json()["data"]["status"])
            factory.assert_called_with(config["ollama_base_url"], "test", timeout_seconds=30)
            self.assertEqual(409, post({**body, "expected_version": 2}).status_code)
            self.assertEqual(422, post({**body, "approval": True}).status_code)
            count = model.chat.call_count
            config["provider"] = "deepseek"
            self.assertEqual(400, post().status_code)
            cloud.assert_not_called()
            self.assertEqual(200, post({**body, "allow_cloud": True}).status_code)
            cloud.assert_called_once_with("test")
            self.assertEqual(422, post({**body, "allow_cloud": "true"}).status_code)
            count = model.chat.call_count
            config["provider"] = "ollama"
            config["ollama_base_url"] = "http://example.com"
            self.assertEqual(400, post().status_code)
            self.assertEqual(count, model.chat.call_count)
            config["ollama_base_url"] = "http://127.0.0.1:11434"
            model.chat.return_value = json.dumps({"kind": "clarification", "questions": ["确认应用？"]})
            self.assertEqual("needs_clarification", post().json()["data"]["status"])
            model.chat.side_effect = TimeoutError("private detail")
            self.assertEqual("unavailable", post().json()["data"]["status"])
            def change_during_generation(*args):
                service.get_task.return_value = SimpleNamespace(version=2)
                return json.dumps({"kind": "candidate", "plan": plan})
            model.chat.side_effect = change_during_generation
            self.assertEqual(409, post().status_code)
            service.get_task.return_value = task
            record.status = "deleted"
            self.assertEqual(409, post().status_code)


if __name__ == "__main__":
    unittest.main()
