"""Offline detector-v1 reporting; no provider dispatch or production integration."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from random import Random
from typing import Literal

from sigma.prose_campaign_ten import ANTIPATTERNS
from sigma.prose_detector import (
    Counts,
    Field,
    FieldKey,
    Span,
    _match_count,
    _matches,
    inventory,
    score,
    validate_spans,
)
from sigma.prose_detector_manifest import Annotation, Gold, adjudicated_gold

Metric = Literal["precision", "recall", "f1", "false_alarm_rate"]
METRICS: tuple[Metric, ...] = ("precision", "recall", "f1", "false_alarm_rate")


@dataclass(frozen=True)
class Report:
    categories: dict[str, Counts]
    documents: dict[str, dict[str, Counts]]
    families: dict[str, dict[str, Counts]]
    micro: Counts
    macro: dict[Metric, float | None]
    macro_defined: dict[Metric, int]
    words: int
    gold_per_thousand: float | None
    predicted_per_thousand: float | None
    ambiguous_labels: int
    ambiguous_hits: int
    excluded_hits: int
    support_hits: int


def _sum(rows: list[Counts]) -> Counts:
    return Counts(
        sum(row.tp for row in rows),
        sum(row.fp for row in rows),
        sum(row.fn for row in rows),
        sum(row.controls for row in rows),
        sum(row.false_alarms for row in rows),
    )


def _combine(rows: list[dict[str, Counts]]) -> dict[str, Counts]:
    return {category: _sum([row[category] for row in rows]) for category in ANTIPATTERNS}


def _metric(counts: Counts, metric: Metric) -> float | None:
    return getattr(counts, metric)


def evaluate(
    fields: tuple[Field, ...],
    gold: Gold,
    predicted: tuple[Span, ...],
    *,
    scanned_fields: tuple[FieldKey, ...],
    exact: bool = False,
) -> Report:
    """Exclude hits matching only ambiguous anchors; retain all decisive overlaps.

    Ambiguous and support-only matches are separately visible. Neither is
    credited as TP or charged as FP unless a decisive anchor also matches.
    A positive anchor still counts as missed when only its support is detected.
    """
    by_key = inventory(fields)
    if len({field.split for field in fields}) != 1:
        raise ValueError("Report one corpus split at a time")
    if len(scanned_fields) != len(by_key) or set(scanned_fields) != set(by_key):
        raise ValueError("Missing, duplicate or unknown scanned field")
    validate_spans((*gold.positive, *gold.negative, *gold.ambiguous), by_key, unique=True)
    validate_spans(gold.support, by_key, unique=True)
    validate_spans(predicted, by_key, unique=False)
    kept: list[Span] = []
    ambiguous_hits = 0
    support_hits = 0
    for hit in predicted:
        ambiguous = any(_matches(hit, anchor, exact=exact) for anchor in gold.ambiguous)
        decisive = any(
            _matches(hit, anchor, exact=exact) for anchor in (*gold.positive, *gold.negative)
        )
        support = any(_matches(hit, anchor, exact=exact) for anchor in gold.support)
        ambiguous_hits += int(ambiguous)
        support_hits += int(support)
        if decisive or not (ambiguous or support):
            kept.append(hit)

    documents: dict[str, dict[str, Counts]] = {}
    families: dict[str, list[dict[str, Counts]]] = {}
    for manuscript in sorted({field.manuscript for field in fields}):
        local = tuple(field for field in fields if field.manuscript == manuscript)

        def select(spans: tuple[Span, ...], identity: str = manuscript) -> tuple[Span, ...]:
            return tuple(span for span in spans if span.manuscript == identity)

        counts = score(
            local,
            select(gold.positive),
            select(tuple(kept)),
            select(gold.negative),
            scanned_fields=tuple(field.key for field in local),
            exact=exact,
        )
        documents[manuscript] = counts
        families.setdefault(local[0].family, []).append(counts)
    categories = _combine(list(documents.values()))
    micro = _sum(list(categories.values()))
    macro: dict[Metric, float | None] = {}
    defined: dict[Metric, int] = {}
    for metric in METRICS:
        values = [
            value for row in categories.values() if (value := _metric(row, metric)) is not None
        ]
        defined[metric] = len(values)
        macro[metric] = sum(values) / len(values) if values else None
    words = sum(len(field.text.split()) for field in fields)
    return Report(
        categories,
        documents,
        {family: _combine(rows) for family, rows in families.items()},
        micro,
        macro,
        defined,
        words,
        len(gold.positive) * 1000 / words if words else None,
        len(predicted) * 1000 / words if words else None,
        len(gold.ambiguous),
        ambiguous_hits,
        len(predicted) - len(kept),
        support_hits,
    )


@dataclass(frozen=True)
class Interval:
    lower: float | None
    upper: float | None
    defined_draws: int
    draws: int
    families: int


def bootstrap(
    report: Report,
    metric: Metric,
    *,
    category: str | None = None,
    draws: int = 1000,
    seed: int = 0,
) -> Interval:
    """Descriptive 95% percentile interval, resampling whole source families.

    Undefined resamples remain visible. With fewer than two families, no
    interval is reported. This is not a certification or independence test.
    """
    if metric not in METRICS or (category is not None and category not in ANTIPATTERNS):
        raise ValueError("Unknown metric or category")
    if type(draws) is not int or not 1 <= draws <= 10_000:
        raise ValueError("Invalid bootstrap draw count")
    rows = [
        counts[category] if category is not None else _sum(list(counts.values()))
        for _, counts in sorted(report.families.items())
    ]
    if len(rows) < 2:
        return Interval(None, None, 0, draws, len(rows))
    rng = Random(seed)
    values: list[float] = []
    for _ in range(draws):
        sample = _sum([rng.choice(rows) for _ in rows])
        value = _metric(sample, metric)
        if value is not None:
            values.append(value)
    values.sort()
    if not values:
        return Interval(None, None, 0, draws, len(rows))
    return Interval(
        values[int(0.025 * (len(values) - 1))],
        values[int(0.975 * (len(values) - 1))],
        len(values),
        draws,
        len(rows),
    )


def stability(
    fields: tuple[Field, ...],
    a: tuple[Span, ...],
    b: tuple[Span, ...],
    *,
    exact: bool = False,
) -> dict[str, float | None]:
    """Matched multiset Jaccard by category; duplicate detections stay visible."""
    by_key = inventory(fields)
    validate_spans(a, by_key, unique=False)
    validate_spans(b, by_key, unique=False)
    result: dict[str, float | None] = {}
    for category in ANTIPATTERNS:
        left = tuple(span for span in a if span.category == category)
        right = tuple(span for span in b if span.category == category)
        matched = sum(
            _match_count(
                tuple(span for span in left if span.key == key),
                tuple(span for span in right if span.key == key),
                exact=exact,
            )
            for key in by_key
        )
        union = len(left) + len(right) - matched
        result[category] = matched / union if union else None
    return result


@dataclass(frozen=True)
class Trial:
    identity: str
    status: Literal["complete", "partial", "failed"]
    calls: int
    cost_micros: int | None
    reason: str = ""


@dataclass(frozen=True)
class TrialTotals:
    planned: int
    complete: int
    partial: int
    failed: int
    missing: int
    calls: int
    known_cost_micros: int
    unknown_cost_trials: int


def trial_totals(planned: tuple[str, ...], trials: tuple[Trial, ...]) -> TrialTotals:
    """Count all preregistered attempts, including unrun, partial and failed."""
    if not planned or len(set(planned)) != len(planned) or any(not item for item in planned):
        raise ValueError("Invalid planned trial inventory")
    seen: set[str] = set()
    for trial in trials:
        if (
            trial.identity not in planned
            or trial.identity in seen
            or trial.status not in ("complete", "partial", "failed")
            or type(trial.calls) is not int
            or trial.calls < 0
            or (
                trial.cost_micros is not None
                and (type(trial.cost_micros) is not int or trial.cost_micros < 0)
            )
            or (trial.status != "complete" and not trial.reason.strip())
        ):
            raise ValueError("Invalid trial record")
        seen.add(trial.identity)
    return TrialTotals(
        len(planned),
        sum(trial.status == "complete" for trial in trials),
        sum(trial.status == "partial" for trial in trials),
        sum(trial.status == "failed" for trial in trials),
        len(planned) - len(trials),
        sum(trial.calls for trial in trials),
        sum(trial.cost_micros or 0 for trial in trials),
        sum(trial.cost_micros is None for trial in trials),
    )



@dataclass(frozen=True)
class Agreement:
    compared: int
    agreed: int

    @property
    def fraction(self) -> float | None:
        return self.agreed / self.compared if self.compared else None


def reviewer_agreement(
    fields: tuple[Field, ...], annotations: tuple[Annotation, ...]
) -> dict[str, Agreement]:
    """Raw pairwise pre-adjudication verdict agreement on shared anchor candidates.

    This does not measure independently discovered span agreement. Use stability
    on the reviewers' original independently located spans for that question.
    """
    adjudicated_gold(fields, annotations)
    result: dict[str, Agreement] = {}
    for category in ANTIPATTERNS:
        pairs = [
            (a, b)
            for row in annotations
            if row.anchor.category == category
            for a, b in combinations(row.votes, 2)
        ]
        result[category] = Agreement(len(pairs), sum(a.verdict == b.verdict for a, b in pairs))
    return result


@dataclass(frozen=True)
class Repeat:
    identity: str
    hits: tuple[Span, ...]
    scanned_fields: tuple[FieldKey, ...]


def repeated_stability(
    fields: tuple[Field, ...], repeats: tuple[Repeat, ...], *, exact: bool = False
) -> dict[tuple[str, str], dict[str, float | None]]:
    """Pairwise stability for complete repeats of the same frozen field inventory."""
    by_key = inventory(fields)
    if len(repeats) < 2 or len({run.identity for run in repeats}) != len(repeats):
        raise ValueError("Distinct repeat identities required")
    for run in repeats:
        if (
            not run.identity.strip()
            or len(run.scanned_fields) != len(by_key)
            or set(run.scanned_fields) != set(by_key)
        ):
            raise ValueError("Incomplete repeat field receipt")
        validate_spans(run.hits, by_key, unique=False)
    ordered = sorted(repeats, key=lambda run: run.identity)
    return {
        (a.identity, b.identity): stability(fields, a.hits, b.hits, exact=exact)
        for a, b in combinations(ordered, 2)
    }
