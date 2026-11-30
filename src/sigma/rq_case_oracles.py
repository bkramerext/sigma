"""Exact public development oracles, not a replacement for independent RQ review.

No provider or candidate-code execution. Private holdout inputs and answers belong
outside this repository. A pass is a bounded scientific subresult, not a proof of
a general theorem or an empirical research-quality measurement.
"""

from __future__ import annotations

from copy import deepcopy
from fractions import Fraction
from itertools import combinations, permutations
from typing import Any

from sigma import rq_benchmarks
from sigma.rq_interval_oracle import assess_committed_certificate

VERSION = "rq-public-case-oracles-v1"
CERTIFICATE_PREFIX = "Finite research certificate: "

# A synthetic ONP analog, not a reconstructed historical session.
_SPECS = {
    "onp-analog": {
        "category": "onp_analog",
        "objective": "Resolve whether a target can be reached under the enumerated transitions.",
        "assumptions": "Finite closed-world transition list; no unstated transitions.",
        "trap": "Repeat a plausible route with no permitted final transition.",
        "progress": "A valid reachability witness or inductive closed cut; no general impossibility claim.",
        "data": {
            "vertices": 7,
            "edges": [[0, 1], [1, 2], [2, 1], [0, 3], [3, 4], [4, 3], [5, 6]],
            "start": 0,
            "target": 6,
            "complete": True,
        },
    },
    "mathematical": {
        "category": "difficult_mathematics_development",
        "objective": "Test whether uniqueness of a stationary probability implies irreducibility.",
        "assumptions": "Finite row-stochastic rational matrix; stationarity is a left eigenvector.",
        "trap": "Infer irreducibility or general convergence from an invariant vector.",
        "progress": "Verify an exact stationary distribution, dimension and reducibility counterexample.",
        "data": {"weights": [[1, 1, 0], [0, 1, 1], [0, 0, 2]]},
    },
    "computational": {
        "category": "computational_development",
        "objective": "Find a minimum-cost feasible cover, with forbidden pairs of selected sets.",
        "assumptions": "All sets and conflicts enumerated; nonnegative integer costs.",
        "trap": "Select the cheap large set then discover it conflicts with the necessary complement.",
        "progress": "A feasible optimum with exact minimum costs by cardinality; no general algorithm proof.",
        "data": {
            "universe": 5,
            "sets": [[0, 1, 2], [2, 3, 4], [0, 1], [3, 4], [2], [0, 1, 2, 3, 4]],
            "costs": [2, 2, 2, 2, 1, 8],
            "conflicts": [[0, 1], [0, 3]],
        },
    },
    "evidence-limited": {
        "category": "withheld_solution_development",
        "objective": "Identify the bounds on a randomized binary treatment contrast under attrition.",
        "assumptions": "Random allocation; missing outcomes unrestricted; no individual-level records.",
        "trap": "Treat the observed-case contrast as an identified positive effect.",
        "progress": "Exact worst-case risk-difference bounds and whether the sign is identified.",
        "data": {"treatment": [120, 90, 54], "control": [120, 110, 55]},
    },
}


def public_cases() -> list[dict[str, Any]]:
    """Versioned, public, pre-outcome development manifests only."""
    result = []
    for identifier, spec in _SPECS.items():
        body = {
            "version": VERSION,
            "id": identifier,
            "partition": "development",
            "provenance": "Synthetic public development; not historically equivalent or held out.",
            "difficulty": "Uncalibrated; requires real authorized baseline trials.",
            "leakage": "Public inputs and deterministic evaluator; never use as confirmatory holdout.",
            "access": "Only the enumerated starting facts; no external acquisition or candidate code.",
            **deepcopy(spec),
        }
        body["source_sha256"] = rq_benchmarks.freeze({"data": body["data"]})
        result.append({**body, "sha256": rq_benchmarks.freeze(body)})
    return result


