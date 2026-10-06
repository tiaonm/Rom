"""任务锚点版本、隐私分层、幂等和事件链测试。"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


RUNTIME_SMOKE_ENABLED = os.environ.get("ASTRACORE_RUNTIME_SMOKE") == "1"

if RUNTIME_SMOKE_ENABLED:
    from infrastructure.migrations import upgrade_database
    from infrastructure.task_anchor_store import TaskAnchorStore
    from infrastructure.task_event_store import IdempotencyConflict, ProjectionVersionConflict, TaskEventStore
    from services.task_anchor_service import TaskAnchorService
    from services.task_application_service import TaskApplicationService


@unittest.skipUnless(RUNTIME_SMOKE_ENABLED, "set ASTRACORE_RUNTIME_SMOKE=1 to run anchor tests")
class TaskAnchorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = tempfile.TemporaryDirectory()
        self.database = Path(self.workspace.name) / "anchors.db"
        self.database_url = f"sqlite:///{self.database.as_posix()}"
        upgrade_database(self.database_url)
        self.task_store = TaskEventStore(self.database_url)
        self.tasks = TaskApplicationService(self.task_store)
        self.service = TaskAnchorService(TaskAnchorStore(self.task_store))
        created = self.tasks.create_task(
            goal="建立可纠正的任务锚点",
            idempotency_key="anchor-task-create-1",
            correlation_id="anchor-task-create",
            actor_id="local-ui:test",
        )
        self.task_id = created.task.task_id

    def tearDown(self) -> None:
        self.task_store.close()
        self.workspace.cleanup()

    @staticmethod
    def frame(understanding="整理报告但不得删除原文件"):
        return {
            "current_understanding": understanding,
            "entities": [
                {
                    "entity_id": "folder:reports",
                    "label": "报告目录",
                    "entity_type": "directory",
                    "value": "D:/Reports",
                    "source": "user",
                    "confidence": 1,
                }
            ],
            "confirmed_decisions": ["按年份归档"],
            "hard_constraints": ["保留原文件内容"],
            "soft_preferences": ["目录名使用中文"],
            "prohibitions": ["禁止删除"],
            "open_questions": ["是否处理草稿"],
            "source_refs": ["user:message-1"],
        }

    @staticmethod
    def contract():
        return {
            "acceptance_conditions": ["全部报告可打开", "数量与预演一致"],
            "expected_outputs": ["归档目录", "Evidence Package"],
            "completion_definition": "所有移动由 Verifier 逐项确认",
        }

    def test_revision_is_append_only_idempotent_and_private(self):
        first = self.service.revise(
            self.task_id,
            expected_version=0,
            frame=self.frame(),
            contract=self.contract(),
            idempotency_key="anchor-revision-1",
            actor_id="local-ui:test",
            correlation_id="anchor-correlation-1",
        )
        self.assertEqual(1, first.version)
        self.assertEqual("禁止删除", first.frame.prohibitions[0])
        replay = self.service.revise(
            self.task_id,
            expected_version=0,
            frame=self.frame(),
            contract=self.contract(),
            idempotency_key="anchor-revision-1",
            actor_id="local-ui:test",
            correlation_id="anchor-correlation-replay",
        )
        self.assertTrue(replay.replayed)
        self.assertEqual(first.anchor_id, replay.anchor_id)
        with self.assertRaises(IdempotencyConflict):
            self.service.revise(
                self.task_id,
                expected_version=0,
                frame=self.frame("篡改后的不同理解"),
                contract=self.contract(),
                idempotency_key="anchor-revision-1",
                actor_id="local-ui:test",
                correlation_id="anchor-collision",
            )

        second = self.service.revise(
            self.task_id,
            expected_version=1,
            frame=self.frame("整理正式报告，草稿保持原位"),
            contract=self.contract(),
            idempotency_key="anchor-revision-2",
            actor_id="local-ui:test",
            correlation_id="anchor-correlation-2",
        )
        self.assertEqual(2, second.version)
        self.assertEqual([2, 1], [item.version for item in self.service.history(self.task_id)])
        self.assertTrue(self.task_store.verify_chain(self.task_id).valid)

        # 用户正文只能出现在可删除载荷表，事件信封不复制当前理解或约束文本。
        with closing(sqlite3.connect(self.database)) as connection:
            event_text = " ".join(
                str(value)
                for row in connection.execute("SELECT * FROM task_events")
                for value in row
                if value is not None
            )
        self.assertNotIn("禁止删除", event_text)
        self.assertNotIn("整理正式报告", event_text)

    def test_stale_anchor_version_is_rejected(self):
        self.service.revise(
            self.task_id,
            expected_version=0,
            frame=self.frame(),
            contract=self.contract(),
            idempotency_key="anchor-version-1",
            actor_id="local-ui:test",
            correlation_id="anchor-version-correlation",
        )
        with self.assertRaises(ProjectionVersionConflict):
            self.service.revise(
                self.task_id,
                expected_version=0,
                frame=self.frame("陈旧编辑"),
                contract=self.contract(),
                idempotency_key="anchor-stale-2",
                actor_id="local-ui:test",
                correlation_id="anchor-stale-correlation",
            )


if __name__ == "__main__":
    unittest.main()
