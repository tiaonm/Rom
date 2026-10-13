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

    def test_measured_costs_balance_class_work_without_losing_short_cases(self):
        class Slow(unittest.TestCase):
            def test_one(self):
                pass
        class Fast(unittest.TestCase):
            def test_one(self):
                pass
        slow, fast = Slow('test_one'), Fast('test_one')
        cases = [slow, slow, fast, fast, fast, fast]
        groups = partition(cases, 2, {slow.id().rsplit('.', 1)[0]: 10000, fast.id().rsplit('.', 1)[0]: 1})
        self.assertEqual(2, len(groups[0]))
        self.assertEqual(4, len(groups[1]))
        self.assertEqual(sorted(case.id() for case in cases), sorted(case.id() for g in groups for case in g))
