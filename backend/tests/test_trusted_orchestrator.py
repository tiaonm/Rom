"""有限 Planner 与统一可信编排路径的回归测试。"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path


RUNTIME_SMOKE_ENABLED = os.environ.get("ASTRACORE_RUNTIME_SMOKE") == "1"

if RUNTIME_SMOKE_ENABLED:
    from infrastructure.execution_queue_store import ExecutionQueueStore
    from infrastructure.file_operation_journal_store import FileOperationJournalStore
    from infrastructure.migrations import upgrade_database
    from infrastructure.orchestration_store import OrchestrationStore
    from infrastructure.task_anchor_store import TaskAnchorStore
    from infrastructure.task_event_store import TaskEventStore, ProjectionVersionConflict
    from infrastructure.verification_store import VerificationStore
    from runtime.tool_adapters import ToolAdapterRegistry, ToolExecutionRequest
    from services.execution_queue_service import ExecutionQueueService
    from services.task_application_service import TaskApplicationService
    from services.task_anchor_service import TaskAnchorService
    from services.trusted_task_orchestrator import TrustedTaskOrchestrator
    from services.verification_service import VerificationService
    from domain.task_kernel import TaskStatus, utc_now


@unittest.skipUnless(RUNTIME_SMOKE_ENABLED, "set ASTRACORE_RUNTIME_SMOKE=1 to run orchestration tests")
class TrustedTaskOrchestratorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = tempfile.TemporaryDirectory()
        database = Path(self.workspace.name) / "orchestration.db"
        upgrade_database(f"sqlite:///{database.as_posix()}")
        self.task_store = TaskEventStore(f"sqlite:///{database.as_posix()}")
        self.task_service = TaskApplicationService(self.task_store)
        self.anchor_service = TaskAnchorService(TaskAnchorStore(self.task_store))
        queue_store = ExecutionQueueStore(self.task_store)
        self.queue_store = queue_store
        self.queue = ExecutionQueueService(queue_store)
        self.file_journal = FileOperationJournalStore(queue_store)
        self.verifier = VerificationService(
            self.task_store, VerificationStore(self.task_store),
            self.file_journal,
        )
        self.orchestrator = TrustedTaskOrchestrator(
            OrchestrationStore(self.task_store), self.task_service,
            self.queue, self.verifier, self.anchor_service,
        )

    def tearDown(self) -> None:
        self.task_store.close()
        self.workspace.cleanup()

    def _run_one_worker_job(self, task_id: str) -> None:
        leased = self.queue.lease_next("filesystem", "worker:test", lease_seconds=30)
        self.assertIsNotNone(leased)
        envelope = self.queue.execution_envelope(leased)
        journal = None
        if not envelope["dry_run"]:
            store = self.file_journal
            job_id, worker_id, token = leased.job.job_id, "worker:test", leased.lease_token

            class Journal:
                """测试 Worker 使用与生产端点相同的持久化逐文件日志。"""

                def list(self):
                    return [dict(
                        ordinal=item.ordinal, source_path_hash=item.source_path_hash,
                        destination_path_hash=item.destination_path_hash,
                        source_size=item.source_size, source_mtime_ns=item.source_mtime_ns,
                        created_parent_count=item.created_parent_count,
                        status=item.status, error_code=item.error_code,
                    ) for item in store.list_with_lease(job_id, worker_id, token)]

                def prepare(self, payload):
                    store.prepare(job_id, worker_id, token, **payload)
                    return payload

                def transition(self, ordinal, target, error_code=None):
                    store.transition(job_id, worker_id, token, ordinal=ordinal,
                                     target=target, error_code=error_code)
                    return {"ordinal": ordinal, "status": target}

            journal = Journal()
        result = ToolAdapterRegistry().execute(ToolExecutionRequest(
            job_id=envelope["job_id"], tool_call_id=envelope["tool_call_id"],
            tool_id=envelope["tool_id"], tool_version=envelope["tool_version"],
            input_schema_version=envelope["input_schema_version"],
            input_payload=envelope["input_payload"],
            resource_scope=tuple(envelope["resource_scope"]), dry_run=envelope["dry_run"],
            timeout_seconds=envelope["timeout_seconds"],
            journal=journal,
        ))
        self.assertTrue(result.succeeded)
        self.queue.complete(
            leased.job.job_id, "worker:test", leased.lease_token,
            output_payload=result.output_payload,
        )

    def test_unanchored_task_auto_accepts_machine_evidence(self) -> None:
        """无自然语言契约时，两个 Verifier 通过即可生成任务级验收事实。"""

        root = Path(self.workspace.name).resolve()
        (root / "auto.txt").write_text("trusted", encoding="utf-8")
        result = self.orchestrator.start(
            goal="整理文件", template_id="file.organize",
            intent={"root_path": str(root), "moves": [
                {"source": "auto.txt", "destination": "archive/auto.txt"}
            ]}, max_runtime_seconds=300, idempotency_key="auto-accept-start",
            correlation_id="test", actor_id="local-ui:test",
        )
        self._run_one_worker_job(result["task_id"])
        awaiting = self.orchestrator.advance(
            result["task_id"], correlation_id="test", actor_id="local-ui:test"
        )
        self.orchestrator.approve(
            result["task_id"], reason="确认", idempotency_key="auto-accept-approval",
            correlation_id="test", actor_id="local-ui:test",
        )
        self._run_one_worker_job(result["task_id"])
        completed = self.orchestrator.advance(
            result["task_id"], correlation_id="test", actor_id="local-ui:test"
        )
        self.assertEqual("completed", completed["phase"])
        self.assertEqual("passed", completed["acceptance"]["status"])
        self.assertEqual("machine", completed["acceptance"]["confirmation_source"])
        self.assertTrue((root / "archive" / "auto.txt").exists())

    def test_maintenance_stops_at_approval_and_human_acceptance(self):
        """后台周期只推进已授权状态，不能创造人工批准或替用户验收。"""
        from runtime.task_maintenance import TaskMaintenance
        root = Path(self.workspace.name).resolve()
        (root / "cycle.txt").write_text("trusted", encoding="utf-8")
        started = self.orchestrator.start(goal="自动预演", template_id="file.organize",
            intent={"root_path": str(root), "moves": [{"source": "cycle.txt", "destination": "archive/cycle.txt"}]},
            max_runtime_seconds=300, idempotency_key="maintenance-start",
            correlation_id="test", actor_id="local-ui:test")
        self._run_one_worker_job(started["task_id"])
        maintenance = TaskMaintenance(self.task_service, self.queue, orchestrator=self.orchestrator)
        maintenance.cycle()
        self.assertEqual("awaiting_approval", self.orchestrator.snapshot(started["task_id"])["phase"])
        self.assertEqual("local-ui:test", self.task_store.list_approvals(started["task_id"])[0].issued_by)
        maintenance.cycle()
        self.assertTrue((root / "cycle.txt").exists())
        self.assertIsNone(self.queue.lease_next("filesystem", "worker:test", orchestrated_only=True))
        _, awaiting = self._anchored_until_acceptance()
        maintenance.cycle()
        self.assertEqual("awaiting_acceptance", self.orchestrator.snapshot(awaiting["task_id"])["phase"])

    def _anchored_until_acceptance(self):
        """自然语言契约不能由模型或工具验证器静默判定为完成。"""

        root = Path(self.workspace.name).resolve()
        (root / "human.txt").write_text("trusted", encoding="utf-8")
        task = self.task_service.create_task(
            goal="整理并由用户确认", idempotency_key="human-task",
            correlation_id="test", actor_id="local-ui:test",
        ).task
        self.anchor_service.revise(
            task.task_id, expected_version=0,
            frame={
                "current_understanding": "把文件移入归档目录",
                "entities": [], "confirmed_decisions": [],
                "hard_constraints": ["禁止覆盖", "必须回滚"],
                "soft_preferences": [], "prohibitions": [],
                "open_questions": [], "source_refs": [],
            },
            contract={
                "acceptance_conditions": ["用户确认归档位置符合业务预期"],
                "expected_outputs": ["archive/human.txt"],
                "completion_definition": "机器验证通过且用户完成业务验收",
            }, idempotency_key="human-anchor", actor_id="local-ui:test",
            correlation_id="test",
        )
        result = self.orchestrator.start_for_task(
            task.task_id, expected_version=task.version,
            template_id="file.organize", intent={
                "root_path": str(root), "moves": [
                    {"source": "human.txt", "destination": "archive/human.txt"}
                ],
            }, max_runtime_seconds=300, idempotency_key="human-plan",
            correlation_id="test", actor_id="local-ui:test",
        )
        self._run_one_worker_job(result["task_id"])
        self.orchestrator.advance(result["task_id"], correlation_id="test", actor_id="local-ui:test")
        self.orchestrator.approve(
            result["task_id"], reason="确认", idempotency_key="human-approval",
            correlation_id="test", actor_id="local-ui:test",
        )
        self._run_one_worker_job(result["task_id"])
        # 模拟直接 HTTP 验证入口使用默认 finalize_task=True，仍必须停在验收门。
        final_tool = self.task_store.list_tool_calls(result["task_id"])[-1]
        self.verifier.verify_tool_call(final_tool.tool_call_id, correlation_id="direct-verify")
        self.assertEqual(TaskStatus.VERIFYING, self.task_store.get_task(result["task_id"]).status)
        awaiting = self.orchestrator.advance(
            result["task_id"], correlation_id="test", actor_id="local-ui:test"
        )
        self.assertEqual("awaiting_acceptance", awaiting["phase"])
        self.assertEqual(TaskStatus.VERIFYING, self.task_store.get_task(result["task_id"]).status)
        return result, awaiting

    def test_anchored_task_waits_for_explicit_result_acceptance(self):
        result, awaiting = self._anchored_until_acceptance()
        completed = self.orchestrator.accept(
            result["task_id"], expected_task_version=awaiting["task_version"],
            idempotency_key="human-result-acceptance", correlation_id="test",
            actor_id="local-ui:test",
        )
        self.assertEqual("completed", completed["phase"])
        self.assertEqual("human", completed["acceptance"]["confirmation_source"])

    def test_acceptance_retry_checks_original_request_and_actor(self):
        from infrastructure.task_event_store import IdempotencyConflict
        result, awaiting = self._anchored_until_acceptance()
        request = dict(expected_task_version=awaiting["task_version"],
                       idempotency_key="accept-retry", correlation_id="first",
                       actor_id="local-ui:test")
        original = self.orchestrator.accept(result["task_id"], **request)
        # 网络重试允许新的追踪 ID，但不能追加成功事件或增加任务版本。
        replay = self.orchestrator.accept(result["task_id"], **{
            **request, "correlation_id": "retry"})
        self.assertEqual(original["task_version"], replay["task_version"])
        self.assertEqual(original["acceptance"]["acceptance_id"],
                         replay["acceptance"]["acceptance_id"])
        for changed in ({"idempotency_key": "different"},
                        {"expected_task_version": awaiting["task_version"] + 1},
                        {"actor_id": "local-ui:other"}):
            with self.subTest(changed=changed), self.assertRaises(IdempotencyConflict):
                self.orchestrator.accept(result["task_id"], **{**request, **changed})

    def test_evidence_deleted_between_check_and_commit_rejects_acceptance(self):
        from unittest.mock import patch
        from sqlalchemy import update
        from infrastructure.task_kernel_schema import task_payloads
        from infrastructure.task_event_store import TaskStoreError
        result, awaiting = self._anchored_until_acceptance()
        store = self.orchestrator.acceptance.store
        original = store.complete
        def delete_before_commit(*args, **kwargs):
            ref = kwargs["final_verification"].evidence_refs[0]
            with self.task_store.engine.begin() as connection:
                connection.execute(update(task_payloads).where(task_payloads.c.payload_ref == ref).values(content=None, status="deleted"))
            return original(*args, **kwargs)
        with patch.object(store, "complete", side_effect=delete_before_commit), self.assertRaises(TaskStoreError):
            self.orchestrator.accept(result["task_id"], expected_task_version=awaiting["task_version"],
                idempotency_key="deleted-evidence", correlation_id="test", actor_id="local-ui:test")
        self.assertIsNone(store.get(result["task_id"]))
        self.assertEqual(TaskStatus.VERIFYING, self.task_store.get_task(result["task_id"]).status)

    def test_anchor_changes_between_check_and_commit_reject_acceptance(self):
        from unittest.mock import patch
        from dataclasses import asdict
        import json
        from infrastructure.task_event_store import TaskStoreError
        result, awaiting = self._anchored_until_acceptance()
        store = self.orchestrator.acceptance.store
        original = store.complete
        def revise_before_commit(*args, **kwargs):
            anchor = self.anchor_service.current(result["task_id"])
            self.anchor_service.revise(result["task_id"], expected_version=anchor.version,
                frame=json.loads(json.dumps(asdict(anchor.frame))), contract=asdict(anchor.contract) | {"acceptance_conditions": ["新要求"], "expected_outputs": []},
                idempotency_key="race-anchor", actor_id="local-ui:test", correlation_id="test")
            return original(*args, **kwargs)
        with patch.object(store, "complete", side_effect=revise_before_commit), self.assertRaises(TaskStoreError):
            self.orchestrator.accept(result["task_id"], expected_task_version=awaiting["task_version"],
                idempotency_key="changed-anchor", correlation_id="test", actor_id="local-ui:test")
        self.assertIsNone(store.get(result["task_id"]))

    def test_expired_lease_after_task_timeout_does_not_revive_task(self):
        task, arguments = self._start_current_task()
        self.orchestrator.start_for_task(task.task_id, **arguments)
        leased = self.queue.lease_next("filesystem", "worker:test", lease_seconds=30)
        current = self.task_store.get_task(task.task_id)
        self.task_service.execute_command(task.task_id, "timeout", expected_version=current.version,
            idempotency_key="inflight-timeout", correlation_id="test", actor_id="system:test")
        recovered = self.queue_store.recover_expired(now=leased.job.lease_expires_at + timedelta(seconds=1))
        self.assertEqual(1, len(recovered))
        self.assertEqual("failed", recovered[0].job.status.value)
        self.assertEqual(TaskStatus.TIMED_OUT, self.task_store.get_task(task.task_id).status)
        self.assertIsNone(self.queue.lease_next("filesystem", "worker:next"))
        self.assertTrue(self.task_store.verify_chain(task.task_id).valid)

    def test_deadline_is_persisted_and_expired_job_does_not_block_queue(self) -> None:
        """到期任务进入终态，遗留队列项不能饿死后续任务。"""

        from sqlalchemy import update
        from infrastructure.task_kernel_schema import orchestration_specs

        first = self.orchestrator.start(
            goal="会超时", template_id="file.organize",
            intent={"root_path": self.workspace.name, "moves": [
                {"source": "missing.txt", "destination": "archive/missing.txt"}
            ]}, max_runtime_seconds=300, idempotency_key="timeout-first",
            correlation_id="test", actor_id="local-ui:test",
        )
        deadline = utc_now() - timedelta(seconds=1)
        with self.task_store.engine.begin() as connection:
            connection.execute(update(orchestration_specs).where(
                orchestration_specs.c.task_id == first["task_id"]
            ).values(
                created_at=deadline - timedelta(minutes=5), deadline_at=deadline,
            ))
        from runtime.task_maintenance import TaskMaintenance
        # 无需用户刷新或推进；扫描之前队列本身也拒绝发放到期工作。
        self.assertIsNone(self.queue.lease_next("filesystem", "worker:test"))
        maintenance = TaskMaintenance(self.task_service, self.queue)
        self.assertEqual(1, maintenance.tick())
        self.assertEqual(0, maintenance.tick())
        expired = self.orchestrator.snapshot(first["task_id"])
        self.assertEqual("timed_out", expired["phase"])
        self.assertEqual(TaskStatus.TIMED_OUT, self.task_store.get_task(first["task_id"]).status)

        second_root = Path(self.workspace.name) / "second"
        second_root.mkdir()
        (second_root / "next.txt").write_text("next", encoding="utf-8")
        second = self.orchestrator.start(
            goal="后续任务", template_id="file.organize",
            intent={"root_path": str(second_root.resolve()), "moves": [
                {"source": "next.txt", "destination": "archive/next.txt"}
            ]}, max_runtime_seconds=300, idempotency_key="timeout-second",
            correlation_id="test", actor_id="local-ui:test",
        )
        leased = self.queue.lease_next("filesystem", "worker:next", lease_seconds=30)
        self.assertIsNotNone(leased)
        self.assertEqual(second["task_id"], leased.job.task_id)

    def test_historical_acceptance_exposes_deleted_evidence(self):
        from sqlalchemy import update
        from infrastructure.task_kernel_schema import task_payloads
        result, awaiting = self._anchored_until_acceptance()
        completed = self.orchestrator.accept(result["task_id"],
            expected_task_version=awaiting["task_version"], idempotency_key="evidence-display",
            correlation_id="test", actor_id="local-ui:test")
        ref = completed["acceptance"]["checks"][0]["evidence_refs"][0]
        with self.task_store.engine.begin() as connection:
            connection.execute(update(task_payloads).where(task_payloads.c.payload_ref == ref).values(content=None, status="deleted"))
        evidence = self.orchestrator.evidence(result["task_id"])
        self.assertEqual("passed", evidence["status"])
        self.assertFalse(evidence["evidence_available"])
        self.assertEqual(1, evidence["unavailable_evidence_count"])
        self.assertTrue(evidence["limitations"])

    def test_file_plan_advances_to_exact_approval_then_real_queue(self) -> None:
        root = Path(self.workspace.name).resolve()
        (root / "report.txt").write_text("trusted", encoding="utf-8")
        started = self.orchestrator.start(
            goal="整理报告", template_id="file.organize",
            intent={"root_path": str(root), "moves": [
                {"source": "report.txt", "destination": "archive/report.txt"}
            ]},
            max_runtime_seconds=300, idempotency_key="orchestration-start-1",
            correlation_id="orchestration-test", actor_id="local-ui:test",
        )
        self.assertEqual("queued", started["phase"])
        self.assertEqual(2, len(started["steps"]))
        self.assertEqual(0, started["budget"]["max_replans"])
        replayed_start = self.orchestrator.start(
            goal="整理报告", template_id="file.organize",
            intent={"root_path": str(root), "moves": [
                {"source": "report.txt", "destination": "archive/report.txt"}
            ]},
            max_runtime_seconds=300, idempotency_key="orchestration-start-1",
            correlation_id="orchestration-retry", actor_id="local-ui:test",
        )
        self.assertEqual(started["task_id"], replayed_start["task_id"])

        self._run_one_worker_job(started["task_id"])
        awaiting = self.orchestrator.advance(
            started["task_id"], correlation_id="after-preflight", actor_id="local-ui:test"
        )
        self.assertEqual("awaiting_approval", awaiting["phase"])
        self.assertEqual([f"directory:{root}"], awaiting["pending_approval"]["resource_scope"])
        self.assertEqual(64, len(awaiting["pending_approval"]["parameter_hash"]))
        # 预演只读取文件；真实审批前不能移动源文件。
        self.assertTrue((root / "report.txt").exists())

        approved = self.orchestrator.approve(
            started["task_id"], reason="确认按预演清单整理",
            idempotency_key="orchestration-approve-1",
            correlation_id="approve-real", actor_id="local-ui:test",
        )
        self.assertEqual("queued", approved["phase"])
        self.assertEqual(2, len(approved["jobs"]))
        self.assertNotIn("authorization_nonce", str(approved))
        replayed_approval = self.orchestrator.approve(
            started["task_id"], reason="确认按预演清单整理",
            idempotency_key="orchestration-approve-1",
            correlation_id="approve-retry", actor_id="local-ui:test",
        )
        self.assertEqual(approved["jobs"], replayed_approval["jobs"])
        self.assertTrue(self.task_store.verify_chain(started["task_id"]).valid)

    def _start_current_task(self):
        """模拟先在工作台创建任务，再为同一任务生成计划。"""
        task = self.task_service.create_task(
            goal="保留工作台原始目标", idempotency_key="current-task",
            correlation_id="test", actor_id="local-ui:test",
        ).task
        root = Path(self.workspace.name).resolve()
        (root / "report.txt").write_text("trusted", encoding="utf-8")
        arguments = dict(
            expected_version=task.version, template_id="file.organize",
            intent={"root_path": str(root), "moves": [
                {"source": "report.txt", "destination": "archive/report.txt"}
            ]}, max_runtime_seconds=300, idempotency_key="current-plan",
            correlation_id="test", actor_id="local-ui:test",
        )
        return task, arguments

    def test_current_task_identity_and_retry(self) -> None:
        task, arguments = self._start_current_task()
        first = self.orchestrator.start_for_task(task.task_id, **arguments)
        retry = self.orchestrator.start_for_task(task.task_id, **arguments)
        self.assertEqual(task.task_id, first["task_id"])
        self.assertEqual(first["jobs"], retry["jobs"])
        self.assertEqual(1, len(self.task_service.list_tasks()))
        self.assertEqual(2, len(self.task_service.list_steps(task.task_id)))
        self.assertEqual(task.goal_payload_ref, self.task_service.get_task(task.task_id).goal_payload_ref)

    def test_current_task_http_entry_validates_version(self) -> None:
        """验证 HTTP 模型及错误映射，不仅测试服务直接调用。"""
        # 旧模块测试会向 sys.modules 注入 FastAPI 替身；HTTP 契约在独立解释器中验证。
        if os.environ.get("ORCHESTRATION_HTTP_TEST_CHILD") != "1":
            import subprocess
            import sys
            result = subprocess.run(
                [sys.executable, "-m", "unittest",
                 "tests.test_trusted_orchestrator.TrustedTaskOrchestratorTests.test_current_task_http_entry_validates_version"],
                cwd=Path(__file__).resolve().parents[1],
                env={**os.environ, "ORCHESTRATION_HTTP_TEST_CHILD": "1"},
                capture_output=True, text=True, errors="replace", timeout=60,
            )
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            return
        from fastapi import FastAPI
        import asyncio
        import json
        from types import SimpleNamespace
        from api.v2.orchestrations import create_orchestration_router
        app = FastAPI()
        app.include_router(create_orchestration_router(service_provider=lambda: self.orchestrator))
        task, arguments = self._start_current_task()
        body = {key: arguments[key] for key in (
            "expected_version", "template_id", "intent", "max_runtime_seconds"
        )}
        headers = {"Idempotency-Key": "http-plan-test", "X-Local-Control-Session": "test-session-only"}
        async def post(payload):
            # 直接走完整 ASGI 路由/请求模型/响应序列化，无须安装 httpx。
            output = []
            async def receive():
                return {"type": "http.request", "body": json.dumps(payload).encode(), "more_body": False}
            async def send(event):
                output.append(event)
            await app({
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "POST", "scheme": "http", "server": ("test", 80),
                "client": ("127.0.0.1", 1234), "root_path": "", "query_string": b"",
                "path": f"/api/v2/tasks/{task.task_id}/orchestration",
                "headers": [(b"content-type", b"application/json")] + [
                    (key.lower().encode(), value.encode()) for key, value in headers.items()
                ],
            }, receive, send)
            return SimpleNamespace(
                status_code=next(event["status"] for event in output if event["type"] == "http.response.start"),
                payload=json.loads(b"".join(event.get("body", b"") for event in output)),
            )
        stale = asyncio.run(post({**body, "expected_version": 999}))
        self.assertEqual(409, stale.status_code)
        result = asyncio.run(post(body))
        self.assertEqual(200, result.status_code)
        self.assertEqual(task.task_id, result.payload["data"]["task_id"])
        retry = asyncio.run(post(body))
        self.assertEqual(result.payload["data"]["jobs"], retry.payload["data"]["jobs"])

    def test_stale_task_version_creates_no_spec_or_steps(self) -> None:
        task, arguments = self._start_current_task()
        arguments["expected_version"] += 1
        with self.assertRaises(ProjectionVersionConflict):
            self.orchestrator.start_for_task(task.task_id, **arguments)
        self.assertEqual([], self.task_service.list_steps(task.task_id))
        from infrastructure.orchestration_store import OrchestrationNotFoundError
        with self.assertRaises(OrchestrationNotFoundError):
            self.orchestrator.store.get_for_task(task.task_id)

    def test_paused_task_does_not_advance_or_approve(self) -> None:
        task, arguments = self._start_current_task()
        self.orchestrator.start_for_task(task.task_id, **arguments)
        current = self.task_service.get_task(task.task_id)
        self.task_service.execute_command(
            task.task_id, "pause", expected_version=current.version,
            idempotency_key="pause-test", correlation_id="test", actor_id="local-ui:test",
        )
        before = self.task_service.get_task(task.task_id)
        result = self.orchestrator.advance(task.task_id, correlation_id="test", actor_id="local-ui:test")
        self.assertEqual("paused", result["phase"])
        self.assertEqual(before, self.task_service.get_task(task.task_id))
        with self.assertRaises(ValueError):
            self.orchestrator.approve(task.task_id, reason="不能绕过暂停", idempotency_key="bad-approve",
                                      correlation_id="test", actor_id="local-ui:test")

    def test_unknown_template_is_rejected_before_task_creation(self) -> None:
        with self.assertRaises(ValueError):
            self.orchestrator.start(
                goal="任意执行", template_id="shell.execute", intent={"command": "whoami"},
                max_runtime_seconds=60, idempotency_key="orchestration-reject-1",
                correlation_id="reject", actor_id="local-ui:test",
            )
        self.assertEqual([], self.task_service.list_tasks())

    def _anchor(self, task_id: str, *, expected_version: int = 0,
                constraints: list[str] | None = None, key: str = "anchor-v1"):
        """用最小合法 TaskFrame/TaskContract 建立可追溯契约。"""

        return self.anchor_service.revise(
            task_id,
            expected_version=expected_version,
            frame={
                "current_understanding": "在指定根目录内整理文件",
                "entities": [], "confirmed_decisions": [],
                "hard_constraints": constraints or [], "soft_preferences": [],
                "prohibitions": [], "open_questions": [], "source_refs": ["user"],
            },
            contract={
                "acceptance_conditions": ["目标文件到达指定位置"],
                "expected_outputs": ["Evidence Package"],
                "completion_definition": "移动完成且通过验证",
            },
            idempotency_key=key, actor_id="local-ui:test", correlation_id="anchor-test",
        )

    def test_plan_binds_confirmed_anchor_and_policy_hash(self) -> None:
        task, arguments = self._start_current_task()
        anchor = self._anchor(task.task_id, constraints=["overwrite=false", "rollback=true"])
        result = self.orchestrator.start_for_task(task.task_id, **arguments)
        binding = result["contract_binding"]
        self.assertEqual("anchor", binding["mode"])
        self.assertEqual(anchor.version, binding["anchor_version"])
        self.assertEqual(anchor.payload_hash, binding["anchor_hash"])
        self.assertEqual("trusted-tools-v1", binding["policy_version"])
        self.assertEqual(64, len(binding["rules_hash"]))
        self.assertTrue(binding["valid"])

    def test_revised_anchor_invalidates_old_plan_before_approval(self) -> None:
        task, arguments = self._start_current_task()
        self._anchor(task.task_id)
        started = self.orchestrator.start_for_task(task.task_id, **arguments)
        self._run_one_worker_job(started["task_id"])
        awaiting = self.orchestrator.advance(
            task.task_id, correlation_id="preflight", actor_id="local-ui:test"
        )
        self.assertEqual("awaiting_approval", awaiting["phase"])
        self._anchor(task.task_id, expected_version=1, key="anchor-v2")
        stale = self.orchestrator.advance(
            task.task_id, correlation_id="stale", actor_id="local-ui:test"
        )
        self.assertEqual("stale_contract", stale["phase"])
        self.assertEqual("rebuild_plan_for_contract_change", stale["next_action"])
        with self.assertRaises(ValueError):
            self.orchestrator.approve(
                task.task_id, reason="不应继续", idempotency_key="stale-approval",
                correlation_id="stale", actor_id="local-ui:test",
            )

    def test_unsupported_hard_constraint_creates_no_spec_or_plan(self) -> None:
        task, arguments = self._start_current_task()
        self._anchor(task.task_id, constraints=["必须把文件整理得更漂亮"])
        with self.assertRaisesRegex(ValueError, "请先澄清"):
            self.orchestrator.start_for_task(task.task_id, **arguments)
        self.assertEqual([], self.task_service.list_steps(task.task_id))
        from infrastructure.orchestration_store import OrchestrationNotFoundError
        with self.assertRaises(OrchestrationNotFoundError):
            self.orchestrator.store.get_for_task(task.task_id)

    def test_user_can_deny_exact_approval_and_retry_safely(self) -> None:
        task, arguments = self._start_current_task()
        started = self.orchestrator.start_for_task(task.task_id, **arguments)
        self._run_one_worker_job(started["task_id"])
        awaiting = self.orchestrator.advance(
            task.task_id, correlation_id="preflight", actor_id="local-ui:test"
        )
        self.assertEqual("awaiting_approval", awaiting["phase"])
        denied = self.orchestrator.deny(
            task.task_id, reason="用户取消", idempotency_key="deny-execution",
            correlation_id="deny", actor_id="local-ui:test",
        )
        self.assertEqual("cancelled", denied["phase"])
        self.assertEqual("cancelled", denied["task_status"])
        replay = self.orchestrator.deny(
            task.task_id, reason="用户取消", idempotency_key="deny-execution",
            correlation_id="deny-retry", actor_id="local-ui:test",
        )
        self.assertEqual(denied["task_version"], replay["task_version"])
        self.assertEqual(denied["jobs"], replay["jobs"])

    def test_retry_repairs_spec_saved_before_plan(self) -> None:
        """模拟在规格提交后崩溃；重试只补齐同一 Task 的同一计划。"""

        from unittest.mock import patch
        task, arguments = self._start_current_task()
        original = self.task_service.create_plan
        with patch.object(self.task_service, "create_plan", side_effect=RuntimeError("crash")):
            with self.assertRaisesRegex(RuntimeError, "crash"):
                self.orchestrator.start_for_task(task.task_id, **arguments)
        self.assertEqual([], self.task_service.list_steps(task.task_id))
        with patch.object(self.task_service, "create_plan", wraps=original):
            repaired = self.orchestrator.start_for_task(task.task_id, **arguments)
        self.assertEqual(task.task_id, repaired["task_id"])
        self.assertEqual(2, len(self.task_service.list_steps(task.task_id)))
        self.assertEqual(1, len(self.task_service.list_tasks()))


if __name__ == "__main__":
    unittest.main()
