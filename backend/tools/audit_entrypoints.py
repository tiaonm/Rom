"""从 AST 生成真实 HTTP 入口及治理结论，不导入 main 或启动后台任务。"""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.generate_contract_baselines import build_api_snapshot
from api.entrypoint_governance import classify_entry


def inventory():
    result = []
    for entry in build_api_snapshot()['routes']:
        decision, reason = classify_entry(entry['method'], entry['path'])
        result.append({**entry, 'governance': decision, 'reason': reason})
    return result


if __name__ == '__main__':
    print(json.dumps(inventory(), ensure_ascii=False, indent=2))
