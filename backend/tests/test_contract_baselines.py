import sys
import unittest
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tools.generate_contract_baselines import build_api_snapshot, build_database_snapshot, check_snapshots


class ContractBaselineTests(unittest.TestCase):
    def test_committed_snapshots_match_source(self) -> None:
        self.assertTrue(
            check_snapshots(),
            "Contract changed. Review it, then run: python backend/tools/generate_contract_baselines.py",
        )

    def test_api_baseline_has_expected_unique_route_count(self) -> None:
        snapshot = build_api_snapshot()
        self.assertEqual(102, snapshot["route_count"])
        identities = {(route["method"], route["path"]) for route in snapshot["routes"]}
        self.assertEqual(snapshot["route_count"], len(identities))

    def test_database_baseline_covers_current_models(self) -> None:
        snapshot = build_database_snapshot()
        self.assertEqual(10, snapshot["table_count"])
        names = {table["name"] for table in snapshot["tables"]}
        self.assertIn("audit_logs", names)
        self.assertIn("interactions", names)
        self.assertIn("automation_tasks", names)
