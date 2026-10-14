import ast
import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch


BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

# The artifact runtime used for source tests intentionally has no application
# dependencies installed. Provider HTTP calls are mocked in every client test.
sys.modules.setdefault("requests", Mock())
config_stub = ModuleType("config")
config_stub.settings = SimpleNamespace(
    ai_config=SimpleNamespace(temperature=0.7, max_tokens=1000)
)
sys.modules.setdefault("config", config_stub)
if "fastapi" not in sys.modules:
    fastapi_stub = ModuleType("fastapi")

    class StubHTTPException(Exception):
        def __init__(self, status_code, detail):
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail

    fastapi_stub.HTTPException = StubHTTPException
    sys.modules["fastapi"] = fastapi_stub

from integrations.model_clients import DeepSeekClient, OllamaClient
from models.ai_engine import AIEngine as CompatibilityAIEngine
from runtime.local_tasks import LocalTaskRuntime
from services.intent_engine import AIEngine
from services.file_policy import FileAccessPolicy
from services.security_sandbox import SecurityConfig, SecuritySandbox
from services.storage_service import StorageService
from runtime.permissions import file_operation_permissions


class SourceContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.main_source = (BACKEND_ROOT / "main.py").read_text(encoding="utf-8")
        cls.main_tree = ast.parse(cls.main_source)

    def test_all_backend_python_files_parse(self) -> None:
        for path in BACKEND_ROOT.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            with self.subTest(path=path.relative_to(BACKEND_ROOT)):
                ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))

    def test_v2_only_route_surface(self) -> None:
        route_occurrences = []
        for path in BACKEND_ROOT.rglob("*.py"):
            if "tests" in path.parts or "__pycache__" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for decorator in node.decorator_list:
                    if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                        continue
                    if not isinstance(decorator.func.value, ast.Name) or decorator.func.value.id not in {"app", "router"}:
                        continue
                    if decorator.func.attr not in {"get", "post", "put", "patch", "delete"}:
                        continue
                    if decorator.args and isinstance(decorator.args[0], ast.Constant):
                        route_occurrences.append((decorator.func.attr.upper(), decorator.args[0].value))

        routes = set(route_occurrences)
        platform_routes = {
            identity for identity in routes if not identity[1].startswith("/api/v2/")
        }
        baseline = json.loads((BACKEND_ROOT.parent / "docs/baselines/api_routes.json").read_text(encoding="utf-8"))
        expected = {(route["method"], route["path"]) for route in baseline["routes"]}
        self.assertEqual(len(route_occurrences), len(routes), "Duplicate method/path routes")
        self.assertEqual(baseline["route_count"], len(expected), "Invalid baseline route count")
        self.assertEqual(expected, routes, "Route surface differs from the reviewed baseline")
        self.assertEqual({('GET', '/'), ('GET', '/health')}, platform_routes)
        self.assertTrue(
            {
                ("GET", "/health"),
                ("POST", "/api/v2/chat/completions"),
                ("GET", "/api/v2/security/audit_logs/export"),
                ("GET", "/api/v2/coding/tasks/{task_id}/evidence"),
                ("POST", "/api/v2/tasks"),
                ("GET", "/api/v2/tasks/{task_id}/events"),
                ("POST", "/api/v2/tasks/{task_id}/cancel"),
                ("POST", "/api/v2/tasks/{task_id}/plan"),
                ("GET", "/api/v2/tasks/{task_id}/steps"),
                ("POST", "/api/v2/tasks/{task_id}/tool-calls"),
                ("POST", "/api/v2/approvals/{approval_id}/approve"),
                ("POST", "/api/v2/tool-calls/{tool_call_id}/authorize"),
                ("POST", "/api/v2/tasks/{task_id}/steps/{step_id}/ready"),
                ("POST", "/api/v2/tasks/{task_id}/steps/{step_id}/cancel"),
                ("POST", "/api/v2/tool-calls/{tool_call_id}/enqueue"),
                ("POST", "/api/v2/execution-jobs/lease"),
                ("POST", "/api/v2/tool-calls/{tool_call_id}/verify"),
                ("GET", "/api/v2/tool-calls/{tool_call_id}/verification"),
                ("POST", "/api/v2/execution-jobs/{job_id}/complete"),
                ("POST", "/api/v2/execution-jobs/{job_id}/operations/sync"),
            }.issubset(routes)
        )

    def test_main_no_longer_redeclares_extracted_components(self) -> None:
        top_level_classes = {
            node.name for node in self.main_tree.body if isinstance(node, ast.ClassDef)
        }
        self.assertNotIn("DeepSeekClient", top_level_classes)
        self.assertNotIn("OllamaClient", top_level_classes)
        self.assertNotIn("LocalTaskRuntime", top_level_classes)
        self.assertNotIn("AIEngine", top_level_classes)
        self.assertNotIn("SecurityConfig", top_level_classes)
        self.assertNotIn("SecuritySandbox", top_level_classes)
        self.assertNotIn("WindowsAutomationService", top_level_classes)

    def test_main_is_only_composition_and_http_shell(self) -> None:
        self.assertLess(len(self.main_source.splitlines()), 1000)
        direct_http_routes = []
        for node in self.main_tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if (
                    isinstance(decorator, ast.Call)
                    and isinstance(decorator.func, ast.Attribute)
                    and isinstance(decorator.func.value, ast.Name)
                    and decorator.func.value.id == "app"
                    and decorator.func.attr in {"get", "post", "put", "patch", "delete"}
                ):
                    direct_http_routes.append(node.name)
        self.assertEqual([], direct_http_routes)

    def test_logger_is_created_before_services_that_receive_it(self) -> None:
        logger_line = self.main_source.index("logger = logging.getLogger(__name__)")
        self.assertLess(logger_line, self.main_source.index("storage_service = StorageService("))
        self.assertLess(logger_line, self.main_source.index("application_registry = ApplicationRegistry("))


