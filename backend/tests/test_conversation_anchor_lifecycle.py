"""Focused deletion tests for the conversation-anchor lifecycle."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

RUNTIME_SMOKE_ENABLED = os.environ.get("ASTRACORE_RUNTIME_SMOKE") == "1"

if RUNTIME_SMOKE_ENABLED:
    from infrastructure.conversation_anchor_lifecycle import ConversationAnchorLifecycle
    from infrastructure.migrations import upgrade_database
    from infrastructure.task_anchor_store import TaskAnchorStore
    from infrastructure.task_event_store import ProjectionVersionConflict, TaskEventStore
    from infrastructure.memory_context_store import MemoryContextStore
    from services.memory_context_service import MemoryLedgerService
    from services.task_anchor_service import TaskAnchorService
    from services.task_application_service import TaskApplicationService


@unittest.skipUnless(RUNTIME_SMOKE_ENABLED, "set ASTRACORE_RUNTIME_SMOKE=1 to run lifecycle tests")
class ConversationAnchorLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = tempfile.TemporaryDirectory()
        database = Path(self.workspace.name) / "conversation-anchor.db"
        self.url = f"sqlite:///{database.as_posix()}"
        upgrade_database(self.url)
        self.store = TaskEventStore(self.url)
        self.task_id = TaskApplicationService(self.store).create_task(
            goal="测试对话锚点删除",
            idempotency_key="lifecycle-task",
            correlation_id="lifecycle-task",
            actor_id="local-ui:test",
        ).task.task_id
        self.anchor = TaskAnchorService(TaskAnchorStore(self.store))
        self.anchor.revise(
            self.task_id,
            expected_version=0,
            frame={
                "current_understanding": "保留执行审计，清除对话记忆",
                "entities": [], "confirmed_decisions": [],
                "hard_constraints": [], "soft_preferences": [],
                "prohibitions": [], "open_questions": [], "source_refs": [],
            },
            contract={"acceptance_conditions": ["删除正文"], "expected_outputs": [], "completion_definition": "完成"},
            idempotency_key="lifecycle-anchor",
            actor_id="local-ui:test",
            correlation_id="lifecycle-anchor",
        )
        self.memory_store = MemoryContextStore(self.store)
        self.memory = MemoryLedgerService(self.memory_store)
        self.memory.record(
            self.task_id, content="只保留对话目标", kind="preference", source_type="user",
            source_ref="test", confidence=1, sensitivity="private", expires_at=None,
            supersedes_memory_id=None, idempotency_key="lifecycle-memory",
            actor_id="local-ui:test", correlation_id="lifecycle-memory",
        )
        self.lifecycle = ConversationAnchorLifecycle(self.store)

    def tearDown(self) -> None:
        self.store.close()
        self.workspace.cleanup()

    def test_delete_erases_context_and_hides_task_but_keeps_event_chain(self):
        preview = self.lifecycle.preview(self.task_id)
        self.assertTrue(preview["can_delete"])
        result = self.lifecycle.delete(
            self.task_id,
            expected_sequence=preview["expected_sequence"],
            idempotency_key="lifecycle-delete",
            actor_id="local-ui:test",
            correlation_id="lifecycle-delete",
        )
        self.assertTrue(result["deleted"])
        self.assertTrue(self.store.verify_chain(self.task_id).valid)
        self.assertNotIn(self.task_id, [item["task_id"] for item in self.lifecycle.list()["tasks"]])
        self.assertTrue(self.lifecycle.preview(self.task_id)["deleted"])
        with self.assertRaises(ProjectionVersionConflict):
            self.anchor.revise(
                self.task_id, expected_version=1,
                frame={"current_understanding": "不应重新写入", "entities": [], "confirmed_decisions": [],
                       "hard_constraints": [], "soft_preferences": [], "prohibitions": [],
                       "open_questions": [], "source_refs": []},
                contract={"acceptance_conditions": ["不会写入"], "expected_outputs": [], "completion_definition": "不会"},
                idempotency_key="lifecycle-after-delete",
                actor_id="local-ui:test", correlation_id="lifecycle-after-delete",
            )
        replay = self.lifecycle.delete(
            self.task_id,
            expected_sequence=preview["expected_sequence"],
            idempotency_key="lifecycle-delete",
            actor_id="local-ui:test",
            correlation_id="lifecycle-delete-replay",
        )
        self.assertTrue(replay["replayed"])

    def test_stale_confirmation_is_rejected(self):
        preview = self.lifecycle.preview(self.task_id)
        self.anchor.revise(
            self.task_id, expected_version=1,
            frame={"current_understanding": "用户刚刚更新的目标", "entities": [], "confirmed_decisions": [],
                   "hard_constraints": [], "soft_preferences": [], "prohibitions": [],
                   "open_questions": [], "source_refs": []},
            contract={"acceptance_conditions": ["版本更新"], "expected_outputs": [], "completion_definition": "完成"},
            idempotency_key="lifecycle-anchor-2",
            actor_id="local-ui:test", correlation_id="lifecycle-anchor-2",
        )
        with self.assertRaises(ProjectionVersionConflict):
            self.lifecycle.delete(
                self.task_id, expected_sequence=preview["expected_sequence"],
                idempotency_key="lifecycle-stale-delete", actor_id="local-ui:test",
                correlation_id="lifecycle-stale-delete",
            )


if __name__ == "__main__":
    unittest.main()
