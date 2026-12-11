"""Deterministic dispatch-only context access; no network or provider work."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, deque
from collections.abc import Callable, Mapping
from copy import deepcopy
from importlib import import_module
from importlib.util import find_spec
from typing import Any

MAX_HISTORY_REQUESTS = 4
MAX_HISTORY_RESULT_BYTES = 48_000
MAX_HISTORY_TOTAL_BYTES = 96_000

_STOP_WORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "have",
        "what",
        "which",
        "when",
        "where",
        "into",
        "about",
        "should",
        "would",
        "could",
        "current",
        "research",
        "question",
        "strategy",
        "investigate",
        "find",
    }
)


def relevance_terms(value: str) -> set[str]:
    return set(re.findall(r"[^\W_]{3,}", value[:16_000].casefold())) - _STOP_WORDS


def history_relevance(terms: set[str], artifact: dict[str, Any]) -> int:
    """Exact lexical overlap; not semantic equivalence or proof quality."""
    if not terms:
        return 0
    notes = [
        str(artifact.get(key, ""))[:8_000]
        for key in ("claim_or_question", "method", "assumptions", "objections", "open_obligations")
    ]
    return len(terms & relevance_terms(" ".join(notes)))


def _latest_artifact(record: dict[str, Any]) -> dict[str, Any] | None:
    return next(
        (
            row
            for row in reversed(record.get("artifacts", []))
            if isinstance(row, dict)
            and row.get("strategy_id", record.get("strategy_id")) == record.get("strategy_id")
        ),
        None,
    )


def _partial(row: dict[str, Any]) -> bool:
    return bool(
        row.get("extract_truncated_fields")
        or row.get("extract_complete") is False
        or row.get("reasoning_steps_omitted")
        or str(row.get("evidence_availability", "")).endswith("original_not_supplied")
        or row.get("investigator_output_extract_complete") is False
    )


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def attach_current_peer(
    context: dict[str, Any], record: dict[str, Any], role: str, cycle: int
) -> None:
    """Supply the complete saved peer output, never a lossy history summary."""
    peer = "investigator" if role == "skeptic" else "skeptic"
    access: dict[str, Any] = {"role": peer, "status": "not_yet_available"}
    if role == "skeptic":
        output = context.get("investigator_output")
        if isinstance(output, dict) and output and output.get("claim") and output.get("method"):
            access = {
                "role": peer,
                "status": "complete_saved_output_supplied",
                "field": "investigator_output",
                "step_id": context.get("investigator_step_id"),
            }
            if _partial(output) or context.get("investigator_output_extract_complete") is False:
                access["status"] = "partial_saved_output_supplied"
        else:
            access["status"] = "saved_peer_output_unavailable"
    else:
        latest = _latest_artifact(record)
        if latest is not None:
            output = latest.get("skeptic_output")
            if isinstance(output, dict) and output.get("response"):
                context["previous_skeptic_output"] = deepcopy(output)
                access = {
                    "role": peer,
                    "status": "complete_saved_output_supplied",
                    "field": "previous_skeptic_output",
                    "artifact_id": latest.get("id"),
                }
                if _partial(output):
                    access["status"] = "partial_saved_output_supplied"
            else:
                access["status"] = "saved_peer_output_unavailable"
        elif cycle > 1:
            access["status"] = "saved_peer_output_unavailable"
    context["current_peer_access"] = access
    context["context_manifest"]["current_peer_access"] = dict(access)


def deduplicate_dispatch_notes(context: dict[str, Any]) -> None:
    """Deduplicate exact derived lists; retain original attribution and live peer output."""
    removed = 0
    for field in ("prior_artifacts", "prior_session_findings", "other_strategy_evidence"):
        for row in context.get(field, []):
            if (
                not isinstance(row, dict)
                or row.get("retrieval_requested")
                or row.get("current_peer_argument")
            ):
                continue
            for key in ("assumptions", "definitions", "objections", "open_obligations"):
                values = row.get(key)
                if (
                    key in row.get("extract_truncated_fields", [])
                    or not isinstance(values, list)
                    or not all(isinstance(value, str) for value in values)
                ):
                    continue
                unique = list(dict.fromkeys(values))
                removed += len(values) - len(unique)
                row[key] = unique
    if removed:
        context["context_manifest"]["exact_duplicate_history_notes_removed"] = removed

    # Drop only byte-identical duplicate rows, never two IDs or two versions
    # with identical-looking text. The frozen originals and attribution remain.
    duplicate_rows = 0
    for field in (
        "uploaded_project_evidence",
        "methodology_source_material",
        "retrieved_source_passages",
    ):
        rows = context.get(field)
        if not isinstance(rows, list):
            continue
        seen: set[str] = set()
        kept = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                kept.append(row)
                continue
            exact = json.dumps(row, ensure_ascii=False, sort_keys=True)
            if exact in seen:
                duplicate_rows += 1
            else:
                seen.add(exact)
                kept.append(row)
        context[field] = kept
    if duplicate_rows:
        context["context_manifest"]["exact_duplicate_source_rows_removed"] = duplicate_rows


def pool_dispatch_notes(context: dict[str, Any]) -> None:
    """Pool repeated exact derived notes; never alter full arguments or source records."""
    previous = context.pop("dispatch_note_text_pool", {})
    if isinstance(previous, dict):
        for field in ("prior_artifacts", "prior_session_findings", "other_strategy_evidence"):
            for row in context.get(field, []):
                if not isinstance(row, dict):
                    continue
                for key in ("assumptions", "definitions", "objections", "open_obligations"):
                    values = row.get(key)
                    if not isinstance(values, list):
                        continue
                    for index, value in enumerate(values):
                        if (
                            isinstance(value, dict)
                            and set(value) == {"$sigma_text"}
                            and isinstance(value["$sigma_text"], str)
                            and isinstance(original := previous.get(value["$sigma_text"]), str)
                        ):
                            values[index] = original
    occurrences: dict[str, list[tuple[list[Any], int]]] = {}
    for field in ("prior_artifacts", "prior_session_findings", "other_strategy_evidence"):
        for row in context.get(field, []):
            if (
                not isinstance(row, dict)
                or row.get("retrieval_requested")
                or row.get("current_peer_argument")
                or row.get("evidence_availability") == "pointer_only_original_not_supplied"
                or not any(
                    isinstance(row.get(key), str) and row[key].strip()
                    for key in ("claim_or_question", "method")
                )
            ):
                continue
            for key in ("assumptions", "definitions", "objections", "open_obligations"):
                values = row.get(key)
                if isinstance(values, list) and key not in row.get("extract_truncated_fields", []):
                    for index, value in enumerate(values):
                        if isinstance(value, str) and len(value.encode("utf-8")) >= 100:
                            occurrences.setdefault(value, []).append((values, index))
    pool = {}
    for value, positions in occurrences.items():
        if len(positions) < 2:
            continue
        identifier = f"N{len(pool) + 1}"
        reference = {"$sigma_text": identifier}
        old_bytes = len(json.dumps(value, ensure_ascii=False).encode("utf-8")) * len(positions)
        new_bytes = len(json.dumps(reference).encode()) * len(positions) + len(
            json.dumps({identifier: value}, ensure_ascii=False).encode("utf-8")
        )
        if old_bytes <= new_bytes:
            continue
        pool[identifier] = value
        for values, index in positions:
            values[index] = dict(reference)
    if pool:
        context["dispatch_note_text_pool"] = pool
    if pool or previous:
        context["context_manifest"]["exact_shared_note_texts"] = len(pool)


def prune_dispatch_note_pool(context: dict[str, Any]) -> None:
    """Remove text no longer referenced after budget compaction."""
    pool = context.get("dispatch_note_text_pool")
    if not isinstance(pool, dict):
        return
    used = {
        value["$sigma_text"]
        for field in ("prior_artifacts", "prior_session_findings", "other_strategy_evidence")
        for row in context.get(field, [])
        if isinstance(row, dict)
        for key in ("assumptions", "definitions", "objections", "open_obligations")
        for values in [row.get(key)]
        if isinstance(values, list)
        for value in values
        if isinstance(value, dict) and isinstance(value.get("$sigma_text"), str)
    }
    retained = {key: value for key, value in pool.items() if key in used}
    if retained:
        context["dispatch_note_text_pool"] = retained
    else:
        context.pop("dispatch_note_text_pool", None)
    context["context_manifest"]["exact_shared_note_texts"] = len(retained)


def _source_text_slots(
    context: dict[str, Any], *, include_passages: bool = True
) -> list[tuple[dict[str, Any], str]]:
    """Dispatch representations only, never protected peer or requested original rows."""
    slots: list[tuple[dict[str, Any], str]] = []
    for row in context.get("uploaded_project_evidence", []):
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            slots.append((row, "excerpt"))
    for row in context.get("methodology_source_material", []):
        retrieval = row.get("retrieval") if isinstance(row, dict) else None
        if isinstance(retrieval, dict) and retrieval.get("status") == "retrieved":
            slots.append((retrieval, "excerpt"))
    if include_passages:
        for row in context.get("retrieved_source_passages", []):
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                slots.extend(((row, "text"), (row, "context")))
    return slots


def pool_dispatch_source_excerpts(
    context: dict[str, Any], *, record: dict[str, Any] | None = None
) -> None:
    """Reuse exact text, independently preserving every trusted passage permission."""
    # Finalization can occur more than once as the portfolio is assembled.
    # Expand our own prior representation before considering the final set.
    for field in (
        "uploaded_project_evidence",
        "methodology_source_material",
        "retrieved_source_passages",
    ):
        if isinstance(context.get(field), list):
            context[field] = deepcopy(context[field])
    all_slots = _source_text_slots(context)
    for row, key in all_slots:
        value = row.get(key)
        if isinstance(value, dict):
            resolved = resolve_dispatch_source_excerpt(context, value)
            if resolved is not None:
                row[key] = resolved
    previous = context.pop("dispatch_source_text_pool", None)
    quality = None
    permitted: set[str] = set()
    if (
        record is not None
        and context.get("retrieved_source_passages")
        and find_spec("sigma.research_source_quality") is not None
    ):
        quality = import_module("sigma.research_source_quality")
        permitted = quality.passage_permissions(context, record=record)

    def pool_texts(
        *, include_passages: bool
    ) -> tuple[dict[str, str], list[tuple[dict[str, Any], str, str]]]:
        occurrences: dict[str, list[tuple[dict[str, Any], str]]] = {}
        for row, key in _source_text_slots(context, include_passages=include_passages):
            if key != "excerpt" and row.get("id") not in permitted:
                continue
            value = row.get(key)
            if isinstance(value, str) and len(value.encode("utf-8")) >= 100:
                occurrences.setdefault(value, []).append((row, key))
        pool: dict[str, str] = {}
        changed: list[tuple[dict[str, Any], str, str]] = []
        for value, slots in occurrences.items():
            if len(slots) < 2:
                continue
            identifier = f"E{len(pool) + 1}"
            reference = {"$sigma_source_text": identifier}
            old_bytes = len(json.dumps(value, ensure_ascii=False).encode("utf-8")) * len(slots)
            new_bytes = len(json.dumps(reference).encode()) * len(slots) + len(
                json.dumps({identifier: value}, ensure_ascii=False).encode("utf-8")
            )
            if old_bytes <= new_bytes:
                continue
            pool[identifier] = value
            for row, key in slots:
                row[key] = dict(reference)
                changed.append((row, key, value))
        if pool:
            context["dispatch_source_text_pool"] = pool
        return pool, changed

    pool, changed = pool_texts(include_passages=bool(permitted))
    # The independent trusted validator, not an alias or a local hash,
    # is the authority. An older validator or a mismatch keeps literals.
    if (
        quality is not None
        and any(key != "excerpt" for _, key, _ in changed)
        and quality.passage_permissions(context, record=record) != permitted
    ):
        for row, key, original in changed:
            row[key] = original
        context.pop("dispatch_source_text_pool", None)
        pool, _ = pool_texts(include_passages=False)
    if pool or previous:
        context["context_manifest"]["exact_shared_source_texts"] = len(pool)


def resolve_dispatch_source_excerpt(context: Mapping[str, Any], value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if (
        not isinstance(value, dict)
        or set(value) != {"$sigma_source_text"}
        or not isinstance(value["$sigma_source_text"], str)
    ):
        return None
    pool = context.get("dispatch_source_text_pool")
    text = pool.get(value["$sigma_source_text"]) if isinstance(pool, dict) else None
    return text if isinstance(text, str) else None


def prune_dispatch_source_pool(context: dict[str, Any]) -> None:
    pool = context.get("dispatch_source_text_pool")
    if not isinstance(pool, dict):
        return
    used = {
        value["$sigma_source_text"]
        for slot, key in _source_text_slots(context)
        for value in [slot.get(key)]
        if isinstance(value, dict) and isinstance(value.get("$sigma_source_text"), str)
    }
    retained = {key: value for key, value in pool.items() if key in used}
    if retained:
        context["dispatch_source_text_pool"] = retained
    else:
        context.pop("dispatch_source_text_pool", None)
    context["context_manifest"]["exact_shared_source_texts"] = len(retained)


# Out-of-band audit inventories contain identities and reasons only, never prose.
_DISPATCH_SOURCE_FIELDS = {
    "prior_artifacts": "id",
    "prior_session_findings": "id",
    "other_strategy_evidence": "artifact_id",
    "methodology_source_material": "id",
    "uploaded_project_evidence": "id",
    "retrieved_source_passages": "id",
    "prior_session_failures": "attempt_id",
    "project_strategy_snapshot": "id",
}
_MAX_AUDIT_SOURCE_IDS = 4096


def _audit_id(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value) is not None


def remember_dispatch_sources(context: dict[str, Any]) -> None:
    """Retain pre-compaction identities outside the provider-facing dictionary."""
    metadata = getattr(context, "omission_metadata", None)
    if not isinstance(metadata, dict):
        return
    inventory = metadata.setdefault("dispatch_source_candidates", {})
    for field, key in _DISPATCH_SOURCE_FIELDS.items():
        rows = context.get(field)
        if not isinstance(rows, list):
            continue
        old = inventory.setdefault(
            field, {"ids": [], "initial_pointer_ids": [], "unidentified_or_over_limit": 0}
        )
        identifiers = list(old["ids"])
        seen = set(identifiers)
        initial_pointers = list(old["initial_pointer_ids"])
        unavailable = 0
        for row in rows:
            identifier = row.get(key) if isinstance(row, dict) else None
            if not _audit_id(identifier):
                unavailable += 1
            elif identifier not in seen:
                if len(identifiers) >= _MAX_AUDIT_SOURCE_IDS:
                    unavailable += 1
                else:
                    identifiers.append(identifier)
                    seen.add(identifier)
                    if row.get("evidence_availability") == "pointer_only_original_not_supplied":
                        initial_pointers.append(identifier)
        old["ids"] = identifiers
        old["initial_pointer_ids"] = initial_pointers
        old["unidentified_or_over_limit"] = max(old["unidentified_or_over_limit"], unavailable)


def final_dispatch_inventory(context: dict[str, Any]) -> dict[str, Any]:
    """Report actual final representation and the reasons established by the allocator."""
    metadata = getattr(context, "omission_metadata", {})
    candidates = metadata.get("dispatch_source_candidates", {})
    catalog = context.get("evidence_catalog", {})
    categories = {
        "prior_artifacts": "own",
        "prior_session_findings": "prior",
        "other_strategy_evidence": "peer",
    }
    complete: dict[str, Any] = {}
    for field, key in _DISPATCH_SOURCE_FIELDS.items():
        before = candidates.get(field, {})
        rows = {
            row[key]: row
            for row in context.get(field, [])
            if isinstance(row, dict) and _audit_id(row.get(key))
        }
        before_ids = set(before.get("ids", []))
        initial_pointers = set(before.get("initial_pointer_ids", []))
        identifiers = list(dict.fromkeys([*before.get("ids", []), *rows]))
        category = categories.get(field)
        initial = getattr(context, "candidates", {}).get(category, []) if category else []
        identifiers = list(dict.fromkeys([*identifiers, *(i for i in initial if _audit_id(i))]))
        entries = {}
        for identifier in identifiers[:_MAX_AUDIT_SOURCE_IDS]:
            row = rows.get(identifier)
            source = catalog.get(category, {}).get(identifier) if category else None
            if isinstance(source, dict):
                status = "conflicted" if source.get("conflicted") else source["availability"]
                reason = (
                    "dispatch_budget_pointer"
                    if status == "pointer_only"
                    and identifier in before_ids
                    and identifier not in initial_pointers
                    else "actual_catalog_representation"
                )
            elif row is not None:
                status = "supplied"
                reason = "actual_final_wire_row"
            else:
                status = "omitted"
                reason = (
                    "not_selected_by_bounded_policy"
                    if identifier not in before_ids
                    else "removed_during_dispatch_finalization"
                )
                if field == "retrieved_source_passages":
                    outcomes = [
                        result.get("status")
                        for result in context.get("context_retrieval_results", [])
                        if identifier in result.get("passage_ids", [])
                    ]
                    if len(set(outcomes)) == 1 and outcomes[0] in {
                        "omitted_dispatch_budget",
                        "omitted_or_invalid_passage",
                        "source_changed_since_previous_attempt",
                    }:
                        reason = outcomes[0]
            entries[identifier] = {"status": status, "reason": reason}
        if entries or before:
            complete[field] = {
                "entries": entries,
                "unidentified_or_over_limit": before.get("unidentified_or_over_limit", 0)
                + max(0, len(identifiers) - _MAX_AUDIT_SOURCE_IDS),
            }
    return complete


def role_retrieval_requests(
    record: dict[str, Any],
    role: str,
    cycle: int,
    *,
    decode_audit: Callable[[dict[str, Any]], None] | None = None,
    unresolved_rechecks: list[str] | None = None,
    settled_reader: Callable[[Mapping[str, Any]], dict[str, Any] | None] | None = None,
) -> list[dict[str, Any]]:
    """Restore saved evidence for both roles of a pair, including retries."""
    outputs: list[tuple[str, int, Any, bool]] = []
    if role == "skeptic":
        outputs.append(("investigator", cycle, record.get("pending_investigation"), False))
    latest = _latest_artifact(record)
    if latest is not None and latest.get("strategy_cycle", latest.get("sequence")) == cycle - 1:
        outputs.extend(
            (name, cycle - 1, latest.get(f"{name}_output"), role == "skeptic")
            for name in ("skeptic", "investigator")
        )
    result: list[dict[str, Any]] = []
    for name, origin_cycle, output, paired_replay in outputs:
        if not isinstance(output, dict):
            continue
        requests = output.get("context_requests")
        if not isinstance(requests, list):
            continue
        for index, request in enumerate(requests[:2]):
            if not isinstance(request, dict):
                continue
            kind, target = request.get("kind"), request.get("target")
            if (
                kind
                not in (
                    "historical_artifact",
                    "historical_query",
                    "external_evidence",
                    "peer_artifact",
                    "literature_search",
                )
                or not isinstance(target, str)
                or not 1 <= len(target) <= 256
                or not target.strip()
            ):
                continue
            # Do not repeat external acquisition for the paired role.
            if paired_replay and kind in {"external_evidence", "literature_search"}:
                continue
            identity = [
                record.get("id"),
                record.get("strategy_id"),
                origin_cycle,
                name,
                index,
                kind,
                target,
            ]
            entry = {
                "request_id": _digest(identity),
                "requested_by": name,
                "origin_cycle": origin_cycle,
                "destination_role": role,
                "destination_cycle": cycle,
                "kind": kind,
                "target": target,
            }
            if paired_replay:
                entry["paired_replay"] = True
            if entry not in result:
                result.append(entry)
    if decode_audit is not None:
        rechecks = _parked_history_recheck(
            record, role, cycle, decode_audit, unresolved_rechecks, settled_reader=settled_reader
        )
        if rechecks:
            rechecked = {row["request_id"] for row in rechecks}
            result = [*rechecks, *(row for row in result if row["request_id"] not in rechecked)]
    return result


def _accepted_history_wire(
    record: Mapping[str, Any],
    step: Mapping[str, Any],
    decode_audit: Callable[[dict[str, Any]], None],
) -> dict[str, Any] | None:
    """Decode a completed scoped role's original input, never its summary."""
    from sigma.context_optimization.wire_context import decode_context

    role = step.get("role")
    if (
        role not in ("investigator", "skeptic")
        or step.get("status") != "completed"
        or step.get("strategy_id") != record.get("strategy_id")
    ):
        return None
    audit = step.get("provider_input_audit")
    if (
        not isinstance(audit, dict)
        or audit.get("kind") != "exact_provider_request_body"
        or audit.get("status") != "provider_response_received"
    ):
        return None
    decoded = dict(audit)
    decoded.pop("request_body", None)
    decode_audit(decoded)
    payload = decoded.get("request_body")
    if decoded.get("status") != "provider_response_received" or not isinstance(payload, dict):
        return None
    schema = payload.get("text")
    if (
        not isinstance(schema, dict)
        or not isinstance(schema.get("format"), dict)
        or schema["format"].get("name") != f"research_{role}"
    ):
        return None
    value = payload.get("input")
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        value = value[0].get("content") if value[0].get("role") == "user" else None
    if not isinstance(value, str):
        return None
    try:
        supplied = decode_context(value)
    except (TypeError, ValueError, RecursionError, RuntimeError, OSError, ImportError):
        # An unavailable optional decoder must not create historical authority.
        return None
    if (
        not isinstance(supplied, dict)
        or supplied.get("cycle") != step.get("cycle")
        or not isinstance(supplied.get("strategy"), dict)
        or supplied["strategy"].get("id") != record.get("strategy_id")
    ):
        return None
    return supplied


