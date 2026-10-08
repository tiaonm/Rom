"""Prepare pinned evaluation inputs; never run downloaded code in the host.

This is an offline development tool for the three reviewed fixture catalogs,
not the repository-agent runtime or an Intake/Grant implementation. Native
execution requires --run-native and uses the existing fixed LPAC backend.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import threading
import uuid

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from domain.execution_manifest import ExecutionManifest
from domain.sandbox import relative_file
from runtime.appcontainer_backend import AppContainerPythonBackend, checked_tree
from runtime.python_runner_verifier import verify_result
from runtime.runner_evidence import persist_evidence

CATALOG = BACKEND / 'tests/fixtures/repository_agent'
PROJECTS = ('stringcase', 'cachetools', 'xmltodict')


def sha256(value):
    return hashlib.sha256(value).hexdigest()


def read_json(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate key')
            result[key] = value
        return result
    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique)


def execution_files(catalog, reference):
    """Only reviewed Python files; licenses remain in the source catalog."""
    files = dict(catalog['files'])
    if set(files) & set(catalog['adapters']):
        raise ValueError('adapter shadows original file')
    files.update(catalog['adapters'])
    for name in files:
        relative_file(name)
    if len(files) > 128 or sum(len(v.encode('utf-8')) for v in files.values()) > 512 * 1024:
        raise ValueError('snapshot exceeds profile limit')
    if len({p.casefold() for p in files}) != len(files):
        raise ValueError('case collision')
    protected, writable = set(catalog['protected']), set(catalog['writable'])
    if not protected or not 1 <= len(writable) <= 4 or protected & writable:
        raise ValueError('invalid protected/write sets')
    if not protected | writable <= files.keys():
        raise ValueError('unknown protected/write file')
    if set(reference['files']) != writable:
        raise ValueError('reference repair must touch exactly declared W')
    if any(not n.endswith('.py') for n in protected | writable):
        raise ValueError('non-Python execution input')
    if any(not n.startswith(('tests/', 'test_')) and n.endswith('_test.py')
           and n not in protected for n in files):
        raise ValueError('unprotected original tests')
    for name, content in files.items():
        if name.startswith(('tests/', 'test_')) and name not in protected:
            raise ValueError('unprotected test dependency')
        if not isinstance(content, str):
            raise ValueError('non-text catalog entry')
    original = {n: s.encode('utf-8') for n, s in files.items() if n.endswith('.py')}
    fixed = dict(original)
    fixed.update({n: s.encode('utf-8') for n, s in reference['files'].items()})
    return original, fixed


def verify_catalog(project):
    if project not in PROJECTS:
        raise ValueError('unknown pinned project')
    catalog = read_json(CATALOG / (project + '.json'))
    reference = read_json(CATALOG / (project + '.reference.json'))
    lock = read_json(CATALOG / 'catalog.lock.json')[project]
    for name, path in [('catalog', CATALOG / (project + '.json')),
                       ('reference', CATALOG / (project + '.reference.json'))]:
        # Canonical JSON keeps Git CRLF checkout settings out of the digest.
        digest = sha256(json.dumps(read_json(path), ensure_ascii=False, sort_keys=True,
                                  separators=(',', ':')).encode('utf-8'))
        if digest != lock[name + '_sha256']:
            raise ValueError('frozen catalog changed: ' + project + '/' + name)
    original, fixed = execution_files(catalog, reference)
    return catalog, original, fixed


def run_one(backend, directory, project, label, files, baseline, writable):
    job = directory / (project + '-' + label)
    job.mkdir()
    for folder, entries in [('input', baseline), ('work', files)]:
        (job / folder).mkdir()
        for name, raw in entries.items():
            dest = job / folder / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open('xb') as stream:
                stream.write(raw)
    input_hashes = {n: sha256(raw) for n, raw in baseline.items()}
    work_hashes = {n: sha256(raw) for n, raw in files.items()}
    manifest = ExecutionManifest(task_id='p3-preparation-' + project, run_id=uuid.uuid4().hex,
        input_hashes=input_hashes, work_hashes=work_hashes, writable_files=tuple(writable),
        helper_sha256=backend.helper_sha256, runtime_sha256=backend.runtime_sha256)
    result = backend.execute_manifest(job, manifest, threading.Event())
    evidence = verify_result(manifest, result,
        input_unchanged=checked_tree(job / 'input') == input_hashes,
        work_unchanged=checked_tree(job / 'work') == work_hashes,
        original_scope_unchanged=checked_tree(job / 'input') == input_hashes)
    # This is fixture input preservation, never a claim about a user's source tree.
    evidence['preparation_only'] = True
    evidence['original_scope_meaning'] = 'isolated prepared input only'
    persist_evidence(job, evidence)
    return evidence


def compare_runs(baseline, fixed):
    issues = []
    for label, record in [('baseline', baseline), ('reference', fixed)]:
        report = record.get('test_cases') or {}
        if (not record.get('verifier_passed') or not record.get('native', {}).get('executed')
                or record.get('simulation') is not False):
            issues.append(label + ': isolation/execution unverified')
        if report.get('truncated') is not False or not report.get('cases'):
            issues.append(label + ': missing/truncated cases')
        if any(c['status'] in ('skipped', 'expected_failure', 'unexpected_success')
               for c in report.get('cases', [])):
            issues.append(label + ': skipped/xfail/unexpected success')
    before = baseline.get('test_cases') or {}
    after = fixed.get('test_cases') or {}
    before_ids = [c['name'] for c in before.get('cases', [])]
    after_ids = [c['name'] for c in after.get('cases', [])]
    if sorted(before_ids) != sorted(after_ids) or len(set(before_ids)) != len(before_ids):
        issues.append('test identity mismatch or duplicate')
    failures = [c['name'] for c in before.get('cases', []) if c['status'] in ('failure', 'error')]
    if len(failures) != 1:
        issues.append('baseline must have exactly one failing test')
    if not fixed.get('tests_passed') or any(c['status'] != 'passed' for c in after.get('cases', [])):
        issues.append('reference repair did not pass original tests')
    return {'eligible_baseline': not issues, 'issues': issues, 'test_ids': sorted(before_ids),
            'failing_tests': failures, 'model_executed': False,
            'phase3_main_flow_passed': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-native', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    inputs = {p: verify_catalog(p) for p in PROJECTS}
    if not args.run_native:
        print(json.dumps({'catalogs_verified': list(inputs), 'execution': 'not_run'}))
        return 0
    if args.output is None:
        parser.error('--output requires a new evidence directory')
    args.output.mkdir(parents=True, exist_ok=False)
    backend = AppContainerPythonBackend.from_environment()
    if backend.readiness().status != 'candidate':
        raise RuntimeError('fixed LPAC backend unavailable; no host fallback')
    summary = {}
    for project, (catalog, original, fixed) in inputs.items():
        baseline = run_one(backend, args.output, project, 'baseline', original, original, catalog['writable'])
        reference = run_one(backend, args.output, project, 'reference', fixed, original, catalog['writable'])
        summary[project] = compare_runs(baseline, reference)
        summary[project]['evidence'] = {label: {'path': project + '-' + label + '/control/evidence.json',
            'sha256': ev['evidence_sha256']} for label, ev in [('baseline', baseline), ('reference', reference)]}
        print(json.dumps({'project': project, 'eligible_baseline': summary[project]['eligible_baseline'],
            'test_count': len(summary[project]['test_ids']), 'issues': summary[project]['issues']}, ensure_ascii=False), flush=True)
    (args.output / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return 0 if all(v['eligible_baseline'] for v in summary.values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
