"""记忆候选隔离、冲突裁决、幂等与隐私擦除测试。"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path


RUNTIME_SMOKE_ENABLED = os.environ.get("ASTRACORE_RUNTIME_SMOKE") == "1"

if RUNTIME_SMOKE_ENABLED:
    from sqlalchemy import select, update
    from infrastructure.memory_candidate_store import MemoryCandidateStore
    from infrastructure.memory_context_store import MemoryContextStore
    from infrastructure.migrations import upgrade_database
    from infrastructure.task_event_store import TaskEventStore
    from infrastructure.task_kernel_schema import memory_candidates, task_payloads
    from services.memory_candidate_service import MemoryCandidateService
    from services.memory_context_service import MemoryLedgerService
    from services.task_application_service import TaskApplicationService


@unittest.skipUnless(RUNTIME_SMOKE_ENABLED, "set ASTRACORE_RUNTIME_SMOKE=1 to run candidate tests")
class MemoryCandidateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = tempfile.TemporaryDirectory()
        database = Path(self.workspace.name) / "candidate.db"
        upgrade_database(f"sqlite:///{database.as_posix()}")
        self.task_store = TaskEventStore(f"sqlite:///{database.as_posix()}")
        self.task_id = TaskApplicationService(self.task_store).create_task(
            goal="审查记忆候选", idempotency_key="candidate-task-create",
            correlation_id="candidate-task", actor_id="local-ui:test",
        ).task.task_id
        self.memory_store = MemoryContextStore(self.task_store)
        self.ledger = MemoryLedgerService(self.memory_store)
        self.candidate_store = MemoryCandidateStore(self.task_store)
        self.service = MemoryCandidateService(self.candidate_store, self.ledger)

    def tearDown(self) -> None:
        self.task_store.close()
        self.workspace.cleanup()

    def propose(self, content: str, key: str, subject: str = "output.language"):
        return self.service.propose(
            self.task_id, content=content, subject_key=subject, kind="preference",
            source_type="model_suggestion", source_ref="chat:test", confidence=0.6,
            sensitivity="private", retention_hours=72, idempotency_key=key,
            actor_id="local-ui:test", correlation_id=key,
        )

    def review(self, candidate, decision: str, key: str, selected=None):
        return self.service.review(
            self.task_id, candidate.candidate_id, expected_version=candidate.version,
            decision=decision, selected_memory_id=selected, reason="测试明确选择",
            idempotency_key=key, actor_id="local-ui:test", correlation_id=key,
        )

    def test_candidate_is_not_memory_until_explicit_acceptance(self):
        candidate = self.propose("输出使用中文", "candidate-propose-1")
        self.assertTrue(candidate.pending)
        self.assertEqual([], self.ledger.list_memories(self.task_id))
        accepted = self.review(candidate, "accept_new", "candidate-review-1")
        self.assertEqual("accepted", accepted.status)
        self.assertIsNone(accepted.content)  # 接受后候选副本立即擦除。
        memories = self.ledger.list_memories(self.task_id)
        self.assertEqual(1, len(memories))
        self.assertEqual("output.language", memories[0].subject_key)
        self.assertEqual("输出使用中文", memories[0].content)
        self.assertTrue(self.task_store.verify_chain(self.task_id).valid)

    def test_startup_reconciliation_finishes_interrupted_acceptance(self):
        """正式记忆先落盘后若进程中断，启动对账会擦除候选副本并补齐墓碑。"""

        candidate = self.propose("使用中文", "candidate-reconcile-propose")
        memory = self.ledger.record(
            self.task_id, content=candidate.content, kind=candidate.kind,
            subject_key=candidate.subject_key, source_type="user",
            source_ref=f"candidate:{candidate.candidate_id}", confidence=1,
            sensitivity="private", expires_at=None, supersedes_memory_id=None,
            idempotency_key="candidate-reconcile-memory", actor_id="local-ui:test",
            correlation_id="candidate-reconcile-memory",
        )
        self.assertEqual(1, self.candidate_store.reconcile_acceptances())
        repaired = self.candidate_store.get(self.task_id, candidate.candidate_id)
        self.assertEqual("accepted", repaired.status)
        self.assertEqual(memory.memory_id, repaired.accepted_memory_id)
        self.assertIsNone(repaired.content)
        self.assertTrue(self.task_store.verify_chain(self.task_id).valid)

    def test_conflict_requires_deterministic_user_resolution(self):
        old = self.ledger.record(
            self.task_id, content="输出使用英文", kind="preference", subject_key="output.language",
            source_type="user", source_ref="user:test", confidence=1, sensitivity="private",
            expires_at=None, supersedes_memory_id=None, idempotency_key="old-memory",
            actor_id="local-ui:test", correlation_id="old-memory",
        )
        candidate = self.propose("输出使用中文", "candidate-conflict")
        self.assertEqual((old.memory_id,), candidate.conflict_memory_ids)
        with self.assertRaises(ValueError):
            self.review(candidate, "accept_new", "candidate-invalid-accept")
        reviewed = self.review(candidate, "replace_existing", "candidate-replace", old.memory_id)
        self.assertEqual("accepted", reviewed.status)
        memories = self.ledger.list_memories(self.task_id)
        self.assertEqual(["输出使用中文"], [item.content for item in memories])
        history = self.ledger.list_memories(self.task_id, include_inactive=True)
        self.assertEqual("superseded", next(item for item in history if item.memory_id == old.memory_id).status)

    def test_rejection_and_expiry_physically_erase_candidate_payload(self):
        rejected = self.review(self.propose("不要保存我", "candidate-reject"), "keep_existing", "review-reject")
        self.assertEqual("rejected", rejected.status)
        self.assertIsNone(rejected.content)
        expiring = self.propose("我会过期", "candidate-expire", "temporary.note")
        with self.candidate_store.engine.begin() as connection:
            connection.execute(update(memory_candidates).where(
                memory_candidates.c.candidate_id == expiring.candidate_id
            ).values(expires_at=expiring.created_at + timedelta(microseconds=1)))
        # 固定过期扫描时钟，避免测试依赖 Windows 时钟在一微秒内前进。
        from unittest.mock import patch
        with patch("infrastructure.memory_candidate_store.utc_now",
                   return_value=expiring.created_at + timedelta(seconds=2)):
            self.assertEqual(1, self.candidate_store.expire(self.task_id))
        expired = self.candidate_store.get(self.task_id, expiring.candidate_id)
        self.assertEqual("expired", expired.status)
        self.assertIsNone(expired.content)
        with self.candidate_store.engine.connect() as connection:
            payload_ref = connection.execute(select(memory_candidates.c.content_payload_ref).where(
                memory_candidates.c.candidate_id == expiring.candidate_id
            )).scalar_one()
            payload = connection.execute(select(task_payloads.c.content).where(
                task_payloads.c.payload_ref == payload_ref
            )).scalar_one()
        self.assertIsNone(payload)

    def test_review_rechecks_conflicts_created_after_proposal(self):
        candidate = self.propose("候选中文", "candidate-before-conflict")
        self.ledger.record(
            self.task_id, content="随后写入英文", kind="preference", subject_key="output.language",
            source_type="user", source_ref="user:later", confidence=1, sensitivity="private",
            expires_at=None, supersedes_memory_id=None, idempotency_key="later-memory",
            actor_id="local-ui:test", correlation_id="later-memory",
        )
        with self.assertRaises(ValueError):
            self.review(candidate, "accept_new", "candidate-race-review")


if __name__ == "__main__":
    unittest.main()
