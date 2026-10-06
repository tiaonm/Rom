"""最小记忆账本、上下文预算、使用记录与隐私级联测试。"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path


RUNTIME_SMOKE_ENABLED = os.environ.get("ASTRACORE_RUNTIME_SMOKE") == "1"

if RUNTIME_SMOKE_ENABLED:
    from sqlalchemy import update
    from domain.task_kernel import utc_now
    from infrastructure.memory_context_store import MemoryContextStore
    from infrastructure.migrations import upgrade_database
    from infrastructure.task_anchor_store import TaskAnchorStore
    from infrastructure.task_event_store import IdempotencyConflict, TaskEventStore
    from infrastructure.task_kernel_schema import context_packages, memory_entries
    from services.memory_context_service import ContextCompilerService, MemoryLedgerService
    from services.task_anchor_service import TaskAnchorService
    from services.task_application_service import TaskApplicationService


@unittest.skipUnless(RUNTIME_SMOKE_ENABLED, "set ASTRACORE_RUNTIME_SMOKE=1 to run memory tests")
class MemoryContextTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = tempfile.TemporaryDirectory()
        database = Path(self.workspace.name) / "memory.db"
        upgrade_database(f"sqlite:///{database.as_posix()}")
        self.task_store = TaskEventStore(f"sqlite:///{database.as_posix()}")
        tasks = TaskApplicationService(self.task_store)
        self.task_id = tasks.create_task(
            goal="整理项目记忆", idempotency_key="memory-task-create",
            correlation_id="memory-task-correlation", actor_id="local-ui:test",
        ).task.task_id
        self.anchor_service = TaskAnchorService(TaskAnchorStore(self.task_store))
        self.anchor_service.revise(
            self.task_id, expected_version=0,
            frame={
                "current_understanding": "建立可删除的任务记忆",
                "entities": [], "confirmed_decisions": [],
                "hard_constraints": ["记忆不得代替授权"], "soft_preferences": [],
                "prohibitions": ["禁止跨任务画像"], "open_questions": [], "source_refs": [],
            },
            contract={"acceptance_conditions": ["删除后正文不可读取"], "expected_outputs": [], "completion_definition": "上下文可审计"},
            idempotency_key="memory-anchor-v1", actor_id="local-ui:test",
            correlation_id="memory-anchor-correlation",
        )
        self.store = MemoryContextStore(self.task_store)
        self.ledger = MemoryLedgerService(self.store)
        self.compiler = ContextCompilerService(self.task_store, self.anchor_service, self.store)

    def tearDown(self) -> None:
        self.task_store.close()
        self.workspace.cleanup()

    def record(self, content: str, key: str, supersedes=None):
        return self.ledger.record(
            self.task_id, content=content, kind="preference", source_type="user",
            source_ref="user:message", confidence=0.9, sensitivity="private",
            expires_at=None, supersedes_memory_id=supersedes,
            idempotency_key=key, actor_id="local-ui:test", correlation_id=key,
        )

    def test_compile_tracks_usage_and_delete_erases_derived_context(self):
        memory = self.record("报告目录名称使用中文", "memory-record-1")
        replay = self.record("报告目录名称使用中文", "memory-record-1")
        self.assertTrue(replay.replayed)
        self.assertEqual(memory.memory_id, replay.memory_id)
        with self.assertRaises(IdempotencyConflict):
            self.record("不同内容", "memory-record-1")

        package = self.compiler.compile(
            self.task_id, purpose="model_input", max_chars=4096, kinds=None,
            idempotency_key="context-compile-1", actor_id="local-ui:test",
            correlation_id="context-correlation",
        )
        self.assertLessEqual(package.actual_chars, 4096)
        self.assertIn("不构成工具调用、权限授予或安全审批", package.content)
        self.assertIn("报告目录名称使用中文", package.content)
        self.assertEqual((memory.memory_id,), package.memory_ids)
        self.assertEqual("available", package.status)
        self.assertEqual("task_projection", package.source_manifest[0]["source_type"])
        self.assertEqual(1, self.store.get_memory(self.task_id, memory.memory_id).usage_count)

        deleted = self.ledger.delete(
            self.task_id, memory.memory_id, expected_version=1,
            idempotency_key="memory-delete-1", actor_id="local-ui:test",
            correlation_id="memory-delete-correlation",
        )
        self.assertEqual("deleted", deleted.status)
        self.assertIsNone(deleted.content)
        self.assertFalse(self.store.get_context(self.task_id, package.context_id).available)
        self.assertTrue(self.task_store.verify_chain(self.task_id).valid)

    def test_correction_supersedes_old_memory_without_deleting_history(self):
        old = self.record("输出英文目录名", "memory-old")
        new = self.record("输出中文目录名", "memory-new", supersedes=old.memory_id)
        active = self.ledger.list_memories(self.task_id)
        history = self.ledger.list_memories(self.task_id, include_inactive=True)
        self.assertEqual([new.memory_id], [item.memory_id for item in active])
        old_history = next(item for item in history if item.memory_id == old.memory_id)
        self.assertEqual("superseded", old_history.status)
        self.assertEqual("输出英文目录名", old_history.content)

    def test_memory_can_be_disabled_and_context_can_be_deleted(self):
        memory = self.record("这条记忆不应进入本次上下文", "memory-disabled")
        package = self.compiler.compile(
            self.task_id, purpose="chat_model_input", max_chars=4096, kinds=None,
            include_memory=False, retention_hours=1,
            idempotency_key="context-without-memory", actor_id="local-ui:test",
            correlation_id="context-without-memory",
        )
        self.assertNotIn(memory.memory_id, package.memory_ids)
        self.assertNotIn("这条记忆不应进入本次上下文", package.content)
        self.assertGreater(package.expires_at, package.created_at)
        deleted = self.compiler.delete_context(
            self.task_id, package.context_id, idempotency_key="context-delete-1",
            actor_id="local-ui:test", correlation_id="context-delete-correlation",
        )
        self.assertEqual("deleted", deleted.status)
        self.assertFalse(deleted.available)
        replay = self.compiler.delete_context(
            self.task_id, package.context_id, idempotency_key="context-delete-1",
            actor_id="local-ui:test", correlation_id="context-delete-replay",
        )
        self.assertTrue(replay.replayed)

    def test_retention_policy_physically_expires_context_payload(self):
        package = self.compiler.compile(
            self.task_id, purpose="model_input", max_chars=4096, kinds=None,
            include_memory=False, retention_hours=1,
            idempotency_key="context-expiry-1", actor_id="local-ui:test",
            correlation_id="context-expiry-correlation",
        )
        # 将测试记录推进到到期状态，避免测试真实等待一小时。
        with self.store.engine.begin() as connection:
            expired_at = utc_now() - timedelta(seconds=1)
            connection.execute(
                update(context_packages)
                .where(context_packages.c.context_id == package.context_id)
                # 同时后移创建时间，稳定满足 expires_at > created_at 且确认早于当前时钟。
                .values(created_at=expired_at - timedelta(seconds=1), expires_at=expired_at)
            )
        self.assertEqual(1, self.store.expire_contexts(self.task_id))
        expired = self.store.get_context(self.task_id, package.context_id)
        self.assertEqual("expired", expired.status)
        self.assertIsNone(expired.content)
        self.assertTrue(self.task_store.verify_chain(self.task_id).valid)

    def test_retention_policy_physically_expires_memory_and_derived_context(self):
        """到期记忆不能只在查询层隐藏，其正文和派生 Context 必须一并擦除。"""

        memory = self.record("临时输出偏好", "memory-expiry")
        package = self.compiler.compile(
            self.task_id, purpose="model_input", max_chars=4096, kinds=None,
            idempotency_key="context-from-expiring-memory", actor_id="local-ui:test",
            correlation_id="context-from-expiring-memory",
        )
        with self.store.engine.begin() as connection:
            connection.execute(update(memory_entries).where(
                memory_entries.c.memory_id == memory.memory_id
            ).values(expires_at=utc_now() - timedelta(seconds=1)))
        self.assertEqual(1, self.store.expire_memories(self.task_id))
        expired = self.store.get_memory(self.task_id, memory.memory_id)
        self.assertEqual("deleted", expired.status)
        self.assertIsNone(expired.content)
        self.assertFalse(self.store.get_context(self.task_id, package.context_id).available)
        self.assertTrue(self.task_store.verify_chain(self.task_id).valid)

    def test_restricted_memory_never_enters_cloud_context(self):
        restricted = self.ledger.record(
            self.task_id, content="仅限本机的高度敏感内容", kind="fact",
            source_type="user", source_ref="user:restricted", confidence=1,
            sensitivity="restricted", expires_at=None, supersedes_memory_id=None,
            idempotency_key="restricted-memory", actor_id="local-ui:test",
            correlation_id="restricted-memory",
        )
        cloud = self.compiler.compile(
            self.task_id, purpose="chat_model_input:deepseek", max_chars=4096,
            kinds=None, include_memory=True, retention_hours=1, target_scope="cloud",
            idempotency_key="restricted-cloud", actor_id="local-ui:test",
            correlation_id="restricted-cloud",
        )
        self.assertNotIn(restricted.memory_id, cloud.memory_ids)
        self.assertNotIn("高度敏感内容", cloud.content)
        local = self.compiler.compile(
            self.task_id, purpose="chat_model_input:ollama", max_chars=4096,
            kinds=None, include_memory=True, retention_hours=1, target_scope="local",
            idempotency_key="restricted-local", actor_id="local-ui:test",
            correlation_id="restricted-local",
        )
        self.assertIn(restricted.memory_id, local.memory_ids)


if __name__ == "__main__":
    unittest.main()
