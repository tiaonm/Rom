"""独立 Verifier 的纯规则测试。"""

import unittest
import tempfile
import hashlib
import json
import sys
from pathlib import Path

from domain.task_kernel import VerificationVerdict
from runtime.verifiers import VerificationRequest, VerifierRegistry
from runtime.tool_adapters import ToolAdapterRegistry, ToolExecutionRequest


def request_with(output_payload: dict) -> VerificationRequest:
    return VerificationRequest(
        task_id="task-1",
        step_id="step-1",
        tool_call_id="tool-1",
        tool_id="application.launch",
        tool_version="1",
        dry_run=True,
        parameter_hash="a" * 64,
        input_payload={"application_id": "example.app", "arguments": ["--safe"]},
        output_payload=output_payload,
        output_payload_hash="b" * 64,
        resource_scope=("application:example.app",),
    )


class ApplicationLaunchVerifierTests(unittest.TestCase):
    def test_matching_dry_run_produces_passed_evidence(self) -> None:
        """完全匹配的预演输出形成逐项证据，而非仅返回 success。"""

        decision = VerifierRegistry().verify(
            request_with(
                {
                    "adapter_id": "application.launch.dry_run",
                    "adapter_version": "1",
                    "executed": False,
                    "dry_run": True,
                    "would_launch": "example.app",
                    "arguments": ["--safe"],
                }
            )
        )
        self.assertIs(VerificationVerdict.PASSED, decision.verdict)
        self.assertFalse(decision.failure_codes)
        self.assertTrue(all(decision.evidence_package["checks"].values()))

    def test_mismatched_output_is_failed(self) -> None:
        """Worker 自称成功不能覆盖参数和无副作用检查。"""

        decision = VerifierRegistry().verify(
            request_with(
                {
                    "adapter_id": "application.launch.dry_run",
                    "adapter_version": "1",
                    "executed": True,
                    "dry_run": True,
                    "would_launch": "different.app",
                    "arguments": ["--safe"],
                }
            )
        )
        self.assertIs(VerificationVerdict.FAILED, decision.verdict)
        self.assertIn("NO_SIDE_EFFECT_REPORTED", decision.failure_codes)
        self.assertIn("APPLICATION_MATCHES", decision.failure_codes)

    def test_unknown_tool_version_has_no_implicit_verifier(self) -> None:
        """规则版本必须精确匹配，避免新工具沿用过时验收标准。"""

        request = request_with({})
        request = VerificationRequest(
            task_id=request.task_id,
            step_id=request.step_id,
            tool_call_id=request.tool_call_id,
            tool_id=request.tool_id,
            tool_version="2",
            dry_run=request.dry_run,
            parameter_hash=request.parameter_hash,
            input_payload=request.input_payload,
            output_payload=request.output_payload,
            output_payload_hash=request.output_payload_hash,
            resource_scope=request.resource_scope,
        )
        with self.assertRaises(ValueError):
            VerifierRegistry().verify(request)

    def test_real_launch_is_independently_verified_from_pid_and_journal(self) -> None:
        """Verifier 独立读取受控子进程身份，不能只相信 Worker 输出。"""

        from tests.test_worker_boundary import ApplicationLaunchAdapterTests, MemoryProcessJournal

        journal = MemoryProcessJournal()
        executable = Path(sys.executable).resolve()
        arguments = ["-c", "import time; time.sleep(10)"]
        stat = executable.stat()
        manifest = {
            "schema_version": 1,
            "tool_id": "application.launch",
            "tool_version": "1",
            "application_id": "test.python",
            "executable_path": str(executable),
            "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
            "file_size": stat.st_size,
            "file_mtime_ns": stat.st_mtime_ns,
            "arguments": arguments,
        }
        manifest_hash = hashlib.sha256(
            json.dumps(manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
        ).hexdigest()
        execution_request = ToolExecutionRequest(
            job_id="job-verifier-process",
            tool_call_id="tool-verifier-process",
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
            dry_run=False,
            timeout_seconds=3,
            process_journal=journal,
        )
        # 生产注册表拒绝解释器；单独用受控测试进程保留底层 Verifier 的 OS 身份验收。
        self.assertEqual('POLICY_DENIED', ToolAdapterRegistry().execute(execution_request).error_code)
        from runtime.tool_adapters import ApplicationLaunchDryRunAdapter, _LAUNCHED_PROCESS_HANDLES
        output = ApplicationLaunchDryRunAdapter().execute(execution_request)
        self.assertTrue(output.succeeded)
        try:
            decision = VerifierRegistry().verify(
                VerificationRequest(
                    task_id="task-process",
                    step_id="step-process",
                    tool_call_id="tool-verifier-process",
                    tool_id="application.launch",
                    tool_version="1",
                    dry_run=False,
                    parameter_hash="e" * 64,
                    input_payload=execution_request.input_payload,
                    output_payload=output.output_payload,
                    output_payload_hash="f" * 64,
                    resource_scope=execution_request.resource_scope,
                    process_launch_journal=journal.get(),
                )
            )
            self.assertIs(VerificationVerdict.PASSED, decision.verdict)
            self.assertTrue(all(decision.evidence_package["checks"].values()))
        finally:
            ApplicationLaunchAdapterTests.reap_process(
                _LAUNCHED_PROCESS_HANDLES[output.output_payload["pid"]]
            )


class FileOrganizeVerifierTests(unittest.TestCase):
    def test_independent_scan_accepts_only_matching_conflict_free_plan(self) -> None:
        """Verifier 重新读取文件状态，不能只采信 Worker 自报计数。"""

        with tempfile.TemporaryDirectory() as value:
            root = Path(value).resolve()
            (root / "photo.jpg").write_bytes(b"photo")
            moves = [{"source": "photo.jpg", "destination": "images/photo.jpg"}]
            execution_request = ToolExecutionRequest(
                job_id="job-file",
                tool_call_id="tool-file",
                tool_id="file.organize",
                tool_version="1",
                input_schema_version=1,
                input_payload={"root_path": str(root), "moves": moves},
                resource_scope=(f"directory:{root}",),
                dry_run=True,
                timeout_seconds=30,
            )
            output = ToolAdapterRegistry().execute(execution_request)
            self.assertTrue(output.succeeded)
            decision = VerifierRegistry().verify(
                VerificationRequest(
                    task_id="task-file",
                    step_id="step-file",
                    tool_call_id="tool-file",
                    tool_id="file.organize",
                    tool_version="1",
                    dry_run=True,
                    parameter_hash="c" * 64,
                    input_payload=execution_request.input_payload,
                    output_payload=output.output_payload,
                    output_payload_hash="d" * 64,
                    resource_scope=execution_request.resource_scope,
                )
            )
            self.assertIs(VerificationVerdict.PASSED, decision.verdict)
            self.assertTrue(all(decision.evidence_package["checks"].values()))
            self.assertTrue((root / "photo.jpg").exists())

    def test_existing_destination_causes_failed_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as value:
            root = Path(value).resolve()
            (root / "source.txt").write_text("source", encoding="utf-8")
            (root / "target.txt").write_text("target", encoding="utf-8")
            moves = [{"source": "source.txt", "destination": "target.txt"}]
            execution_request = ToolExecutionRequest(
                job_id="job-file",
                tool_call_id="tool-file",
                tool_id="file.organize",
                tool_version="1",
                input_schema_version=1,
                input_payload={"root_path": str(root), "moves": moves},
                resource_scope=(f"directory:{root}",),
                dry_run=True,
                timeout_seconds=30,
            )
            output = ToolAdapterRegistry().execute(execution_request)
            decision = VerifierRegistry().verify(
                VerificationRequest(
                    task_id="task-file",
                    step_id="step-file",
                    tool_call_id="tool-file",
                    tool_id="file.organize",
                    tool_version="1",
                    dry_run=True,
                    parameter_hash="c" * 64,
                    input_payload=execution_request.input_payload,
                    output_payload=output.output_payload,
                    output_payload_hash="d" * 64,
                    resource_scope=execution_request.resource_scope,
                )
            )
            self.assertIs(VerificationVerdict.FAILED, decision.verdict)
            self.assertIn("ALL_MOVES_ARE_CONFLICT_FREE", decision.failure_codes)


if __name__ == "__main__":
    unittest.main()