class FileAccessPolicyTests(unittest.TestCase):
    def tearDown(self) -> None:
        file_operation_permissions.clear()

    def test_authorized_target_rejects_parent_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            file_operation_permissions["session"] = root
            policy = FileAccessPolicy()
            with self.assertRaises(Exception) as raised:
                policy.authorized_target("session", "../outside.txt")
            self.assertEqual(400, raised.exception.status_code)

    def test_authorized_target_resolves_inside_session_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            child = root / "child"
            child.mkdir()
            file_operation_permissions["session"] = root
            authorized_root, target = FileAccessPolicy().authorized_target("session", "child")
            self.assertEqual(root, authorized_root)
            self.assertEqual(child, target)


class IntentEngineTests(unittest.TestCase):
    def make_engine(self, applications=None) -> AIEngine:
        return AIEngine(
            "unused-model-path",
            {},
            application_index_provider=lambda: dict(applications or {}),
            application_preferences_provider=lambda: {"aliases": {}},
        )

    def test_legacy_import_points_to_active_implementation(self) -> None:
        self.assertIs(AIEngine, CompatibilityAIEngine)

    def test_questions_do_not_trigger_local_automation(self) -> None:
        intent = self.make_engine().parse_intent("为什么打不开微信？")
        self.assertEqual("unknown", intent["type"])

    def test_scanned_application_can_be_resolved_without_hardcoding(self) -> None:
        engine = self.make_engine({"自定义工具": r"C:\Tools\custom.exe"})
        intent = engine.parse_intent("请打开自定义工具")
        self.assertEqual("launch_app", intent["type"])
        self.assertEqual(r"C:\Tools\custom.exe", intent["app_path"])


class LocalTaskRuntimeTests(unittest.TestCase):
    def make_runtime(self) -> LocalTaskRuntime:
        async def security_status(_days: int):
            return {"code": 200, "data": {}}

        return LocalTaskRuntime(
            security_status_provider=security_status,
            windows_automation_provider=lambda: None,
            security_sandbox_provider=lambda: None,
        )

    def test_external_tasks_are_deduplicated_until_terminal(self) -> None:
        runtime = self.make_runtime()
        first = runtime.create_external_task("capture", "capture:1", "queued")
        second = runtime.create_external_task("capture", "capture:1", "queued again")

        self.assertFalse(first["deduplicated"])
        self.assertTrue(second["deduplicated"])
        self.assertEqual(first["task"]["task_id"], second["task"]["task_id"])

        runtime.update_external_task(first["task"]["task_id"], "completed", "done")
        third = runtime.create_external_task("capture", "capture:1", "new run")
        self.assertFalse(third["deduplicated"])
        self.assertNotEqual(first["task"]["task_id"], third["task"]["task_id"])


