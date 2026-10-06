import sys
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from domain.task_kernel import (
    Approval,
    ApprovalDecision,
    DomainInvariantError,
    RiskLevel,
    Step,
    StepStatus,
    Task,
    TaskStatus,
    ToolCall,
    ToolCallStatus,
    VerificationResult,
    VerificationVerdict,
    consume_approval,
    decide_approval,
    expire_approval,
    hash_resource_scope,
    new_uuid7,
    revoke_approval,
    transition_step,
    transition_task,
    transition_tool_call,
)


NOW = datetime(2026, 8, 31, 12, 0, tzinfo=timezone.utc)


def approval(decision=ApprovalDecision.PENDING, **changes):
    values = dict(
        approval_id=new_uuid7(), task_id="task-1", step_id="step-1", tool_call_id="call-1",
        tool_version="1", task_version=1, parameter_hash="params",
        resource_scope_hash=hash_resource_scope(("C:/Users/example/Documents",)), risk_level=RiskLevel.HIGH,
        decision=decision, issued_by="local-ui:user", issued_at=NOW,
        expires_at=NOW + timedelta(minutes=5), nonce="once-only",
    )
    values.update(changes)
    return Approval(**values)


def verification(verdict=VerificationVerdict.PASSED, **changes):
    values = dict(
        verification_id=new_uuid7(), task_id="task-1", step_id="step-1", tool_call_id="call-1",
        verifier_id="file-verifier", verifier_version="1", criteria_version=1,
        verdict=verdict, checked_at=NOW, observations=("checked",),
        evidence_refs=("evidence:1",) if verdict is VerificationVerdict.PASSED else (),
        failure_codes=(), payload_hash="evidence-hash",
    )
    values.update(changes)
    return VerificationResult(**values)


class IdentifierTests(unittest.TestCase):
    def test_uuid7_contains_expected_time_version_and_variant(self):
        timestamp_ms = 1_788_177_600_123
        value = uuid.UUID(new_uuid7(timestamp_ms))
        self.assertEqual(7, value.version)
        self.assertEqual(uuid.RFC_4122, value.variant)
        self.assertEqual(timestamp_ms, value.int >> 80)

    def test_domain_timestamps_must_be_utc(self):
        non_utc = datetime(2026, 8, 31, 20, 0, tzinfo=timezone(timedelta(hours=8)))
        with self.assertRaisesRegex(DomainInvariantError, "timezone-aware UTC"):
            Task(task_id="task-1", goal_payload_ref="payload:goal", created_at=non_utc)


class TaskTransitionTests(unittest.TestCase):
    def test_optimistic_version_is_required(self):
        task = Task(task_id="task-1", goal_payload_ref="payload:goal")
        with self.assertRaisesRegex(DomainInvariantError, "version conflict"):
            transition_task(task, TaskStatus.PLANNING, expected_version=2)

    def test_success_requires_passed_verification_for_same_task(self):
        task = Task(task_id="task-1", goal_payload_ref="payload:goal", status=TaskStatus.VERIFYING)
        with self.assertRaisesRegex(DomainInvariantError, "passed verification"):
            transition_task(task, TaskStatus.SUCCEEDED, expected_version=1)
        succeeded = transition_task(task, TaskStatus.SUCCEEDED, expected_version=1, verification=verification())
        self.assertEqual(TaskStatus.SUCCEEDED, succeeded.status)
        self.assertEqual(2, succeeded.version)

    def test_terminal_task_cannot_be_reopened(self):
        task = Task(task_id="task-1", goal_payload_ref="payload:goal", status=TaskStatus.CANCELLED)
        with self.assertRaisesRegex(DomainInvariantError, "invalid task transition"):
            transition_task(task, TaskStatus.RUNNING, expected_version=1)


class StepTransitionTests(unittest.TestCase):
    def make_step(self, **changes):
        values = dict(
            step_id="step-1", task_id="task-1", ordinal=0, kind="file.organize",
            acceptance_criteria=("all requested files verified",), dependency_ids=("step-0",),
        )
        values.update(changes)
        return Step(**values)

    def test_dependencies_gate_ready_state(self):
        with self.assertRaisesRegex(DomainInvariantError, "dependencies"):
            transition_step(self.make_step(), StepStatus.READY, expected_version=1, dependencies_succeeded=False)

    def test_running_consumes_retry_budget(self):
        ready = self.make_step(status=StepStatus.READY, dependency_ids=(), max_attempts=1)
        running = transition_step(ready, StepStatus.RUNNING, expected_version=1)
        self.assertEqual(1, running.attempt)
        retry_ready = Step(**{**{field: getattr(running, field) for field in running.__dataclass_fields__}, "status": StepStatus.READY})
        with self.assertRaisesRegex(DomainInvariantError, "retry budget"):
            transition_step(retry_ready, StepStatus.RUNNING, expected_version=2)