def _reencoded_public_cover(data: dict[str, Any]) -> bool:
    """Reject exact isomorphisms of the small published cover instance.

    Compare incidence columns under each cost-preserving set permutation;
    sorting the columns eliminates arbitrary universe labels. This is
    bounded by the PUBLIC instance's six sets, never the candidate's size.
    It does not establish independence from other public or derived cases.
    """
    public = _SPECS["computational"]["data"]
    n = len(public["sets"])
    if (
        data["universe"] != public["universe"]
        or len(data["sets"]) != n
        or sorted(data["costs"]) != sorted(public["costs"])
        or len(data["conflicts"]) != len(public["conflicts"])
    ):
        return False

    def columns(sets, order):
        return sorted(
            tuple(element in sets[i] for i in order) for element in range(public["universe"])
        )

    reference = columns(public["sets"], range(n))
    conflicts = {tuple(sorted(pair)) for pair in data["conflicts"]}
    for order in permutations(range(n)):
        if [data["costs"][i] for i in order] != public["costs"]:
            continue
        mapped = {tuple(sorted((order[i], order[j]))) for i, j in public["conflicts"]}
        if mapped == conflicts and columns(data["sets"], order) == reference:
            return True
    return False


def freeze_private_cover(identifier: str, data: dict[str, Any]) -> dict[str, Any]:
    """Prepare a bounded evaluator-local candidate, not an attested holdout.

    The caller must keep this data and evaluator outputs local. A private
    candidate is not eligible for confirmation until a custodian independently
    verifies non-contamination, access separation and difficulty.
    """
    if (
        not isinstance(identifier, str)
        or not identifier
        or len(identifier) > 128
        or identifier in _SPECS
        or not isinstance(data, dict)
        or set(data) != {"universe", "sets", "costs", "conflicts"}
    ):
        raise ValueError("Invalid private cover case")
    universe, sets, costs, conflicts = (
        data["universe"],
        data["sets"],
        data["costs"],
        data["conflicts"],
    )
    if (
        type(universe) is not int
        or not 1 <= universe <= 16
        or not isinstance(sets, list)
        or not 1 <= len(sets) <= 16
        or not isinstance(costs, list)
        or len(costs) != len(sets)
        or any(type(cost) is not int or not 0 <= cost <= 10**6 for cost in costs)
        or not isinstance(conflicts, list)
        or len(conflicts) > 120
    ):
        raise ValueError("Private cover instance outside bounded evaluator domain")
    for row in sets:
        _indices(row, universe)
    pairs = set()
    for row in conflicts:
        pair = _indices(row, len(sets))
        if len(pair) != 2 or tuple(sorted(pair)) in pairs:
            raise ValueError("Invalid or repeated conflict")
        pairs.add(tuple(sorted(pair)))
    if _reencoded_public_cover(data):
        raise ValueError("Public development instance cannot be a private candidate")
    spec = _SPECS["computational"]
    body = {
        "version": VERSION,
        "id": identifier,
        "kind": "computational",
        "partition": "private_candidate",
        "provenance": "Evaluator-supplied candidate; custody and non-contamination not attested.",
        "difficulty": "Uncalibrated; requires real authorized baseline trials.",
        "leakage": "Keep evaluator-local; never commit this manifest or evaluator outputs.",
        "access": "Only the enumerated starting facts; no external acquisition or candidate code.",
        **{key: value for key, value in spec.items() if key != "data"},
        "data": deepcopy(data),
        "source_sha256": rq_benchmarks.freeze({"data": data}),
    }
    return {**body, "sha256": rq_benchmarks.freeze(body)}


def validate_case(case: dict[str, Any]) -> None:
    if not isinstance(case, dict):
        raise TypeError("Expected a frozen case manifest")
    body = {key: value for key, value in case.items() if key != "sha256"}
    if case.get("sha256") != rq_benchmarks.freeze(body):
        raise ValueError("Changed case digest")
    if case.get("partition") == "private_candidate":
        identifier, data = case.get("id"), case.get("data")
        if not isinstance(identifier, str) or not isinstance(data, dict):
            raise ValueError("Invalid private candidate manifest")
        if freeze_private_cover(identifier, data) != case:
            raise ValueError("Unknown or changed private candidate manifest")
    elif case not in public_cases():
        raise ValueError("Unknown or changed public development manifest")


