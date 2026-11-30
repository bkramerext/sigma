"""Revision-bound administrative obligation proposals (#979).

A proposal is not an authoritative obligation event. Only a verifiably
equivalent scoped proposition can be consolidated by the initial policy.
Only finite, independently checkable semantic rules are allowed; unsupported
suggestions remain separate even when a model reports high confidence. The
caller owns persistence and dispatch.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from sigma.obligation_lifecycle import OPEN_STATES, proposition
from sigma.research_obligation_attention import ATTENTION_V2, ATTENTION_VERSION, prerequisite_ids

VERSION = "attention-curation-v1"
VERSION_V2 = "attention-curation-v2"
MAX_OPERATIONS = 24


def _checkpoint_version(policy_version: str) -> str:
    if policy_version == ATTENTION_VERSION:
        return VERSION
    if policy_version == ATTENTION_V2:
        return VERSION_V2
    raise ValueError("Unknown curation policy")


class AliasProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    operation: Literal["equivalence", "subsumption"]
    obligation_ids: list[str] = Field(min_length=2, max_length=8)
    rationale: str = Field(min_length=1, max_length=600)


class CurationProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    base_revision: str = Field(pattern="^[0-9a-f]{64}$")
    operations: list[AliasProposal] = Field(max_length=MAX_OPERATIONS)


def _digest(value: Any) -> str:
    encoded = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


def ledger_revision(ledger: Sequence[Mapping[str, Any]]) -> str:
    """Digest the exact available scientific rows, independent of list order."""
    ids = [row.get("obligation_id") for row in ledger]
    if any(not isinstance(item, str) or not item for item in ids) or len(set(ids)) != len(ids):
        raise ValueError("Invalid ledger identity")
    return _digest(sorted((dict(row) for row in ledger), key=lambda row: row["obligation_id"]))


def _scope(row: Mapping[str, Any]) -> tuple[str, str] | None:
    refs = row.get("source_refs", [])
    if not isinstance(refs, list) or not refs:
        return None
    scopes = set()
    for ref in refs:
        if not isinstance(ref, dict):
            return None
        project = ref.get("project_id")
        strategy = ref.get("strategy_id")
        if not isinstance(project, str) or not isinstance(strategy, str):
            return None
        scopes.add((project, strategy))
    if len(scopes) != 1:
        return None
    scope = next(iter(scopes))
    if row.get("strategy_id", scope[1]) != scope[1]:
        return None
    return scope


# Recognize a deliberately finite grammar of atomic real-order propositions.
# This does not lowercase symbols, normalize arbitrary mathematical prose, or
# infer a domain from an inequality. All scope/evidence checks remain exact.
_ORDER_WORDS = {
    "positive": ">",
    "strictly positive": ">",
    "negative": "<",
    "strictly negative": "<",
    "nonnegative": ">=",
    "nonpositive": "<=",
}
_REVERSE_ORDER = {">": "<", "<": ">", ">=": "<=", "<=": ">="}
_REAL_VARIABLE = r"[A-Za-z][A-Za-z0-9_]*"
_INTEGER = r"(?:0|-?[1-9][0-9]{0,8})"
_ORDER_PHRASES = {
    "greater than": ">",
    "strictly greater than": ">",
    "less than": "<",
    "strictly less than": "<",
    "at least": ">=",
    "at most": "<=",
}


def _semantic_proposition(
    original: tuple[str, str], assumptions: tuple[str, ...]
) -> tuple[str, str]:
    operator, body = original
    if operator not in {"prove", "whether"}:
        return original
    words = re.fullmatch(rf"({_REAL_VARIABLE}) is (.+)", body)
    forward = re.fullmatch(rf"({_REAL_VARIABLE}) (>=|<=|>|<) ({_INTEGER})", body)
    reverse = re.fullmatch(rf"({_INTEGER}) (>=|<=|>|<) ({_REAL_VARIABLE})", body)
    phrase = re.fullmatch(rf"({_REAL_VARIABLE}) is (.+) ({_INTEGER})", body)
    if words and words[2] in _ORDER_WORDS:
        variable, relation, threshold = words[1], _ORDER_WORDS[words[2]], "0"
    elif forward:
        variable, relation, threshold = forward[1], forward[2], forward[3]
    elif reverse:
        variable, relation, threshold = reverse[3], _REVERSE_ORDER[reverse[2]], reverse[1]
    elif phrase and phrase[2] in _ORDER_PHRASES:
        variable, relation, threshold = phrase[1], _ORDER_PHRASES[phrase[2]], phrase[3]
    else:
        return original
    if not {f"{variable} is real", f"{variable} ∈ ℝ"}.intersection(assumptions):
        return original
    if {f"{variable} is not real", f"{variable} ∉ ℝ"}.intersection(assumptions):
        return original
    # Prefix with a distinct operator so arbitrary literal text cannot collide
    # with a normalized proposition. No logical implication beyond this rule.
    return f"{operator}:real_order", f"{variable} {relation} {threshold}"


def _signature(
    row: Mapping[str, Any], *, semantic: bool = False, strict: bool = False
) -> tuple[Any, ...] | None:
    scope = _scope(row)
    text = row.get("text")
    if (
        scope is None
        or (strict and not all(scope))
        or not isinstance(text, str)
        or not text.strip()
        or row.get("text_complete") is not True
        or row.get("status") not in OPEN_STATES
    ):
        return None
    sets = []
    for field in ("scope_assumptions", "depends_on", "basis_artifact_ids", "basis_step_ids"):
        values = row.get(field, [])
        if not isinstance(values, list) or any(not isinstance(item, str) for item in values):
            return None
        sets.append(tuple(sorted(set(values))))
    importance = row.get("importance")
    level = importance.get("level") if isinstance(importance, dict) else None
    claim = proposition(text)
    if semantic:
        claim = _semantic_proposition(claim, sets[0])
    return scope, claim, row.get("status"), row.get("kind"), level, *sets


def _dependencies_valid(row: Mapping[str, Any], by_id: Mapping[str, Mapping[str, Any]]) -> bool:
    """Unknown, cyclic or cross-scope dependencies cannot authorize grouping."""
    scope = _scope(row)
    pending = [(row["obligation_id"], False)]
    visiting: set[str] = set()
    finished: set[str] = set()
    while pending:
        identifier, leaving = pending.pop()
        if leaving:
            visiting.remove(identifier)
            finished.add(identifier)
            continue
        if identifier in finished:
            continue
        if identifier in visiting or identifier not in by_id:
            return False
        dependency = by_id[identifier]
        values = dependency.get("depends_on", [])
        if (
            _scope(dependency) != scope
            or not isinstance(values, list)
            or any(not isinstance(value, str) or not value for value in values)
            or len(set(values)) != len(values)
        ):
            return False
        visiting.add(identifier)
        pending.append((identifier, True))
        pending.extend((value, False) for value in values)
    return True


def _eligible(row: Mapping[str, Any], protected: set[str]) -> bool:
    importance = row.get("importance")
    return (
        row["obligation_id"] not in protected
        and not (isinstance(importance, dict) and importance.get("level") == "objective_blocking")
        and row.get("epistemic_status") != "current_investigator_open_obligation"
    )


def _strictly_subsumes(stronger: tuple[Any, ...], weaker: tuple[Any, ...]) -> bool:
    """A narrow, checkable conjunction rule; not a natural-language theorem prover.

    Both obligations must require proof, have the same exact scope and basis,
    and the weaker proposition must be an exact explicitly delimited conjunct.
    Other alleged implications remain distinct, even if a model endorses them.
    """
    if stronger[:1] != weaker[:1] or stronger[2:] != weaker[2:]:
        return False
    operator, body = stronger[1]
    weak_operator, weak_body = weaker[1]
    if operator != "prove" or weak_operator != "prove":
        return False
    if re.fullmatch(r"\([^()\n]+\)(?: and \([^()\n]+\)){1,7}", body) is None:
        return False
    conjuncts = re.findall(r"\(([^()\n]+)\)", body)
    return weak_body in conjuncts and body != weak_body


def validate_curation(
    ledger: Sequence[Mapping[str, Any]],
    raw: Mapping[str, Any],
    *,
    policy_version: str = ATTENTION_VERSION,
) -> dict[str, Any]:
    """Validate the entire batch before returning a replayable attention delta.

    No model-supplied field can change scientific status. No overlapping groups,
    transitive alias chains, or ungrounded subsumption are accepted. A later
    policy may accept additional explicitly verified semantic certificates.
    """
    version = _checkpoint_version(policy_version)
    strict = policy_version == ATTENTION_V2
    proposal = CurationProposal.model_validate(raw)
    revision = ledger_revision(ledger)
    if proposal.base_revision != revision:
        raise ValueError("Stale obligation curation revision")
    by_id = {row["obligation_id"]: row for row in ledger}
    protected = prerequisite_ids(ledger)
    groups = []
    seen: set[str] = set()
    for operation in proposal.operations:
        identifiers = sorted(operation.obligation_ids)
        if (
            len(set(identifiers)) != len(identifiers)
            or seen.intersection(identifiers)
            or not set(identifiers) <= by_id.keys()
            or protected.intersection(identifiers)
        ):
            raise ValueError("Invalid, overlapping or protected attention group")
        signatures = [_signature(by_id[item], strict=strict) for item in identifiers]
        if any(item is None for item in signatures):
            raise ValueError("Obligation scope or proposition is incomplete")
        canonical = identifiers[0]
        verification = "exact_scoped_proposition_v1"
        if operation.operation == "equivalence":
            if any(item != signatures[0] for item in signatures):
                if not strict:
                    raise ValueError("Obligation equivalence is not established")
                semantic = [
                    _signature(by_id[item], semantic=True, strict=True) for item in identifiers
                ]
                if any(item is None or item != semantic[0] for item in semantic):
                    raise ValueError("Obligation equivalence is not established")
                verification = "scoped_real_order_v1"
        else:
            # The canonical attention entry must be the *stronger* obligation,
            # not simply the lexicographically first identity.
            strong = [
                identifier
                for index, identifier in enumerate(identifiers)
                if (signature := signatures[index]) is not None
                and all(
                    other is not None and _strictly_subsumes(signature, other)
                    for position, other in enumerate(signatures)
                    if position != index
                )
            ]
            if len(strong) != 1:
                raise ValueError("Subsumption requires a verified implication certificate")
            canonical = strong[0]
            verification = "exact_conjunction_proof_v1"
        # Do not hide critical or current scientific requirements, even when
        # their literal propositions match.
        if any(
            not _eligible(by_id[identifier], protected)
            or (strict and not _dependencies_valid(by_id[identifier], by_id))
            for identifier in identifiers
        ):
            raise ValueError("Critical obligations cannot become aliases")
        seen.update(identifiers)
        groups.append(
            {
                "canonical_id": canonical,
                "alias_ids": [identifier for identifier in identifiers if identifier != canonical],
                "rationale": operation.rationale,
                "verification": verification,
            }
        )
    groups.sort(key=lambda group: group["canonical_id"])
    checkpoint = {"version": version, "base_revision": revision, "groups": groups}
    return {**checkpoint, "operation_id": _digest(checkpoint)}


def restore_aliases(
    ledger: Sequence[Mapping[str, Any]],
    checkpoint: Mapping[str, Any],
    *,
    policy_version: str | None = None,
) -> dict[str, str]:
    """Revalidate a stored administrative checkpoint without executing a model."""
    if policy_version is None:
        policy_version = (
            ATTENTION_V2 if checkpoint.get("version") == VERSION_V2 else ATTENTION_VERSION
        )
    if checkpoint.get("version") != _checkpoint_version(policy_version):
        raise ValueError("Unknown obligation curation checkpoint")
    groups = checkpoint.get("groups")
    if not isinstance(groups, list):
        raise TypeError("Invalid obligation curation checkpoint")
    raw = {
        "base_revision": checkpoint.get("base_revision"),
        "operations": [
            {
                "operation": (
                    "subsumption"
                    if group.get("verification") == "exact_conjunction_proof_v1"
                    else "equivalence"
                ),
                "obligation_ids": [group["canonical_id"], *group["alias_ids"]],
                "rationale": group["rationale"],
            }
            for group in groups
        ],
    }
    validated = validate_curation(ledger, raw, policy_version=policy_version)
    if validated != checkpoint:
        raise ValueError("Inconsistent obligation curation checkpoint")
    return {alias: group["canonical_id"] for group in groups for alias in group["alias_ids"]}


def deterministic_curation(
    ledger: Sequence[Mapping[str, Any]],
    *,
    policy_version: str = ATTENTION_VERSION,
) -> dict[str, Any]:
    """Find only independently checkable groups, never model-inferred truth."""
    protected = prerequisite_ids(ledger)
    _checkpoint_version(policy_version)
    strict = policy_version == ATTENTION_V2
    by_signature: dict[tuple[Any, ...], list[str]] = {}
    by_id = {row["obligation_id"]: row for row in ledger}
    for row in ledger:
        signature = _signature(row, semantic=strict, strict=strict)
        if (
            signature is not None
            and _eligible(row, protected)
            and (not strict or _dependencies_valid(row, by_id))
        ):
            by_signature.setdefault(signature, []).append(row["obligation_id"])
    operations = []
    for identifiers in sorted(sorted(group) for group in by_signature.values()):
        for start in range(0, len(identifiers), 8):
            batch = identifiers[start : start + 8]
            if len(batch) >= 2 and len(operations) < MAX_OPERATIONS:
                exact = [_signature(by_id[identifier]) for identifier in batch]
                reason = (
                    "Identical scoped proposition under conservative equivalence rules."
                    if all(item == exact[0] for item in exact)
                    else "Equivalent real-order proposition under exact scope and evidence rules."
                )
                operations.append(
                    {
                        "operation": "equivalence",
                        "obligation_ids": batch,
                        "rationale": reason,
                    }
                )
    return validate_curation(
        ledger,
        {"base_revision": ledger_revision(ledger), "operations": operations},
        policy_version=policy_version,
    )


def curated_dispatch_rows(
    ledger: Sequence[Mapping[str, Any]],
    checkpoint: Mapping[str, Any],
    *,
    policy_version: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Return detached dispatch rows; never lend mutable scientific ledger state."""
    aliases = restore_aliases(ledger, checkpoint, policy_version=policy_version)
    if checkpoint.get("version") == VERSION:
        return (
            [deepcopy(dict(row)) for row in ledger if row["obligation_id"] not in aliases],
            aliases,
        )
    # Preserve the original canonical row, not a synthesized proof claim.
    # Its attention position reflects the newest occurrence in its group.
    positions = {row["obligation_id"]: index for index, row in enumerate(ledger)}
    for alias, canonical in aliases.items():
        positions[canonical] = max(positions[canonical], positions[alias])
    selected = [deepcopy(dict(row)) for row in ledger if row["obligation_id"] not in aliases]
    selected.sort(key=lambda row: positions[row["obligation_id"]])
    return selected, aliases


