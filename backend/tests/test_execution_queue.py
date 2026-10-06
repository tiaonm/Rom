"""持久化 Worker 队列的真实 SQLite 测试。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

RUNTIME_SMOKE_ENABLED = os.environ.get("ASTRACORE_RUNTIME_SMOKE") == "1"

if RUNTIME_SMOKE_ENABLED:
    from domain.execution_queue import ExecutionJobStatus
    from domain.task_kernel import RiskLevel, StepStatus, TaskStatus, ToolCallStatus
    from infrastructure.execution_queue_store import ExecutionQueueStore
    from infrastructure.migrations import upgrade_database
    from infrastructure.process_launch_journal_store import ProcessLaunchJournalStore
    from infrastructure.task_event_store import TaskEventStore
    from services.execution_queue_service import ExecutionQueueService
    from services.task_application_service import (
        PlanStepInput,
        TaskApplicationService,
        ToolCallProposalInput,
    )


@unittest.skipUnless(RUNTIME_SMOKE_ENABLED, "set ASTRACORE_RUNTIME_SMOKE=1 to run queue tests")
class ExecutionQueueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = tempfile.TemporaryDirectory()
        database = Path(self.workspace.name) / "queue.db"
        self.database_url = f"sqlite:///{database.as_posix()}"
        upgrade_database(self.database_url)
        self.task_store = TaskEventStore(self.database_url)
        self.tasks = TaskApplicationService(self.task_store)
        self.queue_store = ExecutionQueueStore(self.task_store)
        self.queue = ExecutionQueueService(self.queue_store)
        self.process_journal = ProcessLaunchJournalStore(self.queue_store)

    def tearDown(self) -> None:
        self.task_store.close()
        self.workspace.cleanup()

    def authorized_call(self, *, max_attempts: int = 2):
        created = self.tasks.create_task(
            goal="验证持久化 Worker 队列",
            idempotency_key="queue-create-1",
            correlation_id="queue-create",
            actor_id="local-ui:test",
        )
        planned = self.tasks.create_plan(
            created.task.task_id,
            (
                PlanStepInput(
                    kind="application.launch",
                    acceptance_criteria=("进程状态由 Verifier 独立确认",),
                    max_attempts=max_attempts,
                ),
            ),
            expected_version=1,
            idempotency_key="queue-plan-1",
            correlation_id="queue-plan",
            actor_id="local-ui:test",
        )
        ready = self.tasks.transition_step(
            created.task.task_id,
            planned.steps[0].step_id,
            "ready",
            expected_task_version=2,
            expected_step_version=1,
            idempotency_key="queue-ready-1",
            correlation_id="queue-ready",
            actor_id="local-ui:test",
        )
        proposed = self.tasks.propose_tool_call(
            created.task.task_id,
            ToolCallProposalInput(
                step_id=ready.step.step_id,
                tool_id="application.launch",
                tool_version="1",
                input_schema_version=1,
                input_payload={"application_id": "example.app"},
                resource_scope=("application:example.app",),
                risk_level=RiskLevel.LOW,
                dry_run=True,
                timeout_seconds=30,
                worker_profile="process",
            ),
            expected_task_version=2,
            expected_step_version=2,
            idempotency_key="queue-propose-1",
            correlation_id="queue-propose",
            actor_id="local-ui:test",
        )
        return created.task.task_id, ready.step, proposed.tool_call

    def test_expired_lease_requeues_then_completion_waits_for_verifier(self):
        """崩溃租约可恢复；Worker 完成后只能进入 VERIFYING。"""

        task_id, step, tool = self.authorized_call(max_attempts=2)
        enqueued = self.queue.enqueue(
            tool.tool_call_id,
            expected_task_version=2,
            expected_step_version=2,
            expected_tool_call_version=1,
            idempotency_key="queue-enqueue-1",
            correlation_id="queue-enqueue",
            actor_id="local-ui:test",
        )
        # 托管进程不领取没有 orchestration spec 的历史独立队列。
        self.assertIsNone(self.queue.lease_next("process", "managed:test:process", orchestrated_only=True))
        replay = self.queue.enqueue(
            tool.tool_call_id,
            expected_task_version=2,
            expected_step_version=2,
            expected_tool_call_version=1,
            idempotency_key="queue-enqueue-1",
            correlation_id="queue-enqueue-retry",
            actor_id="local-ui:test",
        )
        self.assertTrue(replay.replayed)
        self.assertEqual(enqueued.job.job_id, replay.job.job_id)

        first_lease_time = enqueued.job.available_at + timedelta(seconds=1)
        leased = self.queue_store.lease_next(
            "process", "worker:test", lease_seconds=10, now=first_lease_time
        )
        self.assertEqual(ExecutionJobStatus.LEASED, leased.job.status)
        self.assertEqual(StepStatus.RUNNING, leased.step.status)
        self.assertEqual(ToolCallStatus.RUNNING, leased.tool_call.status)
        self.assertEqual(TaskStatus.RUNNING, leased.task.status)

        heartbeat = self.queue_store.heartbeat(
            leased.job.job_id,
            "worker:test",
            leased.lease_token,
            extend_seconds=10,
            now=first_lease_time + timedelta(seconds=2),
        )
        recovered = self.queue_store.recover_expired(
            now=heartbeat.job.lease_expires_at + timedelta(seconds=1)
        )
        self.assertEqual(1, len(recovered))
        self.assertEqual(ExecutionJobStatus.QUEUED, recovered[0].job.status)
        self.assertEqual(StepStatus.READY, recovered[0].step.status)
        self.assertEqual(ToolCallStatus.AUTHORIZED, recovered[0].tool_call.status)

        second_lease_time = recovered[0].job.available_at + timedelta(seconds=1)
        leased_again = self.queue_store.lease_next(
            "process", "worker:test", lease_seconds=10, now=second_lease_time
        )
        completed = self.queue_store.settle(
            leased_again.job.job_id,
            "worker:test",
            leased_again.lease_token,
            succeeded=True,
            output_payload=b'{"dry_run":true,"executed":false}',
            now=second_lease_time + timedelta(seconds=1),
        )
        self.assertEqual(ExecutionJobStatus.COMPLETED, completed.job.status)
        self.assertEqual(StepStatus.VERIFYING, completed.step.status)
        self.assertEqual(ToolCallStatus.SUCCEEDED, completed.tool_call.status)
        self.assertEqual(TaskStatus.VERIFYING, completed.task.status)
        output = self.task_store.read_payload(completed.tool_call.output_payload_ref)
        self.assertIn(b'"dry_run":true', output.content)
        self.assertTrue(self.task_store.verify_chain(task_id).valid)

        self.task_store.close()
        self.task_store = TaskEventStore(self.database_url)
        self.queue_store = ExecutionQueueStore(self.task_store)
        self.assertEqual(
            ExecutionJobStatus.COMPLETED,
            self.queue_store.get_job(enqueued.job.job_id).status,
        )

    def test_exhausted_lease_failure_terminates_task(self):
        """没有剩余尝试次数时，过期租约形成明确失败终态。"""

        task_id, step, tool = self.authorized_call(max_attempts=1)
        enqueued = self.queue.enqueue(
            tool.tool_call_id,
            expected_task_version=2,
            expected_step_version=2,
            expected_tool_call_version=1,
            idempotency_key="queue-enqueue-final-1",
            correlation_id="queue-enqueue-final",
            actor_id="local-ui:test",
        )
        lease_time = enqueued.job.available_at + timedelta(seconds=1)
        leased = self.queue_store.lease_next(
            "process", "worker:test", lease_seconds=10, now=lease_time
        )
        recovered = self.queue_store.recover_expired(
            now=leased.job.lease_expires_at + timedelta(seconds=1)
        )[0]
        self.assertEqual(ExecutionJobStatus.FAILED, recovered.job.status)
        self.assertEqual(StepStatus.FAILED, recovered.step.status)
        self.assertEqual(ToolCallStatus.FAILED, recovered.tool_call.status)
        self.assertEqual(TaskStatus.FAILED, recovered.task.status)
        self.assertTrue(self.task_store.verify_chain(task_id).valid)

    def test_process_launch_journal_persists_identity_and_event_chain(self):
        """prepared/started 跨数据库连接保留，且每次推进都进入任务事件链。"""

        task_id, _, tool = self.authorized_call(max_attempts=2)
        enqueued = self.queue.enqueue(
            tool.tool_call_id,
            expected_task_version=2,
            expected_step_version=2,
            expected_tool_call_version=1,
            idempotency_key="queue-process-enqueue-1",
            correlation_id="queue-process-enqueue",
            actor_id="local-ui:test",
        )
        leased = self.queue_store.lease_next(
            "process",
            "worker:process-test",
            lease_seconds=30,
            now=enqueued.job.available_at + timedelta(seconds=1),
        )
        prepared = self.process_journal.prepare(
            leased.job.job_id,
            "worker:process-test",
            leased.lease_token,
            application_id="example.app",
            executable_path_hash="a" * 64,
            executable_sha256="b" * 64,
            arguments_hash="c" * 64,
            baseline_pids=(11, 22),
        )
        started = self.process_journal.transition(
            leased.job.job_id,
            "worker:process-test",
            leased.lease_token,
            target="started",
            pid=12345,
            process_create_time="1720000000.125",
        )
        self.assertEqual("started", started.status)
        self.assertEqual(12345, started.pid)
        self.assertEqual((11, 22), prepared.baseline_pids)
        self.assertTrue(self.task_store.verify_chain(task_id).valid)

        recovered = ProcessLaunchJournalStore(self.queue_store).get_for_tool_call(
            tool.tool_call_id
        )
        self.assertIsNotNone(recovered)
        self.assertEqual("started", recovered.status)
        self.assertEqual("1720000000.125", recovered.process_create_time)


if __name__ == "__main__":
    unittest.main()