def _parked_history_recheck(
    record: Mapping[str, Any],
    role: str,
    cycle: int,
    decode_audit: Callable[[dict[str, Any]], None],
    unresolved_rechecks: list[str] | None,
    *,
    settled_reader: Callable[[Mapping[str, Any]], dict[str, Any] | None] | None = None,
) -> list[dict[str, Any]]:
    """Recover only saved blocked conditions, including older committed pairs."""
    from sigma.research_evidence_dependencies import blocked_outcome, dependency_key

    if record.get("adaptive_schedule_version") != "adaptive-schedule-v1":
        return []
    project = record.get("project_id")
    session = record.get("id")
    strategy = record.get("strategy_id")
    if not (
        isinstance(project, str)
        and project
        and isinstance(session, str)
        and session
        and isinstance(strategy, str)
        and strategy
    ):
        return []
    branches = [
        branch
        for branch in record.get("strategy_runs", [])
        if isinstance(branch, dict) and branch.get("strategy_id") == strategy
    ]
    if len(branches) != 1:
        return []
    decision = branches[0].get("adaptive_schedule")
    if (
        not isinstance(decision, dict)
        or decision.get("state") not in {"parked", "reopened"}
        or type(decision.get("cycle")) is not int
        or decision["cycle"] >= cycle
    ):
        return []
    primary = decision.get("reopening")
    conditions = decision.get("reopening_dependencies", [primary])
    if (
        not isinstance(conditions, list)
        or not conditions
        or conditions[0] != primary
        or any(
            not isinstance(condition, dict)
            or not isinstance(condition.get("dependency_id"), str)
            or not isinstance(condition.get("condition_fingerprint"), str)
            for condition in conditions
        )
    ):
        return []
    keys = [condition["dependency_id"] for condition in conditions]
    if len(set(keys)) != len(keys) or (
        "reopening_dependencies" in decision and keys != sorted(keys)
    ):
        return []
    required = {condition["dependency_id"]: condition for condition in conditions}
    by_id: dict[str, list[dict[str, Any]]] = {}
    for step in record.get("steps", []):
        if isinstance(step, dict) and isinstance(step.get("id"), str):
            by_id.setdefault(step["id"], []).append(step)

    def accepted_pair(basis: Any, pair_cycle: int) -> list[dict[str, Any]]:
        if (
            not isinstance(basis, list)
            or len(basis) != 2
            or not all(isinstance(identifier, str) for identifier in basis)
            or len(set(basis)) != 2
        ):
            return []
        accepted = []
        for name, identifier in zip(("investigator", "skeptic"), basis):
            matches = by_id.get(identifier, [])
            if len(matches) != 1:
                return []
            step = matches[0]
            if (
                step.get("strategy_id") != strategy
                or step.get("cycle") != pair_cycle
                or step.get("role") != name
                or step.get("status") != "completed"
                or step.get("attempt_status") == "not_dispatched"
            ):
                return []
            if "inference_admission_version" in record and (
                settled_reader is None or settled_reader(step) is None
            ):
                return []
            accepted.append(step)
        return accepted

    basis_steps = accepted_pair(decision.get("basis_step_ids"), decision["cycle"])
    if not basis_steps:
        return []
    # Only unique earlier committed artifacts can establish historical authority.
    # The current parked basis is already bound by its persisted checkpoint.
    pairs: dict[int, list[dict[str, Any]]] = {}
    for artifact in record.get("artifacts", []):
        if not isinstance(artifact, dict):
            continue
        pair_cycle = artifact.get("strategy_cycle")
        if (
            type(pair_cycle) is int
            and 0 < pair_cycle < decision["cycle"]
            and artifact.get("strategy_id") == strategy
            and artifact.get("project_id") == project
            and artifact.get("session_id") == session
        ):
            pairs.setdefault(pair_cycle, []).append(artifact)
    observations = [(decision["cycle"], basis_steps)]
    for pair_cycle, artifacts in sorted(pairs.items(), reverse=True):
        if len(artifacts) != 1:
            continue
        checkpoint = artifacts[0].get("iteration_checkpoint")
        if not isinstance(checkpoint, dict):
            continue
        accepted = accepted_pair(
            [checkpoint.get("investigator_step_id"), checkpoint.get("skeptic_step_id")],
            pair_cycle,
        )
        if accepted and (
            "inference_admission_version" in record
            or all(
                isinstance(step.get("provider_input_audit"), dict)
                and step["provider_input_audit"].get("status") == "provider_response_received"
                for step in accepted
            )
        ):
            observations.append((pair_cycle, accepted))

    found: dict[str, dict[str, Any]] = {}
    for pair_cycle, steps in observations:
        if len(found) == len(required):
            break
        for step in steps:
            rows = _accepted_retrieval_rows(record, step, decode_audit, settled_reader)
            for row in rows:
                if not isinstance(row, dict):
                    continue
                kind, target = row.get("kind"), row.get("target")
                key = row.get("dependency_key")
                if (
                    not isinstance(key, str)
                    or key in found
                    or key not in required
                    or kind not in {"historical_artifact", "historical_query", "peer_artifact"}
                    or not isinstance(target, str)
                    or not 1 <= len(target) <= 256
                    or not target.strip()
                    or not isinstance(row.get("request_id"), str)
                    or row.get("requested_by")
                    not in {"investigator", "skeptic", "obligation_ledger"}
                    or type(row.get("origin_cycle")) is not int
                    or row["origin_cycle"] > pair_cycle
                    or row.get("destination_role") != step.get("role")
                    or row.get("destination_cycle") != pair_cycle
                    or row.get("condition_fingerprint") != required[key]["condition_fingerprint"]
                    or not blocked_outcome(row)
                    or dependency_key(project, session, strategy, kind, target) != key
                ):
                    continue
                found[key] = row
    results = []
    for key in keys:
        row = found.get(key)
        if row is None:
            # No invented target or authority. The scheduler requires every
            # condition on the final wire, so missing provenance stays blocked.
            if unresolved_rechecks is not None:
                unresolved_rechecks.append(key)
            continue
        result = {
            field: row[field]
            for field in ("request_id", "requested_by", "origin_cycle", "kind", "target")
        }
        result.update(
            destination_role=role,
            destination_cycle=cycle,
            dependency_recheck=True,
            recheck_condition_fingerprint=required[key]["condition_fingerprint"],
        )
        if isinstance(row.get("artifact_id"), str):
            result["recheck_artifact_id"] = row["artifact_id"]
            result["_bound_artifact_id"] = row["artifact_id"]
        if isinstance(row.get("source_digest"), str):
            result["recheck_source_digest"] = row["source_digest"]
        if isinstance(row.get("source_session_id"), str) and row["kind"] != "peer_artifact":
            result["required_source_session_id"] = row["source_session_id"]
        if role == "skeptic":
            result["paired_replay"] = True
        results.append(result)
    return results


