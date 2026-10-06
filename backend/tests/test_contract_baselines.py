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
        # 可信编排同时暴露批准与拒绝决策，审批不得只有单向确认。
        # S0.5 新增经过本机会话鉴权的静态项目检查入口。
        # 模拟沙箱保留用于回归；Python 真实 Runner 通过独立契约端点开放。
        self.assertEqual(151, snapshot["route_count"])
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
        # 任务级验收独立于逐工具验证，任务内核达到十八张表。
        self.assertEqual(18, snapshot["table_count"])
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
            },
            names,
        )
