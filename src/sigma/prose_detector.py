"""Provider-free measurement primitives for prose detector-v1 (#1313).

This experimental module does not invoke providers or change the publication
pipeline. A valid score measures agreement with supplied labels, not semantic
fidelity or independently established editorial quality.
"""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from hashlib import sha256
from itertools import groupby
from typing import Literal

from sigma.prose_campaign_ten import ANTIPATTERNS

VERSION = "detector-v1"
Split = Literal["development", "calibration", "holdout"]
FieldKey = tuple[str, str]


@dataclass(frozen=True)
class Field:
    manuscript: str
    family: str
    split: Split
    path: str
    text: str
    context: str = ""

    @property
    def key(self) -> FieldKey:
        return self.manuscript, self.path


@dataclass(frozen=True, order=True)
class Span:
    manuscript: str
    path: str
    category: str
    start: int
    end: int
    quote: str

    @property
    def key(self) -> FieldKey:
        return self.manuscript, self.path


@dataclass(frozen=True)
class Counts:
    tp: int
    fp: int
    fn: int
    controls: int
    false_alarms: int

    @property
    def precision(self) -> float | None:
        total = self.tp + self.fp
        return self.tp / total if total else None

    @property
    def recall(self) -> float | None:
        total = self.tp + self.fn
        return self.tp / total if total else None

    @property
    def f1(self) -> float | None:
        total = 2 * self.tp + self.fp + self.fn
        return 2 * self.tp / total if total else None

    @property
    def false_alarm_rate(self) -> float | None:
        return self.false_alarms / self.controls if self.controls else None


def inventory(fields: tuple[Field, ...]) -> dict[FieldKey, Field]:
    """Reject family leakage, repeated fields and inconsistent manuscript identity."""
    result: dict[FieldKey, Field] = {}
    families: dict[str, Split] = {}
    manuscripts: dict[str, tuple[str, Split]] = {}
    for field in fields:
        if (
            not field.manuscript.strip()
            or not field.family.strip()
            or not field.path.strip()
            or field.split not in ("development", "calibration", "holdout")
            or field.key in result
        ):
            raise ValueError("Invalid or duplicate field")
        if families.setdefault(field.family, field.split) != field.split:
            raise ValueError("Source family leaks across splits")
        identity = (field.family, field.split)
        if manuscripts.setdefault(field.manuscript, identity) != identity:
            raise ValueError("Inconsistent manuscript identity")
        result[field.key] = field
    if not result:
        raise ValueError("Empty field inventory")
    return result


def detector_packet(fields: tuple[Field, ...]) -> list[dict[str, str]]:
    """Only expose text and stable field identities, never labels or split membership."""
    return [
        {
            "manuscript": field.manuscript,
            "path": field.path,
            "text": field.text,
            "context": field.context,
        }
        for _, field in sorted(inventory(fields).items())
    ]


def field_digests(fields: tuple[Field, ...]) -> dict[FieldKey, str]:
    return {
        key: sha256(field.text.encode("utf-8")).hexdigest()
        for key, field in inventory(fields).items()
    }


def validate_spans(spans: tuple[Span, ...], fields: dict[FieldKey, Field], *, unique: bool) -> None:
    if unique and len(set(spans)) != len(spans):
        raise ValueError("Duplicate annotation")
    for span in spans:
        field = fields.get(span.key)
        if (
            field is None
            or span.category not in ANTIPATTERNS
            or type(span.start) is not int
            or type(span.end) is not int
            or not 0 <= span.start < span.end <= len(field.text)
            or field.text[span.start : span.end] != span.quote
            or not span.quote.strip()
        ):
            raise ValueError("Invalid category, locator or exact quotation")


def _matches(a: Span, b: Span, *, exact: bool) -> bool:
    if a.key != b.key or a.category != b.category:
        return False
    if exact:
        return a.start == b.start and a.end == b.end
    overlap = min(a.end, b.end) - max(a.start, b.start)
    union = max(a.end, b.end) - min(a.start, b.start)
    return overlap > 0 and 2 * overlap >= union