def paired_investigator_binding(
    record: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    decode_audit: Callable[[dict[str, Any]], None],
    settled_reader: Callable[[Mapping[str, Any]], dict[str, Any] | None] | None = None,
) -> dict[str, Any] | None:
    """Bind the paired Skeptic to the integrity-checked original input."""
    if not result.get("paired_replay") or result.get("destination_role") != "skeptic":
        return None
    steps = [
        step
        for step in record.get("steps", [])
        if isinstance(step, dict)
        and step.get("strategy_id") == record.get("strategy_id")
        and step.get("role") == "investigator"
        and step.get("cycle") == result.get("destination_cycle")
        and step.get("status") == "completed"
    ]
    if len(steps) != 1:
        return None
    rows = _accepted_retrieval_rows(record, steps[0], decode_audit, settled_reader)
    matches = [
        row
        for row in rows
        if isinstance(row, dict)
        and row.get("request_id") == result.get("request_id")
        and row.get("source_digest")
    ]
    return matches[0] if len(matches) == 1 else None


def restore_paired_cited_passages(
    record: dict[str, Any],
    context: dict[str, Any],
    cycle: int,
    *,
    decode_audit: Callable[[dict[str, Any]], None],
) -> None:
    """Restore the cited spans, not a new query or a new evidence acquisition."""
    output = context.get("investigator_output")
    if not isinstance(output, dict):
        return
    cited = list(
        dict.fromkeys(
            identifier
            for step in output.get("reasoning_steps", [])
            if isinstance(step, dict)
            for identifier in step.get("basis_passage_ids", [])
            if isinstance(identifier, str)
        )
    )
    if not cited:
        return
    access = context.get("current_peer_access", {})
    matches = [
        step
        for step in record.get("steps", [])
        if step.get("strategy_id") == record.get("strategy_id")
        and step.get("role") == "investigator"
        and step.get("cycle") == cycle
        and step.get("status") == "completed"
    ]
    wire = (
        _accepted_history_wire(record, matches[0], decode_audit)
        if len(matches) == 1
        and matches[0].get("id") == access.get("step_id")
        and access.get("status") == "complete_saved_output_supplied"
        else None
    )
    quality = import_module("sigma.research_source_quality")
    historical = (
        quality.passage_permissions(wire, record=record, historical=True) if wire else set()
    )
    originals = {
        row["id"]: row
        for row in (wire or {}).get("retrieved_source_passages", [])
        if isinstance(row, dict) and row.get("id") in historical
    }
    restored = []
    outcomes = []
    for identifier in cited:
        outcome = {"passage_id": identifier, "status": "investigator_wire_unavailable"}
        if wire is not None:
            row = originals.get(identifier)
            outcome["status"] = "not_authorized_in_investigator_wire"
            if row is not None:
                exact = {
                    **deepcopy(row),
                    "text": resolve_dispatch_source_excerpt(wire, row.get("text")),
                    "context": resolve_dispatch_source_excerpt(wire, row.get("context")),
                }
                # The historical source may have been removed, replaced or
                # retracted before the Skeptic. It is not current authority.
                candidate = {**context, "retrieved_source_passages": [exact]}
                if identifier in quality.passage_permissions(candidate, record=record):
                    restored.append(exact)
                    outcome["status"] = "selected_for_dispatch"
                else:
                    outcome["status"] = "not_authorized_current_source"
        outcomes.append(outcome)
    context["paired_investigator_passage_access"] = outcomes
    if restored:
        restored_ids = {row["id"] for row in restored}
        context["retrieved_source_passages"] = [
            row
            for row in context.get("retrieved_source_passages", [])
            if row.get("id") not in restored_ids
        ] + restored