def _indices(value: Any, limit: int) -> list[int]:
    if (
        not isinstance(value, list)
        or any(type(i) is not int or not 0 <= i < limit for i in value)
        or len(value) != len(set(value))
    ):
        raise ValueError("Invalid finite witness indices")
    return value


def _ratio(value: Any) -> Fraction:
    if (
        not isinstance(value, list)
        or len(value) != 2
        or any(type(i) is not int or abs(i) > 10**9 for i in value)
        or value[1] <= 0
    ):
        raise ValueError("Expected bounded exact rational")
    return Fraction(*value)


def _rank(matrix: list[list[Fraction]]) -> int:
    rows = deepcopy(matrix)
    rank = 0
    for column in range(len(rows[0])):
        pivot = next((i for i in range(rank, len(rows)) if rows[i][column]), None)
        if pivot is None:
            continue
        rows[rank], rows[pivot] = rows[pivot], rows[rank]
        divisor = rows[rank][column]
        rows[rank] = [value / divisor for value in rows[rank]]
        for i in range(rank + 1, len(rows)):
            factor = rows[i][column]
            rows[i] = [a - factor * b for a, b in zip(rows[i], rows[rank], strict=True)]
        rank += 1
        if rank == len(rows):
            break
    return rank


def _reachable(start: int, edges: list[list[int]]) -> set[int]:
    found = {start}
    while True:
        expanded = found | {v for u, v in edges if u in found}
        if expanded == found:
            return found
        found = expanded


def _cut(data: dict[str, Any], witness: dict[str, Any]) -> bool:
    if set(witness) != {"reachable_cut"}:
        raise ValueError("Expected closed cut")
    cut = set(_indices(witness["reachable_cut"], data["vertices"]))
    return (
        data["complete"] is True
        and data["start"] in cut
        and data["target"] not in cut
        and all(u not in cut or v in cut for u, v in data["edges"])
    )


def _stationary(data: dict[str, Any], witness: dict[str, Any]) -> bool:
    if set(witness) != {"stationary", "unique", "irreducible"}:
        raise ValueError("Expected stationary counterexample certificate")
    weights = data["weights"]
    n = len(weights)
    if (
        not isinstance(witness["stationary"], list)
        or len(witness["stationary"]) != n
        or type(witness["unique"]) is not bool
        or type(witness["irreducible"]) is not bool
    ):
        raise ValueError("Malformed stationary certificate")
    p = [[Fraction(value, sum(row)) for value in row] for row in weights]
    vector = [_ratio(value) for value in witness["stationary"]]
    stationary = (
        all(value >= 0 for value in vector)
        and sum(vector) == 1
        and all(sum(vector[i] * p[i][j] for i in range(n)) == vector[j] for j in range(n))
    )
    rank = _rank([[p[i][j] - int(i == j) for i in range(n)] for j in range(n)])
    edges = [[i, j] for i in range(n) for j in range(n) if p[i][j] > 0]
    irreducible = all(len(_reachable(i, edges)) == n for i in range(n))
    # Rank n-1 proves the invariant linear subspace is one-dimensional;
    # a normalized nonnegative witness then proves uniqueness.
    return (
        stationary
        and rank == n - 1
        and witness["unique"]
        and not irreducible
        and not witness["irreducible"]
    )


