"""Admission checks use pinned data, never import the vendored projects."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.repository_baseline_preflight import compare_runs, execution_files, verify_catalog
from tools.repository_fixture_preflight import validate
from runtime.runner_evidence import evidence_archive
import json


def result(statuses):
    return {'verifier_passed': True, 'simulation': False, 'native': {'executed': True},
            'tests_passed': all(s == 'passed' for s in statuses),
            'test_cases': {'truncated': False, 'cases': [
                {'name': 'upstream.test_' + str(i), 'status': s} for i, s in enumerate(statuses)]}}


class RepositoryBaselineTests(unittest.TestCase):
    def test_committed_preparation_evidence_hashes_and_original_test_ids(self):
        root = Path(__file__).resolve().parents[2] / 'docs/baselines/phase3-preparation'
        for project in ('stringcase', 'cachetools', 'xmltodict', 'workbench'):
            records = []
            for mode in ('baseline', 'reference'):
                job = root / (project + '-' + mode)
                evidence = json.loads((job / 'control/evidence.json').read_bytes())
                self.assertTrue(evidence_archive(job, evidence['evidence_sha256']))
                records.append(evidence)
            self.assertTrue(compare_runs(*records)['eligible_baseline'], project)

    def test_frozen_workbench_has_scope_separation_and_original_oracle(self):
        fixture = validate()
        self.assertEqual(60, len(fixture['files']))
        self.assertGreaterEqual(len(fixture['R']), 40)
        self.assertEqual('project_original', fixture['independent_test_origin']['author_kind'])
        self.assertEqual('host_derived', fixture['supplementary_test_origin']['author_kind'])

    def test_catalogs_preserve_original_tests_in_reference_repair(self):
        for name in ('stringcase', 'cachetools', 'xmltodict'):
            with self.subTest(project=name):
                catalog, original, fixed = verify_catalog(name)
                changed = {p for p in original if original[p] != fixed[p]}
                self.assertEqual(set(catalog['writable']), changed)
                for p in catalog['protected']:
                    self.assertEqual(original[p], fixed[p])
                self.assertEqual(set(original), set(fixed))

    def test_eligible_baseline_does_not_claim_agent_execution(self):
        report = compare_runs(result(['passed', 'failure']), result(['passed', 'passed']))
        self.assertTrue(report['eligible_baseline'])
        self.assertFalse(report['model_executed'])
        self.assertFalse(report['phase3_main_flow_passed'])

    def test_incomplete_or_simulated_evidence_cannot_admit(self):
        for mutate in (
            lambda r: r.update(verifier_passed=False),
            lambda r: r.update(simulation=True),
            lambda r: r.update(native={'executed': False}),
            lambda r: r['test_cases'].update(truncated=True),
            lambda r: r['test_cases'].update(cases=[]),
            lambda r: r['test_cases']['cases'][0].update(status='skipped'),
            lambda r: r['test_cases']['cases'][0].update(status='expected_failure'),
            lambda r: r['test_cases']['cases'][0].update(name='changed-id'),
        ):
            baseline, fixed = result(['passed', 'failure']), result(['passed', 'passed'])
            mutate(fixed)
            self.assertFalse(compare_runs(baseline, fixed)['eligible_baseline'])

    def test_zero_multiple_failures_and_false_success_are_rejected(self):
        for statuses in ([], ['passed'], ['failure', 'error']):
            self.assertFalse(compare_runs(result(statuses), result(['passed', 'passed']))['eligible_baseline'])
        fixed = result(['passed', 'error'])
        fixed['tests_passed'] = True
        self.assertFalse(compare_runs(result(['passed', 'failure']), fixed)['eligible_baseline'])

    def test_scope_and_adapter_shadowing_fail_before_execution(self):
        catalog = {'files': {'test_a.py': 'pass', 'app.py': 'pass'}, 'adapters': {},
                   'writable': ['app.py'], 'protected': ['test_a.py']}
        reference = {'files': {'app.py': 'fixed'}}
        for mutate in (
            lambda c: c['adapters'].update({'app.py': 'replace original'}),
            lambda c: c['files'].update({'../escape.py': 'pass'}),
            lambda c: c['files'].update({'APP.py': 'pass'}),
            lambda c: c.update(writable=['test_a.py']),
            lambda c: c['files'].update({'tests/helper.py': 'pass'}),
        ):
            candidate = deepcopy(catalog)
            mutate(candidate)
            with self.assertRaises((ValueError, PermissionError)):
                execution_files(candidate, reference)


if __name__ == '__main__':
    unittest.main()