def _match_count(gold: tuple[Span, ...], predicted: tuple[Span, ...], *, exact: bool) -> int:
    """Maximum-cardinality matching; one prediction cannot explain two labels.

    Sorted inputs and deterministic augmenting paths avoid order-dependent greedy
    counts. Duplicate predictions are separate vertices, hence unmatched copies
    remain false positives.
    """
    left = sorted(gold)
    right = sorted(predicted)
    # Bound comparisons per field/category; overflow is a visible unavailable
    # result, not a partial score. Traverse augmenting paths iteratively.
    if len(left) * len(right) > 2_000_000:
        raise ValueError("Span matching comparison budget exceeded")
    neighbors = [
        [j for j, candidate in enumerate(right) if _matches(label, candidate, exact=exact)]
        for label in left
    ]
    owner: dict[int, int] = {}
    assigned: dict[int, int] = {}
    for root in range(len(left)):
        queue = deque([root])
        parents: dict[int, int] = {}
        seen_left = {root}
        while queue:
            i = queue.popleft()
            for j in neighbors[i]:
                if j in parents:
                    continue
                parents[j] = i
                if j not in owner:
                    # Reverse the alternating path.
                    while True:
                        i = parents[j]
                        previous = assigned.get(i)
                        owner[j] = i
                        assigned[i] = j
                        if previous is None:
                            break
                        j = previous
                    queue.clear()
                    break
                next_left = owner[j]
                if next_left not in seen_left:
                    seen_left.add(next_left)
                    queue.append(next_left)
            else:
                continue
            break
    return len(owner)


def score(
    fields: tuple[Field, ...],
    gold: tuple[Span, ...],
    predicted: tuple[Span, ...],
    controls: tuple[Span, ...],
    *,
    scanned_fields: tuple[FieldKey, ...],
    exact: bool = False,
) -> dict[str, Counts]:
    """Score editable text only; context is never an eligible span.

    Control alarms count any matching detection, independently of whether that
    detection also matches gold. Strict and relaxed modes apply to both.
    Malformed or incomplete runs fail closed.
    """
    by_key = inventory(fields)
    if len({field.split for field in fields}) != 1:
        raise ValueError("Score one corpus split at a time")
    if len(scanned_fields) != len(by_key) or set(scanned_fields) != set(by_key):
        raise ValueError("Missing, duplicate or unknown scanned field")
    validate_spans(gold, by_key, unique=True)
    validate_spans(predicted, by_key, unique=False)
    validate_spans(controls, by_key, unique=True)
    if any(_matches(a, b, exact=False) for a in gold for b in controls):
        raise ValueError("Conflicting positive and negative annotations")

    def group_key(span: Span) -> tuple[str, FieldKey]:
        return span.category, span.key

    def grouped(spans: tuple[Span, ...]) -> dict[tuple[str, FieldKey], tuple[Span, ...]]:
        return {
            key: tuple(values)
            for key, values in groupby(sorted(spans, key=group_key), key=group_key)
        }

    expected, observed = grouped(gold), grouped(predicted)
    tp: Counter[str] = Counter()
    for key, labels in expected.items():
        tp[key[0]] += _match_count(labels, observed.get(key, ()), exact=exact)
    actual = Counter(span.category for span in gold)
    emitted = Counter(span.category for span in predicted)
    negative = Counter(span.category for span in controls)
    alarms = Counter(
        control.category
        for control in controls
        if any(_matches(control, hit, exact=exact) for hit in observed.get(group_key(control), ()))
    )
    return {
        category: Counts(
            tp[category],
            emitted[category] - tp[category],
            actual[category] - tp[category],
            negative[category],
            alarms[category],
        )
        for category in ANTIPATTERNS
    }
