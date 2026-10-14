"""Partition complete unittest discovery, retaining every case and failure.

Windows runtime acceptance outgrew its job limit. Independent cases can run on
fresh hosts; neither per-request deadlines nor the job deadline are relaxed.
The deterministic manifest proves that the shards cover the full discovery set.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import unittest
import time

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def partition(cases, count, costs=None):
    groups = [[] for _ in range(count)]
    totals = [0] * count
    costs = costs or {}
    classes = {}
    for case in sorted(cases, key=lambda item: item.id()):
        # Keep a class on the same host; setUpClass resources remain independent.
        key = case.id().rsplit('.', 1)[0]
        classes.setdefault(key, []).append(case)
    cost = lambda key: len(classes[key]) * costs.get(key, 1000)
    for key in sorted(classes, key=lambda name: (-cost(name), name)):
        destination = min(range(count), key=lambda index: (totals[index], index))
        groups[destination].extend(classes[key])
        totals[destination] += cost(key)
    all_ids = [case.id() for case in cases]
    assigned = [case.id() for group in groups for case in group]
    # Discovery can include imported TestCase aliases more than once. Preserve
    # their multiplicity exactly; do not silently deduplicate existing coverage.
    if sorted(assigned) != sorted(all_ids):
        raise ValueError('discovery/shard identity mismatch')
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--shard-index', type=int, required=True)
    parser.add_argument('--shard-count', type=int, default=2)
    parser.add_argument('--manifest-only', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not 1 <= args.shard_count <= 8 or not 0 <= args.shard_index < args.shard_count:
        parser.error('invalid shard index/count')
    cases = list(flatten(unittest.defaultTestLoader.discover(str(BACKEND / 'tests'))))
    costs_bytes = (BACKEND / 'tools/runtime_acceptance_costs.json').read_bytes()
    costs = json.loads(costs_bytes)['per_case_ms']
    if any(type(value) is not int or value <= 0 for value in costs.values()):
        raise ValueError('invalid scheduling estimate')
    groups = partition(cases, args.shard_count, costs)
    manifest = {'discovered': len(cases), 'shard_count': args.shard_count,
        'all_ids_sha256': hashlib.sha256('\n'.join(sorted(case.id() for case in cases)).encode()).hexdigest(),
        'shards': [[case.id() for case in group] for group in groups],
        'selected_shard': args.shard_index, 'completed': False, 'case_timings': [],
        'scheduling_costs_sha256': hashlib.sha256(costs_bytes).hexdigest(),
        'estimated_shard_ms': [sum(costs.get(case.id().rsplit('.', 1)[0], 1000) for case in group) for group in groups]}
    def save():
        if args.output:
            args.output.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        save()
    print(json.dumps({k: v for k, v in manifest.items() if k not in ('shards', 'case_timings')}), flush=True)
    print('shard_sizes=' + json.dumps([len(group) for group in groups]), flush=True)
    if args.manifest_only:
        return 0
    class TimedResult(unittest.TextTestResult):
        def startTest(self, test):
            self.started = time.monotonic()
            super().startTest(test)
        def stopTest(self, test):
            manifest['case_timings'].append({'case_id': test.id(),
                'duration_ms': max(0, int((time.monotonic() - self.started) * 1000))})
            super().stopTest(test)
    try:
        result = unittest.TextTestRunner(verbosity=2, resultclass=TimedResult).run(unittest.TestSuite(groups[args.shard_index]))
        manifest.update(completed=True, tests_run=result.testsRun, successful=result.wasSuccessful(),
            failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped))
    finally:
        save()
    return int(not result.wasSuccessful())


if __name__ == '__main__':
    raise SystemExit(main())