def ledger_history_requests(
    record: Mapping[str, Any],
    context: Mapping[str, Any],
    requests: list[dict[str, Any]],
    role: str,
    cycle: int,
) -> list[dict[str, Any]]:
    """Recover exact missing origins of open obligations, within existing limits."""
    if record.get("research_context_version") != 3 or any(
        row.get("kind") in {"historical_artifact", "historical_query", "peer_artifact"}
        for row in requests
    ):
        # Explicit requests take precedence. The ledger is the bounded
        # fallback when no role requested saved historical evidence.
        return []
    project, strategy, session = (
        record.get("project_id"),
        record.get("strategy_id"),
        record.get("id"),
    )
    if not all(isinstance(value, str) and value for value in (project, strategy, session)):
        return []
    seen = {row["target"] for row in requests if row["kind"] == "historical_artifact"}
    capacity = min(2, max(0, MAX_HISTORY_REQUESTS - len(requests)))
    additional: list[dict[str, Any]] = []
    for obligation in context.get("obligation_ledger", []):
        if len(additional) >= capacity:
            break
        if (
            not isinstance(obligation, dict)
            or obligation.get("status") not in {"actionable", "blocked", "unresolved"}
            or obligation.get("source_artifact_availability")
            not in {
                "pointer_only_original_not_supplied",
                "incomplete_extract_original_not_supplied",
            }
            or not isinstance(obligation.get("obligation_id"), str)
        ):
            continue
        for source in obligation.get("source_refs", []):
            if len(additional) >= capacity:
                break
            if not isinstance(source, dict):
                continue
            identifier = source.get("artifact_id")
            if (
                not isinstance(identifier, str)
                or not 1 <= len(identifier) <= 256
                or identifier in seen
                or source.get("project_id") != project
                or source.get("strategy_id") != strategy
                or not isinstance(source.get("session_id"), str)
                or identifier not in obligation.get("source_artifact_ids", [])
            ):
                continue
            obligation_id = obligation["obligation_id"]
            additional.append(
                {
                    "request_id": _digest(
                        [session, strategy, "ledger_history", obligation_id, identifier]
                    ),
                    "requested_by": "obligation_ledger",
                    "obligation_id": obligation_id,
                    "origin_cycle": cycle,
                    "destination_role": role,
                    "destination_cycle": cycle,
                    "kind": "historical_artifact",
                    "target": identifier,
                    "required_source_session_id": source["session_id"],
                    **({"paired_replay": True} if role == "skeptic" else {}),
                }
            )
            seen.add(identifier)
    return additional


