"""Coverage and fail-closed checks for opt-in serial suite partitions."""

from __future__ import annotations

import unittest
from unittest.mock import patch

import test_rq_architecture_profiles as architecture
from ci_serial_cases import architecture_groups, script_group, verify_session_partition


class SerialCaseTests(unittest.TestCase):
    def test_architecture_groups_preserve_original_load_tests_order(self):
        loader = unittest.TestLoader()

        def ids(suite):
            found = []
            for item in suite:
                if isinstance(item, unittest.TestSuite):
                    found.extend(ids(item))
                else:
                    found.append(item.id())
            return found

        native = ids(loader.loadTestsFromModule(architecture))
        groups = architecture_groups(architecture)
        split = [case.id() for group in groups.values() for case in group]
        self.assertFalse(loader.errors)
        self.assertEqual(native, split)
        self.assertEqual(len(native), len(set(native)))
        self.assertEqual(len(groups), 12)
        self.assertTrue(all(groups.values()))
        for name, cases in groups.items():
            owner = architecture.__name__ if name == "architecture" else name
            self.assertTrue(all(type(case).__module__ == owner for case in cases))

    def test_native_and_explicit_group_selection(self):
        with patch("sys.argv", ["script"]):
            self.assertEqual(script_group(("heavy", "remaining")), "all")
        with patch("sys.argv", ["script", "--ci-group", "heavy"]):
            self.assertEqual(script_group(("heavy", "remaining")), "heavy")
        with (
            patch("sys.argv", ["script", "--ci-group", "unknown"]),
            self.assertRaises(SystemExit),
        ):
            script_group(("heavy", "remaining"))

    def test_session_partition_requires_exact_union_and_original_fault_budget(self):
        limits = {"session.recovered": 2}
        base = {
            "group": "all",
            "ids": ["heavy:101", "light:105", "light:109"],
            "fault_limits": limits,
            "fault_counts": {"session.recovered": 2},
        }
        heavy = {
            **base,
            "group": "heavy",
            "ids": ["heavy:101"],
            "fault_counts": {"session.recovered": 1},
        }
        remaining = {
            **base,
            "group": "remaining",
            "ids": ["light:105", "light:109"],
            "fault_counts": {"session.recovered": 1},
        }
        verify_session_partition(base, heavy, remaining)
        for broken in (
            {**remaining, "ids": ["light:105"]},
            {**remaining, "ids": ["heavy:101", "light:105", "light:109"]},
            {**remaining, "ids": ["light:105", "light:105"]},
            {**remaining, "fault_counts": {"session.recovered": 2}},
            {**remaining, "fault_counts": {"unknown": 1}},
            {**remaining, "fault_counts": {"session.recovered": True}},
            {**remaining, "fault_limits": {"session.recovered": 3}},
        ):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                verify_session_partition(base, heavy, broken)


if __name__ == "__main__":
    unittest.main()
