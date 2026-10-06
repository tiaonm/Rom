"""使用模拟供应商验证生成边界，不联网、不执行真实工具。"""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.plan_candidate_service import CandidateRejected, PlanningContext
from services.planner_generation_service import PlannerGenerationService


class PlannerGenerationTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.service = PlannerGenerationService(self.client)
        self.context = PlanningContext("task-1", 3, ("notepad",))
        self.plan = {"schema_version": 1, "template_id": "application.launch",
                     "intent": {"application_id": "notepad", "arguments": []},
                     "max_runtime_seconds": 300}

    def generate(self, payload):
        self.client.chat.return_value = json.dumps(payload)
        return self.service.generate("打开记事本", self.context)

    def test_valid_candidate_remains_unapproved(self):
        result = self.generate({"kind": "candidate", "plan": self.plan})
        self.assertEqual("candidate_ready", result["status"])
        self.assertFalse(result["execution_authorized"])
        self.assertEqual(3, result["candidate"]["task_version"])
        self.client.chat.assert_called_once()

    def test_clarification_does_not_create_plan(self):
        result = self.generate({"kind": "clarification", "questions": ["要启动哪个应用？"]})
        self.assertEqual("needs_clarification", result["status"])
        self.assertNotIn("candidate", result)
        self.assertFalse(result["execution_authorized"])

    def test_unconfirmed_tool_and_injected_approval_are_rejected(self):
        for plan in ({**self.plan, "approval": True},
                     {**self.plan, "intent": {"application_id": "powershell", "arguments": []}}):
            self.assertEqual("rejected", self.generate({"kind": "candidate", "plan": plan})["status"])

    def test_malformed_responses_fail_closed(self):
        for raw in ("```json\n{}\n```", "[]", "null", '{"kind":1,"kind":2}',
                    '{"kind":NaN}', "x" * 32769, "[" * 2000, None):
            with self.subTest(raw=str(raw)[:30]):
                self.client.chat.return_value = raw
                self.assertEqual("rejected", self.service.generate("目标", self.context)["status"])

    def test_invalid_questions_are_rejected(self):
        for questions in ([], [""], [42], ["a"] * 6, ["a" * 501]):
            self.assertEqual("rejected", self.generate({"kind": "clarification", "questions": questions})["status"])

    def test_provider_failure_is_sanitized_and_not_retried(self):
        self.client.chat.side_effect = TimeoutError("secret API key")
        result = self.service.generate("目标", self.context)
        self.assertEqual("unavailable", result["status"])
        self.assertNotIn("secret", str(result))
        self.client.chat.assert_called_once()

    def test_invalid_goal_never_calls_model(self):
        for goal in (None, " ", "a" * 10001):
            with self.assertRaises(CandidateRejected):
                self.service.generate(goal, self.context)
        self.client.chat.assert_not_called()
