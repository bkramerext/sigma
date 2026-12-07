"""Run disjoint research-session and paper test groups.

Preserve the original explicit test drivers and original test definitions.
The group selector only skips calls directly issued by the research-session
driver; nested test-to-test calls still execute normally. Paper integration
scenarios run in one intact group, without modifying their AST.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import sys
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter
from typing import Any
from unittest.mock import patch

import httpx

_EXPECTED_FAULT_LOGS = {
    "research_sessions": {
        "session.strategy_exception": 3,
        "session.worker_exception": 1,
        "session.recovered": 12,
    },
    "papers": {
        # Includes the deliberate legacy DEL compile failure exercised
        # before verifying Resume repairs the cached TeX without AI replay.
        # #1227 adds explicit recovery and rejected authorization diagnostics
        # for the real whitespace-stall fixtures in both storage formats.
        "paper.exception": 15,
        "paper.score_failed": 22,
        # #1183 deliberately injects one pre-commit capacity failure,
        # one post-replace fsync failure, and two uncertain-commit failures
        # with their fenced siblings. Each is asserted in its fixture.
        # #1227 adds two real SSE stalls and two simultaneous guard failures.
        "paper.section_failed": 16,
        "paper.provider_whitespace_stall": 2,
        "paper.checkpoint_progress_write_failed": 2,
        # #1224 injects one terminal timing metadata lock failure per storage
        # format; each fixture asserts the durable receipt still wins.
        "paper.final_elapsed_metadata_unavailable": 2,
        # Four deliberately failed section responses in the existing paper fixtures.
        "paper.section_response_failed": 4,
        "paper.validation_recovered": 1,
        # Editorial failure fixtures now expose Local/Document failure stages
        # with provider, pass, and fallback diagnostics for smoke-test triage.
        # Includes the timed-out Local review that preserves the prior batch.
        "paper.editorial_provider_failed": 4,
        "paper.editorial_pass_failed": 7,
        "paper.editorial_fallback": 7,
        "Detached paper generation failed: IndexError": 1,
        "Unexpected paper-generation failure type=IndexError": 1,
    },
}


@contextmanager
def _fixture_logs(suite: str, counts: dict[str, int] | None = None):
    """Capture only known fault-injection diagnostics; reject any new noisy error.

    Keep the complete unexpected record visible if a regression occurs. A changed
    failure-path count requires an explicit review instead of silently turning
    a new runtime error into green CI.
    """
    expected = _EXPECTED_FAULT_LOGS[suite]
    observed: dict[str, int] = {}
    unexpected: list[str] = []
    captured: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if record.levelno < logging.WARNING:
                return
            message = self.format(record)
            captured.append(message)
            detail = record.getMessage()
            kind = next(
                (key for key in expected if detail == key or detail.startswith(key + " ")),
                None,
            )
            if kind is None:
                unexpected.append(message)
            else:
                observed[kind] = observed.get(kind, 0) + 1

    handler = Capture(level=logging.WARNING)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    logger = logging.getLogger()
    logger.addHandler(handler)
    try:
        yield
        excess = {
            kind: (found, expected[kind])
            for kind, found in observed.items()
            if found > expected[kind]
        }
        if unexpected or excess:
            raise AssertionError(
                f"Unreviewed {suite} warning/error logs: {unexpected}; "
                f"fault-injection count over baseline: {excess}"
            )
        if counts is not None:
            counts.update(observed)
        if observed:
            summary = ", ".join(f"{key}={value}" for key, value in sorted(observed.items()))
            print(f"PASS expected fault-injection diagnostics captured: {summary}")
    except BaseException:
        for message in captured:
            print(message, file=sys.stderr)
        raise
    finally:
        logger.removeHandler(handler)


def _skip_unselected(name: str, original: Callable[..., Any]) -> Callable[..., Any]:
    """Skip only direct main() calls, retaining nested test helper behavior."""
    async_function = inspect.iscoroutinefunction(original)

    async def skipped_coroutine() -> None:
        return None

    def dispatch(*args: Any, **kwargs: Any) -> Any:
        frame = inspect.currentframe()
        caller = frame.f_back if frame is not None else None
        if caller is not None and caller.f_code.co_name in {"main", "main_part1"}:
            return skipped_coroutine() if async_function else None
        return original(*args, **kwargs)

    dispatch.__name__ = name
    return dispatch


def _time_selected(name: str, original: Callable[..., Any]) -> Callable[..., Any]:
    """Report truly slow scenarios, preserving async test execution and coverage."""
    if inspect.iscoroutinefunction(original):

        async def measured_async(*args: Any, **kwargs: Any) -> Any:
            start = perf_counter()
            try:
                return await original(*args, **kwargs)
            finally:
                duration = perf_counter() - start
                if duration >= 5:
                    print(f"TEST_DURATION {name} {duration:.1f}s", flush=True)

        measured_async.__name__ = name
        return measured_async

    def measured_sync(*args: Any, **kwargs: Any) -> Any:
        start = perf_counter()
        try:
            return original(*args, **kwargs)
        finally:
            duration = perf_counter() - start
            if duration >= 5:
                print(f"TEST_DURATION {name} {duration:.1f}s", flush=True)

    measured_sync.__name__ = name
    return measured_sync


def _record_direct_call(
    name: str, original: Callable[..., Any], calls: list[str]
) -> Callable[..., Any]:
    def dispatch(*args: Any, **kwargs: Any) -> Any:
        frame = inspect.currentframe()
        caller = frame.f_back if frame is not None else None
        if caller is not None and caller.f_code.co_name == "main":
            calls.append(f"{name}:{caller.f_lineno}")
        return original(*args, **kwargs)

    return dispatch


def run_split(
    name: str,
    count: int,
    part: int,
    *,
    paper: bool = False,
    half: int | None = None,
    case_group: str | None = None,
) -> None:
    if not 1 <= part <= count:
        raise ValueError(f"Invalid {name} part {part}/{count}")
    if case_group is not None and (
        name != "research_sessions"
        or part != 3
        or half not in (2, 3)
        or paper
        or case_group not in {"all", "heavy", "remaining"}
    ):
        raise ValueError("Unsupported experimental case group")
    calls: list[str] = []
    fault_counts: dict[str, int] = {}
    directory = Path(__file__).resolve().parent
    namespace: dict[str, Any] = {
        "__name__": f"_{name}_test_definitions",
        "__file__": str(directory / f"{name}.py"),
        "__package__": None,
    }
    assigned: dict[str, int] = {}
    # All definitions need to see the same globals. The original monolithic
    # files provided that property; each group still runs in its own process.
    for number in range(1, count + 1):
        path = directory / f"{name}_part{number}.py"
        source = path.read_text(encoding="utf-8")
        previous = {key: id(value) for key, value in namespace.items()}
        exec(compile(source, str(path), "exec"), namespace)  # noqa: S102
        for key, value in namespace.items():
            if (
                key.startswith("test_")
                and inspect.isfunction(value)
                and id(value) != previous.get(key)
            ):
                assigned[key] = number

    # CI can divide the unusually slow third research-session group into three
    # disjoint processes. Every definition is still executed exactly once, and
    # nested calls to other tests retain their original helper behavior.
    selected_half: set[str] | None = None
    if half is not None:
        if name != "research_sessions" or part != 3 or half not in (1, 2, 3):
            raise ValueError("Only research_sessions part 3 can be divided into thirds")
        group_names = [key for key, group in assigned.items() if group == part]
        assert len(group_names) >= 2
        heavy = {
            "test_three_strategies_reach_18_turns_each_after_transport_failure_at_turn_14": 2,
            "test_provider_limit_recovery_completes_full_v2_protocol": 3,
        }
        selected_half = {
            key for index, key in enumerate(group_names) if heavy.get(key, index % 3 + 1) == half
        }
        assert selected_half and len(selected_half) < len(group_names)
        if case_group is not None:
            heavy_names = {key for key, group in heavy.items() if group == half}
            if not heavy_names or not heavy_names <= selected_half:
                raise ValueError("Experimental heavy scenario is not in its original half")
            if case_group == "heavy":
                selected_half &= heavy_names
            elif case_group == "remaining":
                selected_half -= heavy_names
            if not selected_half:
                raise ValueError("Empty experimental case group")

    driver = directory / f"{name}_driver.py"
    exec(compile(driver.read_text(encoding="utf-8"), str(driver), "exec"), namespace)  # noqa: S102
    for key, group in assigned.items():
        if group != part or (selected_half is not None and key not in selected_half):
            namespace[key] = _skip_unselected(key, namespace[key])
        else:
            if os.environ.get("CI"):
                namespace[key] = _time_selected(key, namespace[key])
            if case_group is not None:
                namespace[key] = _record_direct_call(key, namespace[key], calls)
    assert sum(group == part for group in assigned.values()) > 0
    if not paper:
        with _fixture_logs(name, fault_counts if case_group is not None else None):
            namespace["main"](part)
    else:
        # Preserve the entire former main() integration scenario as one
        # independent unit; the standalone cases run in the other unit.
        papers = namespace["papers"]
        real_client = httpx.AsyncClient

        def offline_async_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
            if "transport" not in kwargs:
                kwargs["transport"] = httpx.MockTransport(
                    lambda _request: httpx.Response(
                        503,
                        json={"error": {"code": "offline_test_fixture", "message": "offline"}},
                    )
                )
            return real_client(*args, **kwargs)

        httpx.AsyncClient = offline_async_client  # type: ignore[assignment]
        try:
            with (
                _fixture_logs(name),
                patch.object(
                    papers, "_publication_compiler_has_writing_headroom", return_value=False
                ),
            ):
                namespace["main_part1"]()
                if part == 2:
                    namespace["main_part2"]()
        finally:
            httpx.AsyncClient = real_client
    label = (
        f" group {half}/3 ({len(selected_half)} definitions)" if selected_half is not None else ""
    )
    if case_group is not None:
        if not calls or len(calls) != len(set(calls)):
            raise AssertionError("Empty or ambiguous direct scenario inventory")
        print(
            "SIGMA_SERIAL_CASES "
            + json.dumps(
                {
                    "group": case_group,
                    "ids": calls,
                    "fault_counts": fault_counts,
                    "fault_limits": _EXPECTED_FAULT_LOGS[name],
                },
                sort_keys=True,
            ),
            flush=True,
        )
    print(f"PASS {name}: part {part}/{count}{label}")


if __name__ == "__main__":
    raise SystemExit("Use the individual *_partN.py entrypoints")