def _history_query_span(
    row: Mapping[str, Any], terms: set[str]
) -> tuple[int, dict[str, Any], str] | None:
    """Locate literal matching text, including late original reasoning steps."""
    if not terms:
        return None
    best: tuple[int, dict[str, Any], str] | None = None
    best_rank = (0, 0)
    fields: list[tuple[tuple[str | int, ...], str]] = []
    for prefix, value in (
        ((), row),
        (("investigator_output",), row.get("investigator_output")),
        (("skeptic_output",), row.get("skeptic_output")),
    ):
        if not isinstance(value, Mapping):
            continue
        for key in ("claim_or_question", "claim", "method", "response", "argument_summary"):
            text = value.get(key)
            if isinstance(text, str) and text.strip():
                fields.append(((*prefix, key), text))
        for key in ("assumptions", "objections", "open_obligations"):
            notes = value.get(key)
            if isinstance(notes, list):
                fields.extend(
                    ((*prefix, key, index), note)
                    for index, note in enumerate(notes)
                    if isinstance(note, str) and note.strip()
                )
        steps = value.get("reasoning_steps")
        if isinstance(steps, list):
            fields.extend(
                ((*prefix, "reasoning_steps", index, "argument"), step["argument"])
                for index, step in enumerate(steps)
                if isinstance(step, dict)
                and isinstance(step.get("argument"), str)
                and step["argument"].strip()
            )
    for path, text in fields:
        # Linear sliding window over every matching occurrence. Only retain
        # matches within a 2500-character window; allow 500 characters of lead-in.
        matches: deque[tuple[int, int, str]] = deque()
        counts: Counter[str] = Counter()
        for match in re.finditer(r"[^\W_]{3,}", text):
            token = match.group().casefold()
            if token not in terms or match.end() - match.start() > 2500:
                continue
            while matches and match.end() - matches[0][0] > 2500:
                _, _, removed = matches.popleft()
                counts[removed] -= 1
                if not counts[removed]:
                    del counts[removed]
            matches.append((match.start(), match.end(), token))
            counts[token] += 1
            rank = (len(counts), int("reasoning_steps" in path))
            if rank <= best_rank:
                continue
            start = max(0, matches[0][0] - 500)
            end = min(len(text), start + 3000)
            excerpt = text[start:end]
            best_rank = rank
            best = (
                rank[0],
                {
                    "source_path": list(path),
                    "start_character": start,
                    "end_character": end,
                    "sha256": hashlib.sha256(excerpt.encode("utf-8")).hexdigest(),
                    "wire_path": list(path),
                    "wire_start_character": start,
                },
                excerpt,
            )
    return best