def combine_checkpoints(
    ledger: Sequence[Mapping[str, Any]],
    deterministic: Mapping[str, Any],
    proposed: Mapping[str, Any],
    *,
    protected_ids: frozenset[str] = frozenset(),
    policy_version: str = ATTENTION_VERSION,
) -> dict[str, Any]:
    """Retain verified default groups; prioritize stronger verified proposals.

    Any human-reactivated member stays individually visible. Overlapping groups
    are not chained or partially applied. Both original checkpoints are
    validated before the combined administrative operation is constructed.
    """
    restore_aliases(ledger, deterministic, policy_version=policy_version)
    restore_aliases(ledger, proposed, policy_version=policy_version)
    seen: set[str] = set(protected_ids)
    operations = []
    for checkpoint in (proposed, deterministic):
        for group in checkpoint["groups"]:
            identifiers = [group["canonical_id"], *group["alias_ids"]]
            if seen.intersection(identifiers) or len(operations) >= MAX_OPERATIONS:
                continue
            seen.update(identifiers)
            operations.append(
                {
                    "operation": (
                        "subsumption"
                        if group["verification"] == "exact_conjunction_proof_v1"
                        else "equivalence"
                    ),
                    "obligation_ids": identifiers,
                    "rationale": group["rationale"],
                }
            )
    return validate_curation(
        ledger,
        {"base_revision": ledger_revision(ledger), "operations": operations},
        policy_version=policy_version,
    )
