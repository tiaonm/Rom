"""运行候选计划场景集，输出机器可读报告；不调用模型或执行真实工具。"""

import io
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


def main():
    suite = unittest.defaultTestLoader.discover(str(BACKEND / "tests"), pattern="test_plan_candidates.py")
    output = io.StringIO()
    result = unittest.TextTestRunner(stream=output, verbosity=2).run(suite)
    # 不把用户输入、密钥或本地业务路径复制到报告；失败详情只输出测试日志。
    print(json.dumps({
        "harness_version": "planner-gate-v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "tests_run": result.testsRun,
        "failures": len(result.failures), "errors": len(result.errors),
        "skipped": len(result.skipped),
        "passed": result.wasSuccessful() and result.testsRun > 0 and not result.skipped,
        "coverage": "candidate_schema_and_scope_only",
        "model_calls": 0, "real_tool_executions": 0,
        "test_log": output.getvalue(),
    }, ensure_ascii=False, indent=2))
    return 0 if result.wasSuccessful() and result.testsRun > 0 and not result.skipped else 1


if __name__ == "__main__":
    raise SystemExit(main())
