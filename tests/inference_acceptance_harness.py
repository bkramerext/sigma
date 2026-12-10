"""Offline migration acceptance oracle; never invokes an inference provider."""

import json
import sys
from pathlib import Path
from typing import Any, NamedTuple


class Attempt(NamedTuple):
    operation: str
    connection: str
    provider: str
    model: str
    principal: str
    project: str
    outcome: str
    spend: str
    accepted: bool
    dispatches: int


def attempt(
    operation: str,
    connection: str = "openai-a",
    provider: str = "openai",
    model: str = "legacy",
    **changes: Any,
) -> Attempt:
    fields: dict[str, Any] = dict(
        operation=operation,
        connection=connection,
        provider=provider,
        model=model,
        principal="user-a",
        project="project-a",
        outcome="completed",
        spend="known",
        accepted=True,
        dispatches=1,
    )
    fields.update(changes)
    return Attempt(**fields)


def rejected(operation: str, outcome: str, **changes: Any) -> Attempt:
    return attempt(operation, outcome=outcome, spend="not_charged", accepted=False, **changes)


def uncertain(operation: str, outcome: str) -> Attempt:
    return attempt(operation, outcome=outcome, spend="unknown_held", accepted=False)


# Names, IDs and models here are invented fixture labels, not provider catalog data.
# One row represents an entire logical operation, including all attempted dispatches.
CASES = {
    "mixed_session": (
        attempt("investigator"),
        attempt("skeptic", "vertex-a", "vertex", "fixture-gemini"),
    ),
    "same_provider_two_connections": (
        attempt("first", "vertex-a", "vertex", "fixture-gemini"),
        attempt("second", "vertex-b", "vertex", "fixture-gemini"),
    ),
    "account_isolation": (
        rejected("foreign_account", "denied", principal="user-b", dispatches=0),
    ),
    "project_isolation": (
        rejected("foreign_project", "denied", project="project-b", dispatches=0),
    ),
    "foreign_opaque_continuation": (
        rejected("foreign_continuation", "denied", dispatches=0),
    ),
    "explicit_connection_unavailable": (
        rejected("unavailable", "denied", dispatches=0),
    ),
    "http_429": (rejected("throttle", "throttled"),),
    "http_404": (rejected("missing_model", "unavailable"),),
    "timeout": (uncertain("timeout", "timeout"),),
    "stream_interrupted": (uncertain("stream", "interrupted"),),
    "cancel_before_dispatch": (rejected("cancel", "cancelled", dispatches=0),),
    "cancel_after_dispatch": (uncertain("cancel", "cancelled"),),
    "invalid_structured_output": (
        attempt("invalid", outcome="invalid_output", accepted=False),
    ),
    "ambiguous_resume": (uncertain("resume", "interrupted"),),
    "accepted_resume": (attempt("resume"),),
}


def verify(case: str, observed: object) -> None:
    """Compare independent adapter/ledger observations, never raw credentials or bodies."""
    if case not in CASES:
        raise AssertionError("Unknown acceptance case")
    if not isinstance(observed, list):
        raise AssertionError("Observation must be a list of logical operations")
    expected = CASES[case]
    if len(observed) != len(expected):
        raise AssertionError("Missing or additional operation")
    for index, (actual, wanted) in enumerate(zip(observed, expected, strict=True)):
        target = wanted._asdict()
        if not isinstance(actual, dict) or set(actual) != set(target):
            raise AssertionError(f"Operation {index}: unexpected observation fields")
        for key, value in target.items():
            if type(actual[key]) is not type(value) or actual[key] != value:
                # Report field names only: a broken adapter might emit secrets.
                raise AssertionError(f"Operation {index}: mismatch in {key}")


def self_test() -> None:
    """Verify the oracle rejects mutations; this is NOT a production adapter test."""
    mutations = 0
    for case, rows in CASES.items():
        clean = [row._asdict() for row in rows]
        verify(case, clean)
        for index, row in enumerate(clean):
            for key, value in row.items():
                changed = [dict(item) for item in clean]
                if type(value) is bool:
                    changed[index][key] = not value
                elif type(value) is int:
                    changed[index][key] = value + 1
                else:
                    changed[index][key] = "wrong"
                try:
                    verify(case, changed)
                except AssertionError:
                    mutations += 1
                else:
                    raise AssertionError(f"Mutation passed: {case}/{key}")
        for bad in ([], clean + clean, [{**clean[0], "extra": "forbidden"}] + clean[1:]):
            try:
                verify(case, bad)
            except AssertionError:
                mutations += 1
            else:
                raise AssertionError(f"Malformed evidence passed: {case}")
    print(f"PASS acceptance oracle: {len(CASES)} scenarios, {mutations} rejected mutations")


def main() -> None:
    if sys.argv[1:] == ["--self-test"]:
        self_test()
    elif len(sys.argv) == 3:
        verify(sys.argv[1], json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")))
        print("PASS supplied observation matches the selected fixture contract")
    else:
        raise SystemExit("Usage: inference_acceptance_harness.py --self-test | CASE TRACE.json")


if __name__ == "__main__":
    main()
