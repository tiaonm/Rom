"""交互式 UI 验收夹具：回车退出并清理，仅创建临时 PDF 与测试后端。"""
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["ASTRACORE_RUNTIME_SMOKE"] = "1"
from tests.test_automatic_runtime import AutomaticRuntimeTests

fixture = AutomaticRuntimeTests()
try:
    fixture.setUp()
    (fixture.root / "report-2026-09.pdf").write_bytes(b"%PDF-1.4 temporary UI fixture")
    (fixture.root / "unknown.pdf").write_bytes(b"%PDF-1.4 temporary undated file")
    created = fixture.request("POST", "/api/v2/tasks", {"goal": "按文件名月份整理 PDF，不覆盖，无法识别的保留原位"}, "pdf-ui-fixture-task")
    print(f"UI_URL=http://127.0.0.1:3000/pdf-flow-smoke.html?port={fixture.port}&task={created['task']['task_id']}", flush=True)
    print(f"PDF_ROOT={fixture.root}", flush=True)
    input("验收完成后回车清理测试后端：")
finally:
    fixture.doCleanups()