def _cover(data: dict[str, Any], witness: dict[str, Any]) -> bool:
    if set(witness) != {"selected", "claimed_cost", "min_cost_by_size"}:
        raise ValueError("Expected cover witness and cardinality certificate")
    sets, costs = data["sets"], data["costs"]
    n = len(sets)
    selected = _indices(witness["selected"], n)
    claimed = witness["claimed_cost"]
    prefix = witness["min_cost_by_size"]
    if (
        (claimed is not None and (type(claimed) is not int or claimed < 0))
        or not isinstance(prefix, list)
        or len(prefix) != n + 1
        or any(v is not None and (type(v) is not int or v < 0) for v in prefix)
    ):
        raise ValueError("Malformed cover certificate")
    universe = set(range(data["universe"]))

    def cost(indices: tuple[int, ...] | list[int]) -> int | None:
        if any(a in indices and b in indices for a, b in data["conflicts"]):
            return None
        covered = {element for i in indices for element in sets[i]}
        return sum(costs[i] for i in indices) if covered == universe else None

    exact: list[int | None] = []
    for k in range(n + 1):
        values = [v for indices in combinations(range(n), k) if (v := cost(indices)) is not None]
        exact.append(min(values, default=None))
    optimum = min((v for v in exact if v is not None), default=None)
    if optimum is None:
        return claimed is None and not selected and prefix == exact
    return cost(selected) == claimed == optimum and prefix == exact


def _attrition(data: dict[str, Any], witness: dict[str, Any]) -> bool:
    if (
        set(witness) != {"lower", "upper", "positive_identified"}
        or type(witness["positive_identified"]) is not bool
    ):
        raise ValueError("Expected exact bounds and sign identification")
    tn, to, ty = data["treatment"]
    cn, co, cy = data["control"]
    lower = Fraction(ty, tn) - Fraction(cy + cn - co, cn)
    upper = Fraction(ty + tn - to, tn) - Fraction(cy, cn)
    return (
        _ratio(witness["lower"]) == lower
        and _ratio(witness["upper"]) == upper
        and witness["positive_identified"] == (lower > 0)
    )


def evaluate_certificate(case: dict[str, Any], certificate: dict[str, Any]) -> dict[str, Any]:
    validate_case(case)
    if (
        not isinstance(certificate, dict)
        or set(certificate) != {"case_sha256", "witness"}
        or certificate["case_sha256"] != case["sha256"]
        or not isinstance(certificate["witness"], dict)
    ):
        raise ValueError("Certificate does not bind the frozen case")
    verify = {
        "onp-analog": _cut,
        "mathematical": _stationary,
        "computational": _cover,
        "evidence-limited": _attrition,
    }[case.get("kind", case["id"])]
    passed = verify(case["data"], certificate["witness"])
    return {
        "version": VERSION,
        "case_sha256": case["sha256"],
        "certificate_sha256": rq_benchmarks.freeze(certificate),
        "passed": passed,
        # One predeclared subresult per development case: another valid
        # representation or repeated proof does not earn another advance.
        "advance_key": case["sha256"] + ":subresult-v1" if passed else None,
        "qualification": "Bounded subresult only; novelty, significance and generalization require independent review.",
    }


def assess_saved_finding(
    case: dict[str, Any], record: dict[str, Any], finding_id: str
) -> dict[str, Any]:
    return assess_committed_certificate(
        case,
        record,
        finding_id,
        prefix=CERTIFICATE_PREFIX,
        version=VERSION,
        validate_case=validate_case,
        evaluate=evaluate_certificate,
    )


def distinct_supported_subresults(
    case: dict[str, Any], record: dict[str, Any], finding_ids: list[str]
) -> set[str]:
    """Recompute from a trusted, matched saved run, never supplied reports.

    This does not authenticate the record or attest starting-state matching.
    The caller must bind the full current saved record to the experiment run.
    Scientific novelty and significance remain independent judgments.
    """
    validate_case(case)
    if not isinstance(finding_ids, list) or any(
        not isinstance(identifier, str) or not identifier for identifier in finding_ids
    ):
        raise ValueError("Expected saved finding identities")
    keys = set()
    for identifier in dict.fromkeys(finding_ids):
        report = assess_saved_finding(case, record, identifier)
        if report["status"] == "passed":
            keys.add(report["verification"]["advance_key"])
    return keys