class ApprovalAndToolCallTests(unittest.TestCase):
    def make_tool_call(self, risk=RiskLevel.HIGH):
        return ToolCall(
            tool_call_id="call-1", task_id="task-1", step_id="step-1", tool_id="file.organize",
            tool_version="1", input_schema_version=1, input_payload_ref="payload:input",
            parameter_hash="params", resource_scope=("C:/Users/example/Documents",), risk_level=risk,
            dry_run=False, idempotency_key="idem-1", timeout_seconds=30, worker_profile="filesystem",
        )

    def test_hash_bound_approval_is_single_use(self):
        approved = decide_approval(approval(), ApprovalDecision.APPROVED_ONCE, actor_id="local-ui:user", expected_version=1, now=NOW)
        with self.assertRaisesRegex(DomainInvariantError, "hash mismatch"):
            consume_approval(approved, nonce=approved.nonce, parameter_hash="changed", resource_scope_hash=approved.resource_scope_hash, tool_version="1", task_version=1, expected_version=2, now=NOW)
        consumed = consume_approval(approved, nonce=approved.nonce, parameter_hash="params", resource_scope_hash=approved.resource_scope_hash, tool_version="1", task_version=1, expected_version=2, now=NOW)
        self.assertEqual(ApprovalDecision.CONSUMED, consumed.decision)
        with self.assertRaisesRegex(DomainInvariantError, "not available"):
            consume_approval(consumed, nonce=consumed.nonce, parameter_hash="params", resource_scope_hash=consumed.resource_scope_hash, tool_version="1", task_version=1, expected_version=3, now=NOW)

    def test_model_cannot_impersonate_trusted_approval_actor(self):
        with self.assertRaisesRegex(DomainInvariantError, "trusted issuer"):
            decide_approval(approval(), ApprovalDecision.APPROVED_ONCE, actor_id="model:planner", expected_version=1, now=NOW)

    def test_high_risk_tool_requires_matching_consumed_approval(self):
        proposed = self.make_tool_call()
        waiting = transition_tool_call(proposed, ToolCallStatus.AWAITING_APPROVAL, expected_version=1)
        with self.assertRaisesRegex(DomainInvariantError, "consumed approval"):
            transition_tool_call(waiting, ToolCallStatus.AUTHORIZED, expected_version=2)
        approved = decide_approval(approval(), ApprovalDecision.APPROVED_ONCE, actor_id="local-ui:user", expected_version=1, now=NOW)
        consumed = consume_approval(approved, nonce=approved.nonce, parameter_hash="params", resource_scope_hash=approved.resource_scope_hash, tool_version="1", task_version=1, expected_version=2, now=NOW)
        authorized = transition_tool_call(waiting, ToolCallStatus.AUTHORIZED, expected_version=2, approval=consumed)
        self.assertEqual(consumed.approval_id, authorized.approval_id)

    def test_low_risk_tool_can_be_authorized_by_policy_without_user_ticket(self):
        authorized = transition_tool_call(self.make_tool_call(RiskLevel.LOW), ToolCallStatus.AUTHORIZED, expected_version=1)
        self.assertEqual(ToolCallStatus.AUTHORIZED, authorized.status)

    def test_approval_is_bound_to_tool_and_task_versions(self):
        approved = decide_approval(approval(), ApprovalDecision.APPROVED_ONCE, actor_id="local-ui:user", expected_version=1, now=NOW)
        with self.assertRaisesRegex(DomainInvariantError, "version binding"):
            consume_approval(
                approved,
                nonce=approved.nonce,
                parameter_hash="params",
                resource_scope_hash=approved.resource_scope_hash,
                tool_version="2",
                task_version=1,
                expected_version=2,
                now=NOW,
            )

    def test_approved_once_ticket_can_be_revoked_before_consumption(self):
        """批准不等于执行，用户在消费前仍可撤销一次性票据。"""

        approved = decide_approval(
            approval(),
            ApprovalDecision.APPROVED_ONCE,
            actor_id="local-ui:user",
            expected_version=1,
            now=NOW,
        )
        revoked = revoke_approval(
            approved,
            actor_id="local-ui:user",
            expected_version=2,
            now=NOW,
            reason="用户改变决定",
        )
        self.assertEqual(ApprovalDecision.REVOKED, revoked.decision)
        with self.assertRaisesRegex(DomainInvariantError, "not available"):
            consume_approval(
                revoked,
                nonce=revoked.nonce,
                parameter_hash="params",
                resource_scope_hash=revoked.resource_scope_hash,
                tool_version="1",
                task_version=1,
                expected_version=3,
                now=NOW,
            )

    def test_expiry_requires_clock_to_reach_bound_deadline(self):
        """未到期票据不可被误标过期，到期后形成明确终态。"""

        pending = approval()
        with self.assertRaisesRegex(DomainInvariantError, "has not expired"):
            expire_approval(pending, expected_version=1, now=NOW)
        expired = expire_approval(
            pending,
            expected_version=1,
            now=NOW + timedelta(minutes=5),
        )
        self.assertEqual(ApprovalDecision.EXPIRED, expired.decision)


class VerificationTests(unittest.TestCase):
    def test_passed_result_requires_evidence(self):
        with self.assertRaisesRegex(DomainInvariantError, "independent evidence"):
            verification(evidence_refs=())


if __name__ == "__main__":
    unittest.main()
