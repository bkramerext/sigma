"""Opt-in serial-suite grouping for the offline CI experiment.

Normal test entrypoints retain their full original coverage. Experimental
unittest groups preserve complete module/class fixtures and native ordering.
"""

from __future__ import annotations

import argparse
import json
import unittest
from collections import Counter
from types import ModuleType
from typing import Any


def script_group(groups: tuple[str, ...]) -> str | None:
    parser = argparse.ArgumentParser()
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--ci-groups", action="store_true")
    selection.add_argument("--ci-group", choices=("all", *groups), default="all")
    args = parser.parse_args()
    if args.ci_groups:
        print("SIGMA_SERIAL_GROUPS " + json.dumps(list(groups)), flush=True)
        return None
    return args.ci_group


_ARCHITECTURE_MODULES = (
    "test_rq_public_pilot_registry",
    "test_rq_bounded_arm_integration",
    "test_rq_campaign_budget",
    "test_rq_general_case_protocol",
    "test_rq_historical_input",
    "test_rq_historical_restore",
    "test_rq_live_calibration",
    "test_rq_live_integration",
    "test_rq_local_empirical",
    "test_rq_campaign_external_output",
    "test_rq_supervisor_fault_integration",
)


def _flatten(group: unittest.TestSuite) -> list[unittest.TestCase]:
    if type(group) is not unittest.TestSuite:
        raise ValueError("Custom suite execution semantics cannot be split")
    cases: list[unittest.TestCase] = []
    for item in group:
        if isinstance(item, unittest.TestSuite):
            cases.extend(_flatten(item))
        elif isinstance(item, unittest.TestCase):
            cases.append(item)
        else:
            raise ValueError("Unsupported test node")
    return cases


def architecture_groups(module: ModuleType) -> dict[str, list[unittest.TestCase]]:
    # Invoke the original load_tests hook once, exactly as unittest.main does.
    loader = unittest.TestLoader()
    cases = _flatten(loader.loadTestsFromModule(module))
    ids = [case.id() for case in cases]
    if not cases or loader.errors or len(ids) != len(set(ids)):
        raise ValueError("Incomplete or duplicate architecture test discovery")
    groups: dict[str, list[unittest.TestCase]] = {}
    previous = None
    for case in cases:
        owner = type(case).__module__
        group = "architecture" if owner == module.__name__ else owner
        if group != previous and group in groups:
            raise ValueError("Noncontiguous module fixtures cannot be split")
        groups.setdefault(group, []).append(case)
        previous = group
    if tuple(groups) != ("architecture", *_ARCHITECTURE_MODULES):
        raise ValueError("Architecture load_tests inventory changed; review grouping")
    return groups


def architecture_main(module: ModuleType, argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--ci-groups", action="store_true")
    selection.add_argument("--ci-group", choices=("all", "architecture", *_ARCHITECTURE_MODULES))
    args = parser.parse_args(argv)
    groups = architecture_groups(module)
    if args.ci_groups:
        print(
            "SIGMA_SERIAL_GROUPS "
            + json.dumps({key: [case.id() for case in cases] for key, cases in groups.items()}),
            flush=True,
        )
        return 0
    cases = (
        [case for group in groups.values() for case in group]
        if args.ci_group == "all"
        else groups[args.ci_group]
    )
    actual: list[str] = []

    class RecordingResult(unittest.TextTestResult):
        def startTest(self, test: unittest.TestCase) -> None:
            actual.append(test.id())
            super().startTest(test)

    class RecordingRunner(unittest.TextTestRunner):
        def _makeResult(self) -> RecordingResult:
            # The runner owns the concrete stream wrapper; the public
            # resultclass callable accepts the wider stream protocol.
            return RecordingResult(
                self.stream, self.descriptions, self.verbosity, durations=self.durations
            )

    result = RecordingRunner(verbosity=2).run(unittest.TestSuite(cases))
    print(
        "SIGMA_SERIAL_CASES "
        + json.dumps(
            {
                "group": args.ci_group,
                "ids": actual,
                "ran": result.testsRun,
                "outcome_ids": {
                    "skipped": sorted(test.id() for test, _ in result.skipped),
                    "failures": sorted(test.id() for test, _ in result.failures),
                    "errors": sorted(test.id() for test, _ in result.errors),
                    "expected_failures": sorted(test.id() for test, _ in result.expectedFailures),
                    "unexpected_successes": sorted(
                        test.id() for test in result.unexpectedSuccesses
                    ),
                },
            },
            sort_keys=True,
        ),
        flush=True,
    )
    return 0 if result.wasSuccessful() and actual == [case.id() for case in cases] else 1


def verify_session_partition(
    baseline: dict[str, Any], heavy: dict[str, Any], remaining: dict[str, Any]
) -> None:
    """Validate the original direct-driver inventory and aggregate fault cap.

    A split arm is ineligible unless its two successful process manifests
    collectively preserve the original group. Per-process fault caps alone
    would incorrectly permit twice the existing warning/error budget.
    """

    def ids(manifest: dict[str, Any], group: str) -> list[str]:
        value = manifest.get("ids")
        if (
            manifest.get("group") != group
            or not isinstance(value, list)
            or not value
            or not all(isinstance(item, str) and item for item in value)
            or len(value) != len(set(value))
        ):
            raise ValueError("Missing, duplicate or malformed direct scenario IDs")
        return value

    expected = ids(baseline, "all")
    observed = ids(heavy, "heavy") + ids(remaining, "remaining")
    if Counter(expected) != Counter(observed):
        raise ValueError("Split research-session inventory differs from native group")
    limits = baseline.get("fault_limits")
    if (
        not isinstance(limits, dict)
        or not limits
        or not all(
            isinstance(key, str) and type(value) is int and value >= 0
            for key, value in limits.items()
        )
    ):
        raise ValueError("Malformed native fault limits")
    combined: Counter[str] = Counter()
    for manifest in (baseline, heavy, remaining):
        counts = manifest.get("fault_counts")
        if manifest.get("fault_limits") != limits or not isinstance(counts, dict):
            raise ValueError("Missing or inconsistent fault-limit evidence")
        for name, count in counts.items():
            if name not in limits or type(count) is not int or not 0 <= count <= limits[name]:
                raise ValueError("Invalid fault diagnostic count")
        if manifest is not baseline:
            combined.update(counts)
    if any(count > limits[name] for name, count in combined.items()):
        raise ValueError("Combined fault diagnostics exceed original group budget")
