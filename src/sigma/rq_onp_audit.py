"""Private-local, read-only ONP obligation projection audit (#1006).

Use the exact ordered pre-attention ledger extracted from a frozen local
strategy/role boundary. No provider, project mutation, or scientific inference.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path
from typing import Any

from sigma.obligation_lifecycle import OPEN_STATES, STATES
from sigma.research_obligation_attention import (
    ATTENTION_V2,
    ATTENTION_VERSION,
    dispatch_projection,
)
from sigma.research_obligation_curation import curated_dispatch_rows, deterministic_curation

VERSION = "rq-onp-attention-audit-v1"


def _json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_bound(path: Path, expected: str) -> bytes:
    raw = path.read_bytes()
    if _digest(raw) != expected:
        raise ValueError("Private input digest mismatch")
    return raw


def _scope_status(row: dict[str, Any], project: str, strategy: str) -> str:
    if row.get("strategy_id", strategy) != strategy:
        raise ValueError("Cross-scope strategy row")
    refs = row.get("source_refs")
    if not isinstance(refs, list) or not refs:
        return "unknown"
    incomplete = False
    for ref in refs:
        if not isinstance(ref, dict):
            incomplete = True
            continue
        p, s = ref.get("project_id"), ref.get("strategy_id")
        if (isinstance(p, str) and p != project) or (isinstance(s, str) and s != strategy):
            raise ValueError("Cross-scope ledger row")
        if p != project or s != strategy:
            incomplete = True
    return "unknown" if incomplete else "known"


def audit_ledger(
    ledger: list[dict[str, Any]],
    *,
    project_id: str,
    strategy_id: str,
    active_limit: int = 48,
) -> dict[str, Any]:
    """Compare the same frozen rows, before final context/byte compaction.

    Legacy is the lifecycle-v1 capacity ordering at a matched limit, not a
    claim to reconstruct an earlier provider request or admission truncation.
    Curation-off is an evaluator-only deterministic ablation.
    """
    if not all(isinstance(x, str) and x for x in (project_id, strategy_id)):
        raise ValueError("Missing scope")
    if type(active_limit) is not int or not 1 <= active_limit <= 512:
        raise ValueError("Invalid attention limit")
    if not isinstance(ledger, list) or any(not isinstance(row, dict) for row in ledger):
        raise ValueError("Invalid ordered ledger")
    original = deepcopy(ledger)
    ids = [row.get("obligation_id") for row in ledger]
    if any(not isinstance(x, str) or not x for x in ids) or len(set(ids)) != len(ids):
        raise ValueError("Missing or duplicate obligation identity")
    for row in ledger:
        if not isinstance(row.get("status"), str) or row["status"] not in STATES:
            raise ValueError("Unknown or malformed scientific status")
        assumptions = row.get("scope_assumptions")
        if not isinstance(assumptions, list) or any(not isinstance(x, str) for x in assumptions):
            raise ValueError("Explicit scope assumptions required; do not infer an empty set")
    scopes = {
        row["obligation_id"]: _scope_status(row, project_id, strategy_id) for row in ledger
    }
    scope_counts = Counter(scopes.values())
    unknown_status = sum(row["status"] == "unknown" for row in ledger)
    incomplete_text = sum(row.get("text_complete") is not True for row in ledger)
    # Use the real validated v2 grouping as a common *conservative* reference
    # for coverage, not a ground-truth partition of all scientific obligations.
    reference = deterministic_curation(ledger, policy_version=ATTENTION_V2)
    _, reference_aliases = curated_dispatch_rows(ledger, reference, policy_version=ATTENTION_V2)
    open_ids = {row["obligation_id"] for row in ledger if row.get("status") in OPEN_STATES}
    reference_keys = {reference_aliases.get(x, x) for x in open_ids}
    protected_rows, _, _ = dispatch_projection(
        ledger, active_limit=active_limit, policy_version=ATTENTION_V2
    )
    protected = {row["obligation_id"] for row in protected_rows if row["attention_protected"]}

    def report(
        name: str,
        selected: list[dict[str, Any]],
        aliases: dict[str, str],
        groups: list[dict[str, Any]],
        diagnostic: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if any(scopes[x] != "known" for x in set(aliases) | set(aliases.values())):
            raise ValueError("Cannot certify an alias with unknown source scope")
        visible = {row["obligation_id"] for row in selected}
        represented = visible | {
            alias for alias, canonical in aliases.items() if canonical in visible
        }
        keys = {reference_aliases.get(x, x) for x in represented & open_ids}
        return {
            "arm": name,
            "selected_rows": len(selected),
            "omitted_original_rows": len(ledger) - len(visible),
            "groups": len(groups),
            "aliases": len(aliases),
            "group_verifications": dict(Counter(group["verification"] for group in groups)),
            "represented_open_rows": len(represented & open_ids),
            "reference_distinct_open_keys_covered": len(keys),
            "reference_distinct_open_keys_total": len(reference_keys),
            "protected_rows_visible": len(visible & protected),
            "protected_rows_missing": len(protected - visible),
            "projection_rows_json_bytes": _json_bytes(selected),
            "projection_with_diagnostics_json_bytes": (
                _json_bytes({"obligation_ledger": selected, "obligation_attention": diagnostic})
                if diagnostic is not None
                else None
            ),
            "full_provider_request_bytes": None,
            "active_before_wire_budget": (
                diagnostic["active_count_before_wire_budget"] if diagnostic is not None else None
            ),
        }

    priority = dict.fromkeys(OPEN_STATES, 0)
    priority.update({"addressed": 1, "superseded": 1, "retracted": 1, "unknown": 2})
    ordered = sorted(
        enumerate(ledger), key=lambda pair: (priority.get(pair[1]["status"], 2), -pair[0])
    )
    legacy_ids = {row["obligation_id"] for _, row in ordered[:active_limit]}
    arms = [
        report(
            "legacy_capacity_matched",
            [row for row in ledger if row["obligation_id"] in legacy_ids],
            {},
            [],
            None,
        )
    ]
    for version in (ATTENTION_VERSION, ATTENTION_V2):
        for enabled in (False, True):
            rows, aliases, groups = ledger, {}, []
            if enabled:
                checkpoint = deterministic_curation(ledger, policy_version=version)
                rows, aliases = curated_dispatch_rows(ledger, checkpoint, policy_version=version)
                groups = checkpoint["groups"]
            selected, _, diagnostic = dispatch_projection(
                rows, active_limit=active_limit, policy_version=version
            )
            arm = report(
                f"{version}/deterministic-{'on' if enabled else 'off'}",
                selected,
                aliases,
                groups,
                diagnostic,
            )
            if arm["protected_rows_missing"]:
                raise ValueError("Attention projection omitted a protected original")
            arms.append(arm)
    if ledger != original:
        raise ValueError("Audit mutated authoritative ledger")
    return {
        "version": VERSION,
        "ledger_rows": len(ledger),
        "open_rows": len(open_ids),
        "unknown_status_rows": unknown_status,
        "unknown_scope_rows": scope_counts["unknown"],
        "incomplete_text_rows": incomplete_text,
        "protected_rows": len(protected),
        "reference_groups": len(reference["groups"]),
        "reference_aliases": len(reference_aliases),
        "active_limit": active_limit,
        "arms": arms,
        "historical_wire_verified": False,
        "custody_verified": False,
        "model_curation_evaluated": False,
        "scientific_equivalence_complete": False,
        "confirmatory_eligible": False,
    }


def audit_private(
    snapshot_path: Path,
    snapshot_sha256: str,
    ledger_path: Path,
    ledger_sha256: str,
    *,
    active_limit: int = 48,
) -> dict[str, Any]:
    """Verify frozen local bytes; extraction correctness remains custodian-attested."""
    _read_bound(snapshot_path, snapshot_sha256)
    envelope = json.loads(_read_bound(ledger_path, ledger_sha256))
    if (
        not isinstance(envelope, dict)
        or envelope.get("snapshot_sha256") != snapshot_sha256
        or envelope.get("version") != VERSION
        or envelope.get("role") not in ("investigator", "skeptic")
        or type(envelope.get("cycle")) is not int
        or envelope["cycle"] < 1
        or not isinstance(envelope.get("session_id"), str)
        or not envelope["session_id"]
        or type(envelope.get("omitted_before_extraction")) is not int
        or envelope["omitted_before_extraction"] < 0
    ):
        raise ValueError("Invalid private ledger extraction envelope")
    result = audit_ledger(
        envelope["ledger"],
        project_id=envelope["project_id"],
        strategy_id=envelope["strategy_id"],
        active_limit=active_limit,
    )
    result["omitted_before_extraction"] = envelope["omitted_before_extraction"]
    # Private report only: hashes bind the exact inputs, not extraction/custody.
    result["snapshot_sha256"] = snapshot_sha256
    result["ledger_sha256"] = ledger_sha256
    result["snapshot_bytes_verified"] = True
    result["extraction_verified"] = False
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--snapshot-sha256", required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--ledger-sha256", required=True)
    parser.add_argument("--active-limit", type=int, default=48)
    args = parser.parse_args()
    try:
        result = audit_private(
            args.snapshot,
            args.snapshot_sha256,
            args.ledger,
            args.ledger_sha256,
            active_limit=args.active_limit,
        )
    except (OSError, ValueError, TypeError, KeyError):
        parser.exit(2, "Private input missing, invalid or inconsistent; no audit produced.\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
