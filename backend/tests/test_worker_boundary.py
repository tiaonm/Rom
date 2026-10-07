"""独立 Worker 身份和 dry-run 工具适配器测试。"""

import hashlib
import json
import subprocess
import sys
import time
import tempfile
import unittest
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from runtime.tool_adapters import (
    ApplicationLaunchDryRunAdapter,
    FileOrganizeDryRunAdapter,
    ToolAdapterRegistry,
    ToolExecutionRequest,
    _LAUNCHED_PROCESS_HANDLES,
)
from runtime.worker_identity import derive_worker_token, is_worker_endpoint, verify_worker_token


class WorkerIdentityTests(unittest.TestCase):
    def test_token_is_bound_to_worker_and_profile(self):
        token = derive_worker_token("root-secret", "worker:one", "process")
        self.assertTrue(verify_worker_token("root-secret", "worker:one", "process", token))
        self.assertFalse(verify_worker_token("root-secret", "worker:two", "process", token))
        self.assertFalse(verify_worker_token("root-secret", "worker:one", "filesystem", token))

    def test_only_execution_endpoints_accept_worker_identity(self):
        self.assertTrue(is_worker_endpoint("POST", "/api/v2/execution-jobs/lease"))
        self.assertTrue(is_worker_endpoint("POST", "/api/v2/execution-jobs/job-1/complete"))
        self.assertTrue(is_worker_endpoint("POST", "/api/v2/execution-jobs/job-1/operations/sync"))
        self.assertFalse(is_worker_endpoint("POST", "/api/v2/tool-calls/call-1/enqueue"))
        self.assertFalse(is_worker_endpoint("POST", "/api/v2/execution-jobs/recover-expired"))


