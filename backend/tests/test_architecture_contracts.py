import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
ADR_ROOT = PROJECT_ROOT / "docs" / "adr"
DOMAIN_CONTRACT = PROJECT_ROOT / "docs" / "contracts" / "task-kernel-domain-contracts.md"


class ArchitectureDecisionTests(unittest.TestCase):
    def test_required_decisions_exist_and_are_accepted(self) -> None:
        for number in range(8, 15):
            matches = list(ADR_ROOT.glob(f"ADR-{number:03d}-*.md"))
            self.assertEqual(1, len(matches), f"ADR-{number:03d} must have exactly one record")
            content = matches[0].read_text(encoding="utf-8")
            self.assertIn("- 状态：已接受", content)
            self.assertIn("## 决策", content)

    def test_mvp_scope_keeps_deferred_capabilities_out(self) -> None:
        content = next(ADR_ROOT.glob("ADR-008-*.md")).read_text(encoding="utf-8")
        for required in ("应用启动", "文件整理", "VerificationResult", "隔离 Worker"):
            self.assertIn(required, content)
        for deferred in ("长期记忆", "多 Agent", "物理设备控制"):
            self.assertIn(deferred, content)

    def test_event_deletion_does_not_rewrite_history(self) -> None:
        content = next(ADR_ROOT.glob("ADR-009-*.md")).read_text(encoding="utf-8")
        self.assertIn("追加不含隐私的墓碑事件", content)
        self.assertIn("绝不回写旧事件", content)


class TaskKernelContractTests(unittest.TestCase):
    def test_six_domain_objects_are_defined(self) -> None:
        content = DOMAIN_CONTRACT.read_text(encoding="utf-8")
        for heading in ("Task", "Step", "TaskEvent", "ToolCall", "Approval", "VerificationResult"):
            self.assertIn(f"## {heading}\n", content)

    def test_model_cannot_authorize_or_verify_itself(self) -> None:
        content = DOMAIN_CONTRACT.read_text(encoding="utf-8")
        self.assertIn("模型输出只允许成为 proposal", content)
        self.assertIn("Verifier 不信任 ToolCall 的成功布尔值", content)

    def test_external_side_effects_require_reconciliation(self) -> None:
        content = DOMAIN_CONTRACT.read_text(encoding="utf-8")
        self.assertIn("先写执行意图事件", content)
        self.assertIn("必须先核验再恢复", content)


if __name__ == "__main__":
    unittest.main()
