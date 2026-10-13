"""A runtime manifest must preserve discovery multiplicity and every failure."""
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.run_runtime_acceptance import partition


class RuntimeShardTests(unittest.TestCase):
    def test_partition_preserves_duplicate_occurrences_and_all_classes(self):
        class First(unittest.TestCase):
            def test_one(self):
                pass
            def test_two(self):
                pass
        class Second(unittest.TestCase):
            def test_three(self):
                pass
        cases = [First('test_one'), First('test_one'), First('test_two'), Second('test_three')]
        groups = partition(cases, 2)
        self.assertEqual(sorted(case.id() for case in cases), sorted(case.id() for group in groups for case in group))
        self.assertEqual(1, sum(any(isinstance(case, First) for case in group) for group in groups))
        self.assertEqual([[case.id() for case in group] for group in groups],
                         [[case.id() for case in group] for group in partition(list(reversed(cases)), 2)])