def _span_on_wire(row: Mapping[str, Any], span: Mapping[str, Any]) -> bool:
    """Verify the claimed exact span at its actual wire path."""
    value: Any = row
    try:
        for component in span["wire_path"]:
            value = value[component]
        start = span["wire_start_character"]
        length = span["end_character"] - span["start_character"]
        if not isinstance(value, str) or start < 0 or length <= 0 or start + length > len(value):
            return False
        digest = hashlib.sha256(value[start : start + length].encode("utf-8")).hexdigest()
        return digest == span["sha256"]
    except (KeyError, IndexError, TypeError):
        return False


_HISTORY_FIELDS = (
    "id",
    "strategy_id",
    "session_id",
    "sequence",
    "strategy_cycle",
    "claim_or_question",
    "method",
    "assumptions",
    "evidence_status",
    "objections",
    "open_obligations",
    "investigator_output",
    "skeptic_output",
    "reasoning_steps",
    "objective_review",
    "scientific_objective_review",
    "coordinator_decision",
    "retracted_by_artifact_ids",
    "evidence_availability",
    "extract_complete",
    "extract_truncated_fields",
    "reasoning_steps_omitted",
    "investigator_output_extract_complete",
    "source_session_id",
)


def _history_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _bounded_history_projection(
    projected: dict[str, Any],
    limit: int,
    source_digest: str,
    query_span: tuple[int, dict[str, Any], str] | None = None,
) -> dict[str, Any] | None:
    """Select original text without implying that the whole argument was supplied."""
    result = {
        key: deepcopy(projected[key])
        for key in (
            "id",
            "strategy_id",
            "session_id",
            "sequence",
            "strategy_cycle",
            "source_session_id",
            "coordinator_decision",
            "retracted_by_artifact_ids",
        )
        if key in projected
    }
    result.update(
        retrieval_requested=True,
        retrieval_representation="bounded_saved_extract",
        retrieval_source_digest=source_digest,
        extract_complete=False,
        evidence_availability="incomplete_extract_original_not_supplied",
        extract_truncated_fields=["retrieval_budget"],
        retrieval_qualification=(
            "Selected saved text only; omitted text, steps and reviews were not supplied. "
            "Do not infer closure or verification from this extract."
        ),
    )
    skeptic = projected.get("skeptic_output")
    if isinstance(skeptic, dict) and "stop_reason" in skeptic:
        result["skeptic_output"] = {"stop_reason": deepcopy(skeptic["stop_reason"])}
    if _history_bytes(result) > limit:
        return None

    if query_span is not None:
        _, original_span, excerpt = query_span
        span = deepcopy(original_span)
        path = span["source_path"]
        node: Any = excerpt
        for component in reversed(path[1:]):
            node = [node] if isinstance(component, int) else {component: node}
        if isinstance(result.get(path[0]), dict) and isinstance(node, dict):
            result[path[0]].update(node)
        else:
            result[path[0]] = node
        span["wire_path"] = [0 if isinstance(component, int) else component for component in path]
        span["wire_start_character"] = 0
        result["retrieval_span"] = span
        return result if _history_bytes(result) <= limit else None

    def insert(target: dict[str, Any], key: str, value: Any) -> bool:
        if isinstance(value, str):
            if not value.strip():
                return False
            # Bounded original prefix; the row is explicitly incomplete.
            value = value[:6000]
        elif value is None:
            return False
        target[key] = deepcopy(value)
        if _history_bytes(result) <= limit:
            return True
        target.pop(key)
        return False

    has_text = False
    for key in ("claim_or_question", "method", "evidence_status", "objections", "assumptions"):
        if key in projected:
            added = insert(result, key, projected[key])
            has_text = has_text or added
    investigation = projected.get("investigator_output")
    for name, original, fields in (
        (
            "investigator_output",
            investigation,
            ("claim", "method", "evidence_status", "assumptions"),
        ),
        (
            "skeptic_output",
            skeptic,
            (
                "response",
                "argument_summary",
                "verification_status",
                "negative_rationale",
                "negative_target",
                "objections",
            ),
        ),
    ):
        if not isinstance(original, dict):
            continue
        target = result.setdefault(name, {})
        for key in fields:
            if key in original:
                added = insert(target, key, original[key])
                has_text = has_text or added
        if not target:
            result.pop(name)
    steps = (
        investigation.get("reasoning_steps") if isinstance(investigation, dict) else None
    ) or projected.get("reasoning_steps")
    if isinstance(steps, list):
        target = result.setdefault("investigator_output", {})
        selected_steps: list[dict[str, Any]] = []
        target["reasoning_steps"] = selected_steps
        for position, step in enumerate(steps, start=1):
            if not isinstance(step, dict) or not isinstance(step.get("argument"), str):
                continue
            if not step["argument"].strip():
                continue
            selected_steps.append(
                {
                    "original_position": position,
                    "title": str(step.get("title") or "")[:300],
                    "argument": step["argument"][:6000],
                }
            )
            if _history_bytes(result) > limit:
                selected_steps.pop()
            else:
                has_text = True
        if not selected_steps:
            target.pop("reasoning_steps")
        if not target:
            result.pop("investigator_output")
    if "open_obligations" in projected:
        insert(result, "open_obligations", projected["open_obligations"])
    if not has_text or _history_bytes(result) > limit:
        return None
    return result