class SecuritySandboxTests(unittest.TestCase):
    def test_command_allowlist_rejects_shell_syntax(self) -> None:
        sandbox = SecuritySandbox(SecurityConfig({"allowed_commands": ["notepad.exe"]}))
        self.assertTrue(sandbox.check_command_safety("notepad.exe notes.txt"))
        self.assertFalse(sandbox.check_command_safety("notepad.exe & calc.exe"))

    def test_confirmed_application_provider_extends_defaults(self) -> None:
        sandbox = SecuritySandbox(
            SecurityConfig({"allowed_commands": ["notepad.exe"]}),
            application_allow_provider=lambda application: application.endswith("custom.exe"),
        )
        self.assertTrue(sandbox.check_application_safety("notepad"))
        self.assertTrue(sandbox.check_application_safety(r"C:\Tools\custom.exe"))
        self.assertFalse(sandbox.check_application_safety(r"C:\Tools\unknown.exe"))

    def test_audit_sink_receives_bounded_metadata(self) -> None:
        persisted = []
        sandbox = SecuritySandbox(
            SecurityConfig({"allowed_commands": []}),
            audit_sink=persisted.append,
        )
        sandbox.audit_operation("test", True, "completed", {"process_id": 42})
        self.assertEqual(1, len(persisted))
        self.assertEqual(42, persisted[0]["details"]["process_id"])
        self.assertEqual(1, sandbox.get_security_status()["audit_log_count"])


class StorageServiceTests(unittest.TestCase):
    class DataAccessStub:
        def __init__(self):
            self.settings = {}

        def get_settings(self, setting_id):
            return dict(self.settings.get(setting_id, {}))

        def save_settings(self, setting_id, values):
            self.settings[setting_id] = dict(values)
            return True

    def make_service(self, data_access, root: Path) -> StorageService:
        return StorageService(
            settings=SimpleNamespace(database_url=f"sqlite:///{(root / 'test.db').as_posix()}"),
            data_access_provider=lambda: data_access,
            security_sandbox_provider=lambda: None,
            packet_capture_sessions_provider=lambda: {},
            local_data_directory_provider=lambda: root,
            captures_directory_provider=lambda: root / "captures",
            application_preferences_path=root / "preferences.json",
            logger=logging.getLogger("storage-test"),
        )

    def test_policy_is_validated_and_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_access = self.DataAccessStub()
            service = self.make_service(data_access, Path(directory))
            saved = service.save_policy(30, 48)
            self.assertEqual(30, saved["retention_days"])
            self.assertEqual(saved, service.get_policy())

    def test_invalid_policy_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = self.make_service(self.DataAccessStub(), Path(directory))
            with self.assertRaises(ValueError):
                service.save_policy(2, 24)


class ModelClientTests(unittest.TestCase):
    @patch("integrations.model_clients.requests.post")
    def test_deepseek_filters_untrusted_message_shapes(self, post: Mock) -> None:
        response = Mock()
        response.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
        post.return_value = response
        client = DeepSeekClient("secret", "https://example.invalid/", "model", 12)

        result = client.chat(
            [
                {"role": "user", "content": "hello"},
                {"role": "tool", "content": "must not pass"},
                {"role": "assistant", "content": {"not": "text"}},
            ]
        )

        self.assertEqual("ok", result)
        sent_messages = post.call_args.kwargs["json"]["messages"]
        self.assertEqual([{"role": "user", "content": "hello"}], sent_messages[1:])
        response.raise_for_status.assert_called_once()

    @patch("integrations.model_clients.requests.post")
    def test_ollama_limits_local_vision_attachments(self, post: Mock) -> None:
        response = Mock()
        response.json.return_value = {"message": {"content": "ok"}}
        post.return_value = response
        client = OllamaClient("http://127.0.0.1:11434/", "vision-model")

        client.chat([{"role": "user", "content": "look", "images": ["1", "2", "3", "4", "5", 6]}])

        sent_messages = post.call_args.kwargs["json"]["messages"]
        self.assertEqual(["1", "2", "3", "4"], sent_messages[1]["images"])


if __name__ == "__main__":
    unittest.main()
