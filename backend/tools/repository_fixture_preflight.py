"""Verify and run the pinned workbench as development preparation, not an agent."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
from tools.build_repository_fixture import build
from tools.repository_baseline_preflight import CATALOG, read_json, run_one, compare_runs
from runtime.appcontainer_backend import AppContainerPythonBackend


def validate():
    fixture = read_json(CATALOG / 'workbench.json')
    if fixture != build():
        raise ValueError('workbench differs from frozen generator/upstream inputs')
    raw = json.dumps(fixture, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    lock = read_json(CATALOG / 'workbench.lock.json')
    if hashlib.sha256(raw).hexdigest() != lock['sha256']:
        raise ValueError('workbench lock mismatch')
    files = fixture['files']
    r, w, v, x = (set(fixture[k]) for k in ('R', 'W', 'V', 'X'))
    if not (len(files) == 60 and len(r) >= 40 and w <= r and v <= x <= r and not w & v):
        raise ValueError('fixture scope invariant failed')
    if set(fixture['excluded']) & (r | x):
        raise ValueError('excluded synthetic secret entered model/runner scope')
    if sum(len(s.encode('utf-8')) for s in files.values()) > 512 * 1024:
        raise ValueError('fixture size exceeded')
    original = read_json(CATALOG / 'stringcase.json')
    if files['stringcase_test.py'] != original['files']['stringcase_test.py']:
        raise ValueError('independent upstream oracle changed')
    if not {'fixture_expectations.py', 'test_public_contract.py', 'test_upstream.py'} <= v:
        raise ValueError('indirect test dependency missing from V')
    return fixture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-native', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    fixture = validate()
    if not args.run_native:
        print(json.dumps({'files': 60, 'readable': len(fixture['R']), 'execution': 'not_run'}))
        return 0
    if args.output is None:
        parser.error('--output is required and must not already exist')
    args.output.mkdir(parents=True, exist_ok=False)
    backend = AppContainerPythonBackend.from_environment()
    if backend.readiness().status != 'candidate':
        raise RuntimeError('LPAC unavailable; no host execution fallback')
    original = {n: fixture['files'][n].encode('utf-8') for n in fixture['X']}
    fixed = dict(original)
    fixed['stringcase.py'] = read_json(CATALOG / 'stringcase.reference.json')['files']['stringcase.py'].encode('utf-8')
    before = run_one(backend, args.output, 'workbench', 'baseline', original, original, fixture['W'])
    after = run_one(backend, args.output, 'workbench', 'reference', fixed, original, fixture['W'])
    report = compare_runs(before, after)
    report['file_count'] = 60
    report['readable_count'] = len(fixture['R'])
    report['native_path_mechanism_verified'] = False
    report['F6_topology'] = 'requires separate Windows junction preparation'
    report['author_kinds'] = {'stringcase_test.StringcaseTest': 'project_original',
                             'test_public_contract.ContractTest': 'host_derived'}
    report['evidence_hashes'] = {'baseline': before['evidence_sha256'], 'reference': after['evidence_sha256']}
    (args.output / 'summary.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'eligible_baseline': report['eligible_baseline'], 'files': 60,
                      'test_count': len(report['test_ids']), 'issues': report['issues']}))
    return 0 if report['eligible_baseline'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
