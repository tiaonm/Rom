"""python backend/tools/verify_repository_evidence.py bundle.json [trusted-head.json]"""
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.repository_evidence_service import verify_bundle

if __name__ == '__main__':
    bundle = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8-sig'))
    head = json.loads(Path(sys.argv[2]).read_text(encoding='utf-8-sig')) if len(sys.argv) > 2 else None
    result = verify_bundle(bundle, trusted_head=head)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result['status'] == 'valid' else 2)
