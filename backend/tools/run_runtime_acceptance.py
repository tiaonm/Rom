"""Partition complete unittest discovery, retaining every case and failure.

Windows runtime acceptance outgrew its job limit. Independent cases can run on
two fresh hosts; neither per-request deadlines nor the job deadline are relaxed.
The deterministic manifest proves that the shards cover the full discovery set.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import unittest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def partition(cases, count):
    groups = [[] for _ in range(count)]
    classes = {}
    for case in sorted(cases, key=lambda item: item.id()):
        # Keep a class on the same host; setUpClass resources remain independent.
        key = case.id().rsplit('.', 1)[0]
        classes.setdefault(key, []).append(case)
    for key in sorted(classes, key=lambda name: (-len(classes[name]), name)):
        destination = min(range(count), key=lambda index: (len(groups[index]), index))
        groups[destination].extend(classes[key])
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
    groups = partition(cases, args.shard_count)
    manifest = {'discovered': len(cases), 'shard_count': args.shard_count,
        'all_ids_sha256': hashlib.sha256('\n'.join(sorted(case.id() for case in cases)).encode()).hexdigest(),
        'shards': [[case.id() for case in group] for group in groups],
        'selected_shard': args.shard_index}
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in manifest.items() if k != 'shards'}), flush=True)
    print('shard_sizes=' + json.dumps([len(group) for group in groups]), flush=True)
    if args.manifest_only:
        return 0
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(groups[args.shard_index]))
    return int(not result.wasSuccessful())


if __name__ == '__main__':
    raise SystemExit(main())
