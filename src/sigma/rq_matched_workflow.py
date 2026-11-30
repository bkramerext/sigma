"""Local, provider-free matched experiment workflow.

No command starts a research Session, dispatches a provider or authenticates
a custodian. Only trusted locally captured admissions/results are accepted.
Use a private directory outside the repository; never commit packets or logs.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from sigma.rq_matched_comparator import (
    freeze_comparator,
    replay_comparator,
    scientific_starting_input,
)
from sigma.rq_matched_review import compare_runs, make_packet
from sigma.rq_matched_runs import freeze_protocol

MAX_FILE_BYTES = 32 * 1024 * 1024


def _load(path: str) -> Any:
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("Private workflow input exceeds the size bound")
    return json.loads(raw)


def _write(path: str, value: Any) -> None:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("Private workflow output exceeds the size bound")
    # Exclusive create, owner-only permissions; no accidental overwrite.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(raw)


def execute(action: str, spec: dict[str, Any]) -> dict[str, Any]:
    """Explicit local JSON operation; every comparison is recomputed."""
    if action == "register":
        return freeze_protocol(
            _load(spec["admission"]),
            case_sha256=spec["case_sha256"],
            starting_state_sha256=spec["starting_state_sha256"],
            access_sha256=spec["access_sha256"],
            arms=spec["arms"],
            seeds=spec["seeds"],
            reviewer_seed=spec["reviewer_seed"],
        )
    protocol = _load(spec["protocol"])
    digest = spec["expected_protocol_sha256"]
    if action == "packet":
        return make_packet(
            protocol,
            expected_protocol_sha256=digest,
            arm=spec["arm"],
            seed=spec["seed"],
            admission=_load(spec["admission"]),
            result=_load(spec["result"]),
        )
    if action == "compare":
        trials = [
            {
                "envelope": _load(row["envelope"]),
                "admission": _load(row["admission"]),
                "result": _load(row["result"]),
                "assessments": _load(row["assessments"]),
                "reviewer_id": row["reviewer_id"],
                "reviewer_packet_sha256": row["reviewer_packet_sha256"],
            }
            for row in spec["trials"]
        ]
        return compare_runs(
            protocol,
            digest,
            trials,
            case=_load(spec["case"]) if "case" in spec else None,
        )
    if action == "comparator-plan":
        admission = _load(spec["admission"])
        starting_input = scientific_starting_input(admission)
        return {
            "starting_input": starting_input,
            "plan": freeze_comparator(
                protocol,
                digest,
                admission,
                kind=spec["kind"],
                sample_count=spec["sample_count"],
                starting_input=starting_input,
            ),
        }
    if action == "comparator-replay":
        envelope = _load(spec["comparator"])
        if envelope["plan"]["protocol_sha256"] != digest or protocol["sha256"] != digest:
            raise ValueError("Comparator plan differs from registered protocol")
        return replay_comparator(
            envelope["plan"],
            spec["expected_plan_sha256"],
            envelope["starting_input"],
            _load(spec["samples"]),
        )
    raise ValueError("Unknown offline workflow operation")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=("register", "packet", "compare", "comparator-plan", "comparator-replay"),
    )
    parser.add_argument("--spec", required=True, help="Private local JSON operation specification")
    parser.add_argument("--out", required=True, help="New private local output file")
    args = parser.parse_args(argv)
    try:
        result = execute(args.action, _load(args.spec))
        _write(args.out, result)
    except (KeyError, ValueError, TypeError, OSError):
        # Exception messages could include private material; never print it.
        parser.exit(2, "Offline operation rejected; inspect local inputs and output path.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