class ApplicationLaunchAdapterTests(unittest.TestCase):
    def execute_process_fixture(self, request):
        # 生产分派必须拒绝解释器。以下三个底层日志测试显式直接调用适配器，
        # 用测试自身的短寿命进程验证 OS 身份和崩溃收养，不对生产政策开后门。
        denied = ToolAdapterRegistry().execute(request)
        self.assertEqual('POLICY_DENIED', denied.error_code)
        return ApplicationLaunchDryRunAdapter().execute(request)

    def request(self, *, dry_run=True, scope=("application:example.app",)):
        return ToolExecutionRequest(
            job_id="job-1",
            tool_call_id="call-1",
            tool_id="application.launch",
            tool_version="1",
            input_schema_version=1,
            input_payload={"application_id": "example.app", "arguments": ["--safe"]},
            resource_scope=scope,
            dry_run=dry_run,
            timeout_seconds=30,
        )

    def test_dry_run_returns_structured_plan_without_execution(self):
        result = ToolAdapterRegistry().execute(self.request())
        self.assertTrue(result.succeeded)
        self.assertFalse(result.output_payload["executed"])
        self.assertEqual("example.app", result.output_payload["would_launch"])

    def test_real_launch_requires_verified_manifest(self):
        result = ToolAdapterRegistry().execute(self.request(dry_run=False))
        self.assertFalse(result.succeeded)
        self.assertEqual("LAUNCH_MANIFEST_MISMATCH", result.error_code)

    def test_scope_mismatch_is_rejected(self):
        result = ToolAdapterRegistry().execute(self.request(scope=("application:other.app",)))
        self.assertFalse(result.succeeded)
        self.assertEqual("RESOURCE_SCOPE_MISMATCH", result.error_code)

    @staticmethod
    def controlled_request(*, dry_run: bool, journal=None, arguments=None):
        """只用当前测试解释器启动短寿命子进程，不接触用户个人应用。"""

        executable = Path(sys.executable).resolve()
        arguments = arguments or ["-c", "import time; time.sleep(10)"]
        stat = executable.stat()
        digest = hashlib.sha256(executable.read_bytes()).hexdigest()
        manifest = {
            "schema_version": 1,
            "tool_id": "application.launch",
            "tool_version": "1",
            "application_id": "test.python",
            "executable_path": str(executable),
            "executable_sha256": digest,
            "file_size": stat.st_size,
            "file_mtime_ns": stat.st_mtime_ns,
            "arguments": arguments,
        }
        manifest_hash = hashlib.sha256(
            json.dumps(manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
        ).hexdigest()
        return ToolExecutionRequest(
            job_id="job-controlled-process",
            tool_call_id="call-controlled-process",
            tool_id="application.launch",
            tool_version="1",
            input_schema_version=1,
            input_payload={
                "application_id": "test.python",
                "arguments": arguments,
                "launch_manifest": manifest,
                "launch_manifest_hash": manifest_hash,
            },
            resource_scope=("application:test.python",),
            dry_run=dry_run,
            timeout_seconds=3,
            process_journal=journal,
        )

    def test_real_launch_uses_journal_and_returns_os_process_identity(self):
        journal = MemoryProcessJournal()
        request = self.controlled_request(dry_run=False, journal=journal)
        result = self.execute_process_fixture(request)
        self.assertTrue(result.succeeded)
        process = _LAUNCHED_PROCESS_HANDLES[result.output_payload["pid"]]
        self.addCleanup(self.reap_process, process)
        self.assertEqual("started", journal.record["status"])
        self.assertEqual(result.output_payload["pid"], journal.record["pid"])

    @staticmethod
    def reap_process(process):
        # 回收拥有的 Popen 句柄；仅通过 psutil 等待不会更新 Popen.returncode。
        try:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
        finally:
            _LAUNCHED_PROCESS_HANDLES.pop(process.pid, None)

    def test_immediate_exit_is_not_reported_as_success(self):
        journal = MemoryProcessJournal()
        request = self.controlled_request(
            dry_run=False, journal=journal, arguments=["-c", "raise SystemExit(7)"]
        )
        result = self.execute_process_fixture(request)
        self.assertFalse(result.succeeded)
        self.assertEqual("PROCESS_STARTUP_FAILED", result.error_code)
        self.assertEqual("needs_attention", journal.record["status"])

    def test_prepared_launch_recovers_unique_process_without_duplicate_start(self):
        """模拟 Popen 后 Worker 崩溃，重试应收养唯一新 PID 而不是再次启动。"""

        journal = MemoryProcessJournal()
        request = self.controlled_request(dry_run=False, journal=journal)
        manifest = request.input_payload["launch_manifest"]
        executable = Path(manifest["executable_path"]).resolve()
        arguments = request.input_payload["arguments"]
        journal.prepare(
            {
                "application_id": "test.python",
                "executable_path_hash": hashlib.sha256(
                    str(executable).casefold().encode("utf-8")
                ).hexdigest(),
                "executable_sha256": manifest["executable_sha256"],
                "arguments_hash": hashlib.sha256(
                    json.dumps(arguments, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
                ).hexdigest(),
                "baseline_pids": [],
            }
        )
        child = subprocess.Popen(
            [str(executable), *arguments],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            time.sleep(0.1)
            result = self.execute_process_fixture(request)
            self.assertTrue(result.succeeded)
            self.assertTrue(result.output_payload["recovered"])
            self.assertEqual(child.pid, result.output_payload["pid"])
        finally:
            child.terminate()
            child.wait(timeout=5)


class FileOrganizeAdapterTests(unittest.TestCase):
    def request(self, root: Path, moves: list[dict], *, dry_run: bool = True):
        return ToolExecutionRequest(
            job_id="job-files",
            tool_call_id="call-files",
            tool_id="file.organize",
            tool_version="1",
            input_schema_version=1,
            input_payload={"root_path": str(root), "moves": moves},
            resource_scope=(f"directory:{root.resolve()}",),
            dry_run=dry_run,
            timeout_seconds=30,
        )

    def test_dry_run_scans_sources_without_moving_files(self):
        """预演返回逐文件计划，并保持源文件和目标路径不变。"""

        with tempfile.TemporaryDirectory() as value:
            root = Path(value).resolve()
            source = root / "report.txt"
            source.write_text("evidence", encoding="utf-8")
            result = ToolAdapterRegistry().execute(
                self.request(root, [{"source": "report.txt", "destination": "archive/report.txt"}])
            )
            self.assertTrue(result.succeeded)
            self.assertEqual(1, result.output_payload["requested_moves"])
            self.assertEqual(1, result.output_payload["verified_sources"])
            self.assertEqual(0, result.output_payload["failed_moves"])
            self.assertEqual(64, len(result.output_payload["operation_manifest_hash"]))
            self.assertEqual(64, len(result.output_payload["rollback_manifest_hash"]))
            rollback = result.output_payload["rollback_manifest"]["actions"][0]
            self.assertEqual("archive/report.txt", rollback["source"])
            self.assertEqual("report.txt", rollback["destination"])
            self.assertFalse(result.output_payload["rollback_available"])
            self.assertTrue(source.exists())
            self.assertFalse((root / "archive" / "report.txt").exists())

    def test_parent_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as value:
            root = Path(value).resolve()
            result = ToolAdapterRegistry().execute(
                self.request(root, [{"source": "../outside.txt", "destination": "safe.txt"}])
            )
            self.assertFalse(result.succeeded)
            self.assertEqual("UNSAFE_FILE_PLAN", result.error_code)

    def test_existing_destination_is_reported_as_conflict(self):
        with tempfile.TemporaryDirectory() as value:
            root = Path(value).resolve()
            (root / "source.txt").write_text("source", encoding="utf-8")
            (root / "target.txt").write_text("target", encoding="utf-8")
            result = ToolAdapterRegistry().execute(
                self.request(root, [{"source": "source.txt", "destination": "target.txt"}])
            )
            self.assertTrue(result.succeeded)
            self.assertEqual(1, result.output_payload["failed_moves"])
            self.assertIn(
                "DESTINATION_EXISTS",
                result.output_payload["planned_moves"][0]["conflict_codes"],
            )

    def test_real_file_move_requires_persistent_journal(self):
        with tempfile.TemporaryDirectory() as value:
            root = Path(value).resolve()
            result = ToolAdapterRegistry().execute(
                self.request(root, [{"source": "a.txt", "destination": "b.txt"}], dry_run=False)
            )
            self.assertFalse(result.succeeded)
            self.assertEqual("JOURNAL_REQUIRED", result.error_code)

    @staticmethod
    def real_request(root: Path, moves: list[dict], preflight: dict, journal):
        return ToolExecutionRequest(
            job_id="job-real-files",
            tool_call_id="call-real-files",
            tool_id="file.organize",
            tool_version="1",
            input_schema_version=1,
            input_payload={
                "root_path": str(root),
                "moves": moves,
                "preflight_manifest_hash": preflight["operation_manifest_hash"],
                "operation_manifest": preflight["operation_manifest"],
                "rollback_manifest": preflight["rollback_manifest"],
                "rollback_required": True,
            },
            resource_scope=(f"directory:{root.resolve()}",),
            dry_run=False,
            timeout_seconds=30,
            journal=journal,
        )

    def test_failure_after_first_move_rolls_back_in_reverse_order(self):
        """第二项记账失败时，第一项移动必须恢复且不得自动宣告成功。"""

        with tempfile.TemporaryDirectory() as value:
            root = Path(value).resolve()
            (root / "a.txt").write_text("a", encoding="utf-8")
            (root / "b.txt").write_text("b", encoding="utf-8")
            moves = [
                {"source": "a.txt", "destination": "sorted/a.txt"},
                {"source": "b.txt", "destination": "sorted/b.txt"},
            ]
            preflight = ToolAdapterRegistry().execute(self.request(root, moves)).output_payload
            journal = MemoryJournal(fail_prepare_ordinal=1)
            result = ToolAdapterRegistry().execute(
                self.real_request(root, moves, preflight, journal)
            )
            self.assertFalse(result.succeeded)
            self.assertEqual("NO_RETRY_ROLLED_BACK", result.error_code)
            self.assertTrue((root / "a.txt").exists())
            self.assertTrue((root / "b.txt").exists())
            self.assertFalse((root / "sorted" / "a.txt").exists())
            self.assertEqual("rolled_back", journal.records[0]["status"])

    def test_crash_after_rename_is_reconciled_from_prepared_log(self):
        """模拟 rename 后进程崩溃，重启 Worker 应补记 moved 而不是重复移动。"""

        with tempfile.TemporaryDirectory() as value:
            root = Path(value).resolve()
            source = root / "resume.txt"
            destination = root / "done" / "resume.txt"
            source.write_text("resume", encoding="utf-8")
            moves = [{"source": "resume.txt", "destination": "done/resume.txt"}]
            preflight = ToolAdapterRegistry().execute(self.request(root, moves)).output_payload
            manifest_item = preflight["operation_manifest"]["moves"][0]
            journal = MemoryJournal()
            journal.prepare(
                {
                    "ordinal": 0,
                    "source_path_hash": FileOrganizeDryRunAdapter._path_hash("resume.txt"),
                    "destination_path_hash": FileOrganizeDryRunAdapter._path_hash("done/resume.txt"),
                    "source_size": manifest_item["preconditions"]["source_size"],
                    "source_mtime_ns": str(manifest_item["preconditions"]["source_mtime_ns"]),
                    "created_parent_count": 1,
                }
            )
            destination.parent.mkdir()
            source.rename(destination)
            result = ToolAdapterRegistry().execute(
                self.real_request(root, moves, preflight, journal)
            )
            self.assertTrue(result.succeeded)
            self.assertEqual("moved", journal.records[0]["status"])
            self.assertFalse(source.exists())
            self.assertTrue(destination.exists())

    def test_rollback_mismatch_requires_manual_attention(self):
        """回滚前目标被外部修改时不得覆盖，必须保留现场并升级人工处理。"""

        with tempfile.TemporaryDirectory() as value:
            root = Path(value).resolve()
            (root / "a.txt").write_text("a", encoding="utf-8")
            (root / "b.txt").write_text("b", encoding="utf-8")
            moves = [
                {"source": "a.txt", "destination": "sorted/a.txt"},
                {"source": "b.txt", "destination": "sorted/b.txt"},
            ]
            preflight = ToolAdapterRegistry().execute(self.request(root, moves)).output_payload

            def tamper() -> None:
                (root / "sorted" / "a.txt").write_text("externally changed", encoding="utf-8")

            journal = MemoryJournal(fail_prepare_ordinal=1, on_fail_prepare=tamper)
            result = ToolAdapterRegistry().execute(
                self.real_request(root, moves, preflight, journal)
            )
            self.assertFalse(result.succeeded)
            self.assertEqual("NEEDS_ATTENTION_ROLLBACK_FAILED", result.error_code)
            self.assertFalse((root / "a.txt").exists())
            self.assertTrue((root / "sorted" / "a.txt").exists())
            self.assertEqual("rollback_failed", journal.records[0]["status"])


class MemoryJournal:
    """仅用于适配器故障注入；生产环境使用控制面持久化日志。"""

    def __init__(
        self, fail_prepare_ordinal: int | None = None, on_fail_prepare=None
    ) -> None:
        self.records: dict[int, dict] = {}
        self.fail_prepare_ordinal = fail_prepare_ordinal
        self.on_fail_prepare = on_fail_prepare

    def list(self):
        return [dict(self.records[key]) for key in sorted(self.records)]

    def prepare(self, payload):
        if payload["ordinal"] == self.fail_prepare_ordinal:
            if self.on_fail_prepare:
                self.on_fail_prepare()
            raise OSError("injected journal failure")
        record = {**payload, "status": "prepared", "error_code": None}
        self.records[payload["ordinal"]] = record
        return dict(record)

    def transition(self, ordinal, target, error_code=None):
        record = self.records[ordinal]
        record["status"] = target
        record["error_code"] = error_code
        return dict(record)


class MemoryProcessJournal:
    """仅用于真实启动故障边界测试；生产环境使用控制面日志服务。"""

    def __init__(self) -> None:
        self.record = None

    def get(self):
        return dict(self.record) if self.record else None

    def prepare(self, payload):
        self.record = {**payload, "status": "prepared", "pid": None, "process_create_time": None}
        return dict(self.record)

    def transition(self, target, *, pid=None, process_create_time=None, error_code=None):
        self.record.update(
            status=target,
            pid=pid if pid is not None else self.record.get("pid"),
            process_create_time=(
                process_create_time
                if process_create_time is not None
                else self.record.get("process_create_time")
            ),
            error_code=error_code,
        )
        return dict(self.record)

if __name__ == "__main__":
    unittest.main()
