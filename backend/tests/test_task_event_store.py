"""最小可信任务内核的真实 SQLite 持久化测试。

该测试需要 SQLAlchemy/Alembic，因此通过 ``ASTRACORE_RUNTIME_SMOKE``
显式开启；普通源码契约检查无需安装运行时依赖。
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

RUNTIME_SMOKE_ENABLED = os.environ.get("ASTRACORE_RUNTIME_SMOKE") == "1"

if RUNTIME_SMOKE_ENABLED:
    # 延迟导入保证轻量 CI 在没有运行时依赖时仍可发现并跳过本测试。
    from sqlalchemy import text
    from sqlalchemy.exc import DatabaseError

    from domain.task_kernel import (
        ApprovalDecision,
        RiskLevel,
        StepStatus,
        Task,
        TaskStatus,
        ToolCallStatus,
        transition_task,
    )
    from infrastructure.migrations import upgrade_database
    from infrastructure.task_event_store import (
        IdempotencyConflict,
        ProjectionVersionConflict,
        TaskEventStore,
    )
    from services.task_application_service import (
        PlanStepInput,
        TaskApplicationService,
        ToolCallProposalInput,
    )


NOW = datetime(2026, 8, 31, 12, 0, tzinfo=timezone.utc)


@unittest.skipUnless(RUNTIME_SMOKE_ENABLED, "set ASTRACORE_RUNTIME_SMOKE=1 to run persistence tests")
class TaskEventStoreTests(unittest.TestCase):
    """每个用例使用独立迁移数据库，避免测试共享状态。"""

    def setUp(self) -> None:
        self.workspace = tempfile.TemporaryDirectory()
        self.database_path = Path(self.workspace.name) / "task-kernel.db"
        self.database_url = f"sqlite:///{self.database_path.as_posix()}"
        upgrade_database(self.database_url)
        self.store = TaskEventStore(self.database_url)

    def tearDown(self) -> None:
        # Windows 删除 SQLite 文件前必须先释放 SQLAlchemy 连接池。
        self.store.close()
        self.workspace.cleanup()

    def create_task(self, *, key: str = "create-1", request_hash: str = "request:create"):
        task = Task(
            task_id="task-1",
            goal_payload_ref="payload:goal-1",
            created_at=NOW,
            updated_at=NOW,
        )
        return self.store.create_task(
            task,
            "整理下载目录".encode("utf-8"),
            actor_type="user",
            actor_id="local-ui:user",
            correlation_id="corr-1",
            idempotency_key=key,
            request_hash=request_hash,
        )

    def test_migration_creates_expected_tables_and_append_only_triggers(self):
        """迁移必须创建任务、计划、工具和审批投影以及防篡改触发器。"""

        with closing(sqlite3.connect(self.database_path)) as connection:
            objects = set(connection.execute(
                "SELECT type, name FROM sqlite_master "
                "WHERE name LIKE 'task_%' OR name IN "
                "('idempotency_records', 'steps', 'tool_calls', 'approvals', 'execution_jobs', "
                "'verification_results', 'file_operation_journal', 'process_launch_journal', "
                "'task_anchors', 'memory_entries', 'memory_candidates', 'context_packages', 'memory_usage')"
            ))
        self.assertIn(("table", "tasks"), objects)
        self.assertIn(("table", "task_events"), objects)
        self.assertIn(("table", "task_payloads"), objects)
        self.assertIn(("table", "idempotency_records"), objects)
        self.assertIn(("table", "steps"), objects)
        self.assertIn(("table", "tool_calls"), objects)
        self.assertIn(("table", "approvals"), objects)
        self.assertIn(("table", "execution_jobs"), objects)
        self.assertIn(("table", "verification_results"), objects)
        self.assertIn(("table", "file_operation_journal"), objects)
        self.assertIn(("table", "process_launch_journal"), objects)
        self.assertIn(("table", "task_anchors"), objects)
        self.assertIn(("table", "memory_entries"), objects)
        self.assertIn(("table", "memory_candidates"), objects)
        self.assertIn(("table", "context_packages"), objects)
        self.assertIn(("table", "memory_usage"), objects)
        self.assertIn(("trigger", "task_events_no_update"), objects)
        self.assertIn(("trigger", "task_events_no_delete"), objects)

    def test_creation_is_idempotent_and_key_is_bound_to_request_hash(self):
        """相同请求只产生一个事件，同键异参必须报冲突。"""

        first = self.create_task()
        replay = self.create_task()
        self.assertFalse(first.replayed)
        self.assertTrue(replay.replayed)
        self.assertEqual(first.event.event.event_id, replay.event.event.event_id)
        self.assertEqual(1, len(self.store.list_events("task-1")))
        with self.assertRaises(IdempotencyConflict):
            self.create_task(request_hash="request:changed")

    def test_old_database_upgrade_preserves_events_and_is_repeatable(self):
        """Upgrade the earliest schema with real data, preserving the immutable envelope."""
        legacy_path = Path(self.workspace.name) / "legacy.db"
        legacy_url = f"sqlite:///{legacy_path.as_posix()}"
        upgrade_database(legacy_url, "0001_task_event_store")
        legacy = TaskEventStore(legacy_url)
        try:
            created = legacy.create_task(
                Task(task_id="legacy-task", goal_payload_ref="legacy-payload", created_at=NOW, updated_at=NOW),
                b"synthetic migration evidence", actor_type="user", actor_id="migration-test",
                correlation_id="migration-test", idempotency_key="legacy-create", request_hash="legacy-request",
            )
            before = legacy.list_events("legacy-task")
        finally:
            legacy.close()
        upgrade_database(legacy_url)
        upgrade_database(legacy_url)
        upgraded = TaskEventStore(legacy_url)
        try:
            self.assertEqual(created.task, upgraded.get_task("legacy-task"))
            self.assertEqual(before, upgraded.list_events("legacy-task"))
        finally:
            upgraded.close()
        with closing(sqlite3.connect(legacy_path)) as connection:
            self.assertEqual([], connection.execute("PRAGMA foreign_key_check").fetchall())
            self.assertEqual(("ok",), connection.execute("PRAGMA integrity_check").fetchone())
            self.assertEqual(("0021_repository_linked_intake",), connection.execute("SELECT version_num FROM alembic_version").fetchone())
            with self.assertRaises(sqlite3.DatabaseError):
                connection.execute("UPDATE task_events SET event_type = 'tampered'")

    def test_transition_uses_optimistic_lock_and_survives_store_restart(self):
        """旧版本写入被拒绝，重新创建存储对象后仍能恢复状态。"""

        created = self.create_task().task
        planning = transition_task(created, TaskStatus.PLANNING, expected_version=1, now=NOW)
        committed = self.store.commit_task(
            planning,
            expected_version=1,
            event_type="task.planning_started",
            actor_type="system",
            actor_id="task-kernel",
            correlation_id="corr-1",
            idempotency_key="planning-1",
            request_hash="request:planning",
        )
        self.assertEqual(2, committed.task.version)
        with self.assertRaises(ProjectionVersionConflict):
            self.store.commit_task(
                planning,
                expected_version=1,
                event_type="task.planning_started",
                actor_type="system",
                actor_id="task-kernel",
                correlation_id="corr-2",
                idempotency_key="planning-stale",
                request_hash="request:stale",
            )

        # 重建 Store 模拟后端进程退出并重新启动，而不是复用内存对象。
        self.store.close()
        self.store = TaskEventStore(self.database_url)
        recovered = self.store.get_task("task-1")
        self.assertEqual(TaskStatus.PLANNING, recovered.status)
        self.assertEqual(2, recovered.version)
        self.assertEqual([1, 2], [item.event.sequence for item in self.store.list_events("task-1")])

    def test_events_cannot_be_updated_or_deleted(self):
        """直接执行 SQL 也不能绕过 append-only 规则。"""

        event_id = self.create_task().event.event.event_id
        with self.assertRaises(DatabaseError):
            with self.store.engine.begin() as connection:
                connection.execute(
                    text("UPDATE task_events SET event_type='tampered' WHERE event_id=:event_id"),
                    {"event_id": event_id},
                )
        with self.assertRaises(DatabaseError):
            with self.store.engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM task_events WHERE event_id=:event_id"),
                    {"event_id": event_id},
                )

    def test_payload_can_be_deleted_without_rewriting_audit_history(self):
        """删除用户内容后保留原事件及新增的删除墓碑。"""

        self.create_task()
        before = self.store.list_events("task-1")[0]
        deleted = self.store.delete_payload(
            "task-1",
            "payload:goal-1",
            expected_version=1,
            actor_type="user",
            actor_id="local-ui:user",
            correlation_id="corr-delete",
            idempotency_key="delete-1",
            request_hash="request:delete",
        )
        payload = self.store.read_payload("payload:goal-1")
        events = self.store.list_events("task-1")
        self.assertIsNone(payload.content)
        self.assertEqual("deleted", payload.status)
        self.assertIsNotNone(payload.deleted_at)
        self.assertEqual(before, events[0])
        self.assertEqual("task.payload_deleted", deleted.event.event.event_type)
        self.assertEqual(2, len(events))
        self.assertTrue(self.store.verify_chain("task-1").valid)

    def create_two_event_chain(self):
        created = self.create_task().task
        planning = transition_task(created, TaskStatus.PLANNING, expected_version=1, now=NOW)
        self.store.commit_task(
            planning,
            expected_version=1,
            event_type="task.planning_started",
            actor_type="system",
            actor_id="task-kernel",
            correlation_id="corr-1",
            idempotency_key="planning-1",
            request_hash="request:planning",
        )

    def test_hash_chain_covers_every_event_envelope(self):
        """多个事件的 previous_hash 必须形成连续且可验证的链。"""
        self.create_two_event_chain()
        result = self.store.verify_chain("task-1")
        self.assertTrue(result.valid)
        self.assertEqual(2, result.event_count)

    def test_empty_and_missing_chains_are_not_verified(self):
        self.assertFalse(self.store.verify_chain("missing-task").valid)
        self.create_task()
        with closing(sqlite3.connect(self.database_path)) as connection:
            # Corruption fixtures intentionally remove the DB owner's guard.
            connection.execute("PRAGMA foreign_keys=OFF")
            connection.execute("DROP TRIGGER task_events_no_delete")
            connection.execute("DELETE FROM task_events WHERE task_id='task-1'")
            connection.commit()
        result = self.store.verify_chain("task-1")
        self.assertFalse(result.valid)
        self.assertEqual("event chain empty", result.reason)

    def test_rehashed_sequence_gap_is_not_verified(self):
        from dataclasses import replace
        from infrastructure.task_event_store import _event_hash
        event = self.create_task().event.event
        changed = replace(event, sequence=2)
        digest = _event_hash(changed)
        with self.store.engine.begin() as connection:
            connection.execute(text("DROP TRIGGER task_events_no_update"))
            connection.execute(text("UPDATE task_events SET sequence=2, envelope_hash=:hash WHERE task_id='task-1'"), {"hash": digest})
            connection.execute(text("UPDATE tasks SET last_event_sequence=2, last_event_hash=:hash WHERE task_id='task-1'"), {"hash": digest})
        result = self.store.verify_chain("task-1")
        self.assertFalse(result.valid)
        self.assertEqual("event sequence gap", result.reason)

    def test_intact_prefix_cannot_hide_deleted_tail(self):
        self.create_two_event_chain()
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute("PRAGMA foreign_keys=OFF")
            connection.execute("DROP TRIGGER task_events_no_delete")
            connection.execute("DELETE FROM task_events WHERE task_id='task-1' AND sequence=2")
            connection.commit()
        result = self.store.verify_chain("task-1")
        self.assertFalse(result.valid)
        self.assertEqual("projection sequence mismatch", result.reason)

    def test_projection_head_hash_must_match_valid_envelopes(self):
        self.create_task()
        with self.store.engine.begin() as connection:
            connection.execute(text("UPDATE tasks SET last_event_hash=:hash WHERE task_id='task-1'"), {"hash": "0" * 64})
        result = self.store.verify_chain("task-1")
        self.assertFalse(result.valid)
        self.assertEqual("projection head hash mismatch", result.reason)

    def test_application_service_pauses_resumes_and_replays_commands(self):
        """应用服务通过领域状态机暂停/恢复，并能回放已成功命令。"""

        created = self.create_task().task
        planning = transition_task(created, TaskStatus.PLANNING, expected_version=1, now=NOW)
        self.store.commit_task(
            planning,
            expected_version=1,
            event_type="task.planning_started",
            actor_type="system",
            actor_id="task-kernel",
            correlation_id="corr-plan",
            idempotency_key="planning-service-1",
            request_hash="request:planning-service",
        )
        service = TaskApplicationService(self.store)
        paused = service.execute_command(
            "task-1",
            "pause",
            expected_version=2,
            idempotency_key="pause-service-1",
            correlation_id="corr-pause",
            actor_id="local-ui:test",
        )
        self.assertEqual(TaskStatus.PAUSED, paused.task.status)
        replay = service.execute_command(
            "task-1",
            "pause",
            expected_version=2,
            idempotency_key="pause-service-1",
            correlation_id="corr-retry",
            actor_id="local-ui:test",
        )
        self.assertTrue(replay.replayed)
        resumed = service.execute_command(
            "task-1",
            "resume",
            expected_version=3,
            idempotency_key="resume-service-1",
            correlation_id="corr-resume",
            actor_id="local-ui:test",
        )
        self.assertEqual(TaskStatus.RUNNING, resumed.task.status)
        self.assertEqual([1, 2, 3, 4], [item.event.sequence for item in self.store.list_events("task-1")])

    def test_finite_plan_is_persisted_replayed_and_recovered(self):
        """有限计划与 Task.PLANNING 原子提交，并可在重启后恢复。"""

        self.create_task()
        service = TaskApplicationService(self.store)
        plan_inputs = (
            PlanStepInput(
                kind="application.launch",
                acceptance_criteria=("目标应用进程已出现",),
                timeout_seconds=30,
            ),
            PlanStepInput(
                kind="file.organize",
                acceptance_criteria=("所有目标文件已验证",),
                dependency_ordinals=(0,),
                max_attempts=2,
                timeout_seconds=120,
            ),
        )
        planned = service.create_plan(
            "task-1",
            plan_inputs,
            expected_version=1,
            idempotency_key="plan-service-1",
            correlation_id="corr-plan",
            actor_id="local-ui:test",
        )
        self.assertEqual(TaskStatus.PLANNING, planned.commit.task.status)
        self.assertEqual(2, planned.commit.task.version)
        self.assertEqual(planned.steps[0].step_id, planned.commit.task.current_step_id)
        self.assertEqual((planned.steps[0].step_id,), planned.steps[1].dependency_ids)

        replay = service.create_plan(
            "task-1",
            plan_inputs,
            expected_version=1,
            idempotency_key="plan-service-1",
            correlation_id="corr-retry",
            actor_id="local-ui:test",
        )
        self.assertTrue(replay.commit.replayed)
        self.assertEqual(planned.steps, replay.steps)

        self.store.close()
        self.store = TaskEventStore(self.database_url)
        recovered_steps = self.store.list_steps("task-1")
        self.assertEqual(list(planned.steps), recovered_steps)
        self.assertEqual([1, 2], [item.event.sequence for item in self.store.list_events("task-1")])

    def test_plan_rejects_forward_dependency_without_writing_steps(self):
        """依赖只能指向此前步骤，校验失败不能留下部分投影。"""

        self.create_task()
        service = TaskApplicationService(self.store)
        with self.assertRaisesRegex(ValueError, "只能依赖此前步骤"):
            service.create_plan(
                "task-1",
                (
                    PlanStepInput(
                        kind="file.organize",
                        acceptance_criteria=("完成",),
                        dependency_ordinals=(1,),
                    ),
                    PlanStepInput(kind="application.launch", acceptance_criteria=("完成",)),
                ),
                expected_version=1,
                idempotency_key="invalid-plan-1",
                correlation_id="corr-invalid",
                actor_id="local-ui:test",
            )
        self.assertEqual([], self.store.list_steps("task-1"))
        self.assertEqual(1, len(self.store.list_events("task-1")))

    def test_high_risk_tool_call_requires_single_use_persisted_approval(self):
        """高风险调用必须经历提议、用户批准和原子消费，重启后仍可恢复。"""

        self.create_task()
        service = TaskApplicationService(self.store)
        planned = service.create_plan(
            "task-1",
            (PlanStepInput(kind="application.launch", acceptance_criteria=("进程已逐项验证",)),),
            expected_version=1,
            idempotency_key="plan-tool-1",
            correlation_id="corr-plan-tool",
            actor_id="local-ui:test",
        )
        proposal_input = ToolCallProposalInput(
            step_id=planned.steps[0].step_id,
            tool_id="application.launch",
            tool_version="1",
            input_schema_version=1,
            input_payload={"application_id": "example.app", "arguments": ["--safe"]},
            resource_scope=("application:example.app",),
            risk_level=RiskLevel.HIGH,
            dry_run=True,
            timeout_seconds=60,
            worker_profile="process",
        )
        ready = service.transition_step(
            "task-1",
            planned.steps[0].step_id,
            "ready",
            expected_task_version=2,
            expected_step_version=1,
            idempotency_key="step-ready-tool-1",
            correlation_id="corr-step-ready",
            actor_id="local-ui:test",
        )
        self.assertEqual("ready", ready.step.status.value)
        proposed = service.propose_tool_call(
            "task-1",
            proposal_input,
            expected_task_version=2,
            expected_step_version=2,
            idempotency_key="tool-propose-1",
            correlation_id="corr-propose",
            actor_id="local-ui:test",
        )
        self.assertEqual(ToolCallStatus.AWAITING_APPROVAL, proposed.tool_call.status)
        self.assertEqual(ApprovalDecision.PENDING, proposed.approval.decision)
        self.assertEqual(
            proposed.tool_call.parameter_hash,
            proposed.approval.parameter_hash,
        )

        # 相同命令只产生一次提议，且不会重复创建审批票据。
        replayed_proposal = service.propose_tool_call(
            "task-1",
            proposal_input,
            expected_task_version=2,
            expected_step_version=2,
            idempotency_key="tool-propose-1",
            correlation_id="corr-propose-retry",
            actor_id="local-ui:test",
        )
        self.assertTrue(replayed_proposal.replayed)
        self.assertEqual(proposed.tool_call.tool_call_id, replayed_proposal.tool_call.tool_call_id)

        approved = service.decide_approval(
            proposed.approval.approval_id,
            "approve",
            expected_approval_version=1,
            expected_tool_call_version=1,
            expected_step_version=3,
            idempotency_key="approval-approve-1",
            correlation_id="corr-approve",
            actor_id="local-ui:test",
            reason="确认仅启动精确授权的应用",
        )
        self.assertEqual(ApprovalDecision.APPROVED_ONCE, approved.approval.decision)
        self.assertEqual(ToolCallStatus.AWAITING_APPROVAL, approved.tool_call.status)

        authorized = service.authorize_tool_call(
            proposed.tool_call.tool_call_id,
            approval_nonce=approved.approval.nonce,
            expected_tool_call_version=1,
            expected_approval_version=2,
            expected_step_version=3,
            idempotency_key="tool-authorize-1",
            correlation_id="corr-authorize",
            actor_id="local-ui:test",
        )
        self.assertEqual(ApprovalDecision.CONSUMED, authorized.approval.decision)
        self.assertEqual(ToolCallStatus.AUTHORIZED, authorized.tool_call.status)
        replayed_authorization = service.authorize_tool_call(
            proposed.tool_call.tool_call_id,
            approval_nonce=approved.approval.nonce,
            expected_tool_call_version=1,
            expected_approval_version=2,
            expected_step_version=3,
            idempotency_key="tool-authorize-1",
            correlation_id="corr-authorize-retry",
            actor_id="local-ui:test",
        )
        self.assertTrue(replayed_authorization.replayed)

        self.store.close()
        self.store = TaskEventStore(self.database_url)
        recovered_tool = self.store.get_tool_call(proposed.tool_call.tool_call_id)
        recovered_approval = self.store.get_approval(proposed.approval.approval_id)
        self.assertEqual(ToolCallStatus.AUTHORIZED, recovered_tool.status)
        self.assertEqual(ApprovalDecision.CONSUMED, recovered_approval.decision)
        self.assertEqual(6, len(self.store.list_events("task-1")))
        self.assertTrue(self.store.verify_chain("task-1").valid)
        self.assertEqual(StepStatus.READY, self.store.get_step(planned.steps[0].step_id).status)

    def test_denied_approval_cancels_tool_call_without_execution(self):
        """拒绝审批必须同步关闭等待中的 ToolCall，不能留下可执行状态。"""

        self.create_task()
        service = TaskApplicationService(self.store)
        planned = service.create_plan(
            "task-1",
            (PlanStepInput(kind="application.launch", acceptance_criteria=("进程已验证",)),),
            expected_version=1,
            idempotency_key="plan-deny-1",
            correlation_id="corr-plan-deny",
            actor_id="local-ui:test",
        )
        service.transition_step(
            "task-1",
            planned.steps[0].step_id,
            "ready",
            expected_task_version=2,
            expected_step_version=1,
            idempotency_key="step-ready-deny-1",
            correlation_id="corr-ready-deny",
            actor_id="local-ui:test",
        )
        proposed = service.propose_tool_call(
            "task-1",
            ToolCallProposalInput(
                step_id=planned.steps[0].step_id,
                tool_id="application.launch",
                tool_version="1",
                input_schema_version=1,
                input_payload={"application_id": "example.app"},
                resource_scope=("application:example.app",),
                risk_level=RiskLevel.MEDIUM,
                dry_run=True,
                timeout_seconds=30,
                worker_profile="process",
            ),
            expected_task_version=2,
            expected_step_version=2,
            idempotency_key="tool-deny-propose-1",
            correlation_id="corr-deny-propose",
            actor_id="local-ui:test",
        )
        denied = service.decide_approval(
            proposed.approval.approval_id,
            "deny",
            expected_approval_version=1,
            expected_tool_call_version=1,
            expected_step_version=3,
            idempotency_key="approval-deny-1",
            correlation_id="corr-deny",
            actor_id="local-ui:test",
            reason="不允许启动",
        )
        self.assertEqual(ApprovalDecision.DENIED, denied.approval.decision)
        self.assertEqual(ToolCallStatus.CANCELLED, denied.tool_call.status)


if __name__ == "__main__":
    unittest.main()
