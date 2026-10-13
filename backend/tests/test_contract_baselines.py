import json
import sys
import unittest
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tools.generate_contract_baselines import (
    build_api_snapshot,
    build_database_snapshot,
    build_task_kernel_snapshot,
    check_snapshots,
)


class ContractBaselineTests(unittest.TestCase):
    def test_committed_snapshots_match_source(self) -> None:
        self.assertTrue(
            check_snapshots(),
            "Contract changed. Review it, then run: python backend/tools/generate_contract_baselines.py",
        )

    def test_api_baseline_has_expected_unique_route_count(self) -> None:
        snapshot = build_api_snapshot()
        baseline = json.loads((BACKEND_ROOT.parent / "docs/baselines/api_routes.json").read_text(encoding="utf-8"))
        self.assertEqual(baseline, snapshot)
        identities = {(route["method"], route["path"]) for route in snapshot["routes"]}
        self.assertEqual(snapshot["route_count"], len(identities))

    def test_database_baseline_covers_current_models(self) -> None:
        snapshot = build_database_snapshot()
        self.assertEqual(11, snapshot["table_count"])
        names = {table["name"] for table in snapshot["tables"]}
        self.assertIn("audit_logs", names)
        self.assertIn("interactions", names)
        self.assertIn("automation_tasks", names)

    def test_task_kernel_baseline_covers_event_store(self) -> None:
        """任务内核新增表必须进入可审查、可重复生成的结构基线。"""

        snapshot = build_task_kernel_snapshot()
        # 仓库预算账户与操作投影加入同一任务数据库。
        self.assertEqual(27, snapshot["table_count"])
        names = {table["name"] for table in snapshot["tables"]}
        self.assertEqual(
            {
                "tasks",
                "task_events",
                "task_payloads",
                "idempotency_records",
                "steps",
                "tool_calls",
                "approvals",
                "execution_jobs",
                "verification_results",
                "task_acceptance_results",
                "file_operation_journal",
                "process_launch_journal",
                "task_anchors",
                "memory_entries",
                "memory_candidates",
                "context_packages",
                "memory_usage",
                "orchestration_specs",
                "repository_budget_accounts",
                "repository_budget_operations",
                "repository_scope_grants",
                "repository_invocation_permits",
                "repository_control_commands",
                "repository_task_links",
                "repository_task_projections",
                "repository_actions",
                "repository_intakes",
            },
            names,
        )