def select_requested_history(
    requests: list[dict[str, Any]],
    candidates: list[tuple[str, dict[str, Any]]],
    *,
    unavailable_history: bool,
) -> tuple[list[tuple[str, dict[str, Any]]], list[dict[str, Any]]]:
    """Resolve bounded requests against authorized rows supplied by the orchestrator."""
    by_id: dict[str, tuple[str, dict[str, Any]]] = {}
    ambiguous: set[str] = set()
    for category, row in candidates:
        identifier = row.get("id")
        if not isinstance(identifier, str):
            continue
        previous = by_id.get(identifier)
        if previous is not None and previous != (category, row):
            ambiguous.add(identifier)
        else:
            by_id[identifier] = (category, row)

    # Budget distinct resolved originals, not duplicate causal requests or
    # absent IDs. Resolve before projection so a later exact query can guide
    # a shared bounded row even when an earlier request named only its ID.
    resolved: dict[int, tuple[str, tuple[int, dict[str, Any], str] | None]] = {}
    for index, request in enumerate(requests[:MAX_HISTORY_REQUESTS]):
        kind, target = request["kind"], request["target"]
        bound = request.get("_bound_artifact_id")
        if kind == "historical_artifact":
            resolved[index] = (target, None)
        elif kind == "historical_query":
            terms = relevance_terms(target)
            ranked = sorted(
                (
                    (match[0], candidate_id, match)
                    for candidate_id, (_, candidate) in by_id.items()
                    if candidate_id not in ambiguous
                    and (bound is None or bound == candidate_id)
                    and (
                        match := _history_query_span(
                            {key: candidate[key] for key in _HISTORY_FIELDS if key in candidate},
                            terms,
                        )
                    )
                    is not None
                ),
                key=lambda item: (-item[0], item[1]),
            )
            resolved[index] = (ranked[0][1], ranked[0][2]) if ranked else ("", None)

    selected: dict[str, tuple[str, dict[str, Any]]] = {}
    results: list[dict[str, Any]] = []
    remaining = MAX_HISTORY_TOTAL_BYTES
    for index, request in enumerate(requests):
        result = {key: value for key, value in request.items() if key != "_bound_artifact_id"}
        kind, target = request["kind"], request["target"]
        if index >= MAX_HISTORY_REQUESTS:
            result["status"] = "omitted_request_budget"
        elif kind == "external_evidence":
            result["status"] = "external_service_unavailable"
        elif kind == "literature_search":
            result["status"] = "literature_service_unavailable"
        elif kind == "peer_artifact":
            result["status"] = "peer_lineage_not_checked"
        else:
            identifier, query_span = resolved.get(index, (target, None))
            if identifier in ambiguous:
                result["status"] = "ambiguous_saved_identity"
            elif identifier not in by_id:
                result["status"] = (
                    "history_unavailable" if unavailable_history else "not_found_or_inaccessible"
                )
            else:
                category, row = by_id[identifier]
                result["artifact_id"] = identifier
                result["category"] = category
                if isinstance(row.get("session_id"), str):
                    result["source_session_id"] = row["session_id"]
                if isinstance(row.get("strategy_id"), str):
                    result["source_strategy_id"] = row["strategy_id"]
                required_session = request.get("required_source_session_id")
                if required_session is not None and required_session != row.get("session_id"):
                    result["status"] = "conflicting_source_identity"
                    results.append(result)
                    continue
                if _partial(row) or any(
                    isinstance(row.get(field), dict) and _partial(row[field])
                    for field in ("investigator_output", "skeptic_output")
                ):
                    result["status"] = "saved_original_not_available"
                    results.append(result)
                    continue
                projected = {key: row[key] for key in _HISTORY_FIELDS if key in row}
                projected["retrieval_requested"] = True
                result["source_digest"] = _digest(projected)
                if request.get("recheck_source_digest") not in (None, result["source_digest"]):
                    result["status"] = "source_changed_since_previous_attempt"
                    results.append(result)
                    continue
                if identifier in selected:
                    existing = selected[identifier][1]
                    result["status"] = "selected_for_dispatch"
                    if existing.get("retrieval_representation"):
                        result["representation"] = "bounded_saved_extract"
                    if query_span is not None:
                        span = existing.get("retrieval_span", query_span[1])
                        if (
                            not isinstance(span, dict)
                            or any(
                                span.get(key) != query_span[1].get(key)
                                for key in (
                                    "source_path",
                                    "start_character",
                                    "end_character",
                                    "sha256",
                                )
                            )
                            or not _span_on_wire(existing, span)
                        ):
                            result["status"] = "omitted_result_budget"
                        else:
                            result["span"] = deepcopy(span)
                else:
                    pending = {
                        source_id
                        for position, (source_id, _) in resolved.items()
                        if position >= index
                        and source_id in by_id
                        and source_id not in ambiguous
                        and source_id not in selected
                    }
                    cap = min(MAX_HISTORY_RESULT_BYTES, remaining // max(1, len(pending)))
                    if _history_bytes(projected) > cap:
                        shared_span = query_span or next(
                            (
                                span
                                for position, (source_id, span) in resolved.items()
                                if position > index and source_id == identifier and span is not None
                            ),
                            None,
                        )
                        projected = _bounded_history_projection(
                            projected, cap, result["source_digest"], shared_span
                        )
                    if projected is None:
                        result["status"] = "omitted_result_budget"
                    else:
                        selected[identifier] = (category, deepcopy(projected))
                        remaining -= _history_bytes(projected)
                        result["status"] = "selected_for_dispatch"
                        if projected.get("retrieval_representation"):
                            result["representation"] = "bounded_saved_extract"
                        if query_span is not None:
                            result["span"] = deepcopy(
                                projected.get("retrieval_span", query_span[1])
                            )
        results.append(result)
    return list(selected.values()), results


def reconcile_retrieval_results(
    context: dict[str, Any], *, record: dict[str, Any] | None = None
) -> None:
    """A retrieval never expands permissions or promotes a partial original."""
    from sigma.research_evidence_catalog import build_catalog

    catalog = context.get("evidence_catalog")
    if not isinstance(catalog, dict):
        catalog = build_catalog(context)
    permissions: set[str] = set()
    if context.get("retrieved_source_passages"):
        from importlib import import_module
        from importlib.util import find_spec

        if find_spec("sigma.research_source_quality") is not None:
            permissions = import_module("sigma.research_source_quality").passage_permissions(
                context, record=record
            )
        context["retrieved_source_passages"] = [
            row for row in context["retrieved_source_passages"] if row.get("id") in permissions
        ]
        prune_dispatch_source_pool(context)
    for outcome in context.get("paired_investigator_passage_access", []):
        if (
            outcome.get("status") == "selected_for_dispatch"
            and outcome.get("passage_id") not in permissions
        ):
            outcome["status"] = "omitted_or_invalid_passage"
    for result in context.get("context_retrieval_results", []):
        if result.get("status") == "available" and result.get("passage_ids"):
            if not set(result["passage_ids"]) <= permissions:
                result["status"] = "omitted_or_invalid_passage"
            continue
        if result.get("status") != "selected_for_dispatch":
            continue
        category = result.get("category")
        field, key = {
            "own": ("prior_artifacts", "id"),
            "prior": ("prior_session_findings", "id"),
            "peer": ("other_strategy_evidence", "artifact_id"),
        }.get(category, ("prior_session_findings", "id"))
        available = any(
            row.get(key) == result.get("artifact_id")
            and row.get("retrieval_requested") is True
            and (not isinstance(result.get("span"), dict) or _span_on_wire(row, result["span"]))
            and (
                not _partial(row)
                or (
                    result.get("representation") == "bounded_saved_extract"
                    and row.get("retrieval_representation") == "bounded_saved_extract"
                    and row.get("retrieval_source_digest") == result.get("source_digest")
                    and row.get("extract_complete") is False
                    and row.get("evidence_availability")
                    == "incomplete_extract_original_not_supplied"
                )
            )
            for row in context.get(field, [])
            if isinstance(row, dict)
        )
        source = catalog.get(result.get("category"), {}).get(result.get("artifact_id"), {})
        if not available:
            result["status"] = "omitted_dispatch_budget"
        elif source.get("conflicted"):
            result["status"] = "conflicting_source_identity"
        elif source.get("availability") not in {"complete", "extract"} or (
            category == "peer" and source.get("availability") != "complete"
        ):
            result["status"] = "saved_original_not_available"


def finalize_access_manifest(context: dict[str, Any]) -> None:
    """Expose actual final representation separately from initial selection diagnostics."""
    if "current_peer_access" not in context:
        return
    catalog = context["evidence_catalog"]
    access = context["current_peer_access"]
    if access["role"] == "investigator":
        source = catalog["current_investigator"]
        access["step_citable"] = source.get("step_id") is not None
        if (
            source["availability"] != "complete"
            and access["status"] == "complete_saved_output_supplied"
        ):
            access["status"] = (
                "partial_saved_output_supplied"
                if source["availability"] == "extract"
                else "saved_peer_output_unavailable"
            )
    else:
        source = catalog["own"].get(access.get("artifact_id"), {})
        access["artifact_citable"] = source.get("availability") in {
            "complete",
            "extract",
        } and not source.get("conflicted")
    manifest = context["context_manifest"]
    manifest["current_peer_access"] = dict(access)
    manifest["selection_diagnostics_scope"] = (
        "sources and initial omission counts describe initial selection; "
        "final_evidence_selection and evidence_catalog describe the actual wire"
    )
    summary: dict[str, Any] = {}
    for category in ("own", "prior", "peer", "continuation"):
        rows = catalog[category]
        groups: dict[str, list[str]] = {}
        for identifier, source in rows.items():
            label = "conflicted" if source["conflicted"] else source["availability"]
            groups.setdefault(label, []).append(identifier)
        candidates = getattr(context, "candidates", {}).get(category, [])
        omitted = [identifier for identifier in candidates if identifier not in rows]
        if omitted:
            groups["omitted"] = omitted
        summary[category] = {
            label: {
                "count": len(ids),
                "ids": ids[:4],
                "unlisted_count": max(0, len(ids) - 4),
            }
            for label, ids in groups.items()
        }
    manifest["final_evidence_selection"] = summary


def complete_peer_projection(row: dict[str, Any]) -> dict[str, Any] | None:
    """Only a complete, unretracted saved pair can be requested as a whole argument."""
    from sigma.research_evidence_catalog import complete_argument

    investigation = row.get("investigator_output")
    skeptic = row.get("skeptic_output")
    if (
        not isinstance(investigation, dict)
        or not isinstance(skeptic, dict)
        or not skeptic.get("response")
        or _partial(row)
        or _partial(investigation)
        or _partial(skeptic)
        or row.get("retracted_by_artifact_ids")
        or not complete_argument(row)
        or not isinstance(investigation.get("claim"), str)
        or not investigation["claim"].strip()
        or not isinstance(investigation.get("method"), str)
        or not investigation["method"].strip()
        or not isinstance(investigation.get("reasoning_steps"), list)
        or not investigation["reasoning_steps"]
    ):
        return None
    original = {key: deepcopy(row[key]) for key in _HISTORY_FIELDS if key in row}
    return {
        **original,
        "artifact_id": row["id"],
        "source_session_id": row["session_id"],
        "retrieval_requested": True,
        "approval_status": "peer_work_not_researcher_approved_transfer",
        "evidence_availability": "complete_saved_peer_argument",
    }


def peer_retrieval_lineage(
    record: dict[str, Any], strategy_id: str, rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """Server-side lineage inventory for peer IDs, never provider-created scope."""
    allowed = {
        item.get("strategy_id")
        for item in record.get("strategy_runs", [])
        if isinstance(item, dict)
    } - {strategy_id}
    result: dict[str, Any] = {}
    conflicts: set[str] = set()
    for row in rows:
        identifier = row.get("id")
        if (
            not isinstance(identifier, str)
            or row.get("strategy_id") not in allowed
            or row.get("session_id") != record.get("id")
            or row.get("project_id") != record.get("project_id")
        ):
            continue
        if identifier in result:
            conflicts.add(identifier)
            continue
        projection = complete_peer_projection(row)
        result[identifier] = {
            "session_id": row["session_id"],
            "strategy_id": row["strategy_id"],
            "project_id": row["project_id"],
            "digest": _digest(projection) if projection is not None else None,
        }
    return {key: value for key, value in result.items() if key not in conflicts}


def requested_peer_argument(
    result: dict[str, Any],
    origin_lineage: dict[str, Any],
    current_lineage: dict[str, Any],
    artifacts: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Restore only the exact authorized version previously known to the requesting role."""
    identifier = result["target"]
    original = origin_lineage.get(identifier)
    current = current_lineage.get(identifier)
    if not original:
        result["status"] = "peer_scope_denied"
    elif not current:
        result["status"] = "peer_missing_or_inaccessible"
    elif not current.get("digest"):
        result["status"] = "peer_retracted_or_incomplete"
    elif original != current:
        result["status"] = "peer_source_changed"
    else:
        matches = [row for row in artifacts if row.get("id") == identifier]
        if len(matches) != 1:
            result["status"] = "ambiguous_saved_identity"
            return None
        projection = complete_peer_projection(matches[0])
        if projection is None:
            result["status"] = "peer_retracted_or_incomplete"
        elif (
            len(json.dumps(projection, ensure_ascii=False).encode("utf-8"))
            > MAX_HISTORY_RESULT_BYTES
        ):
            result["status"] = "omitted_result_budget"
        else:
            result.update(
                {
                    "status": "selected_for_dispatch",
                    "category": "peer",
                    "artifact_id": identifier,
                    "source_digest": current["digest"],
                    "source_session_id": current["session_id"],
                    "source_strategy_id": current["strategy_id"],
                }
            )
            return projection
    return None


def _accepted_retrieval_rows(
    record: Mapping[str, Any],
    step: Mapping[str, Any],
    decode_audit: Callable[[dict[str, Any]], None],
    settled_reader: Callable[[Mapping[str, Any]], dict[str, Any] | None] | None,
) -> list[dict[str, Any]]:
    if "inference_admission_version" in record or "inference_admission_version" in step:
        if settled_reader is None or step.get("strategy_id") != record.get("strategy_id"):
            return []
        evidence = settled_reader(step)
        if evidence is None:
            return []
        return [
            row
            for row in evidence.get("adaptive_history", {}).get("retrieval", [])
            if row.get("destination_role") == step.get("role")
            and row.get("destination_cycle") == step.get("cycle")
        ]
    supplied = _accepted_history_wire(record, step, decode_audit)
    return supplied.get("context_retrieval_results", []) if supplied is not None else []
