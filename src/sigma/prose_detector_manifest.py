"""Versioned private-corpus sealing and annotation provenance for detector-v1.

The digest is a commitment to a supplied corpus and protocol, not proof that
the corpus is unseen, the licenses are valid, or the reviewers are independent.
Keep held-out payloads and labels with an independent custodian.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from hashlib import sha256
from typing import Literal

from sigma.prose_campaign_ten import ANTIPATTERNS
from sigma.prose_detector import VERSION, Field, Span, _matches, inventory, validate_spans

Verdict = Literal["positive", "negative", "ambiguous"]
Domain = Literal["policy", "math", "engineering", "science"]
Kind = Literal["natural", "synthetic"]


@dataclass(frozen=True)
class Source:
    manuscript: str
    reference: str
    rights: str
    domain: Domain
    kind: Kind
    commission: str


@dataclass(frozen=True)
class Vote:
    reviewer: str
    verdict: Verdict
    reason: str


@dataclass(frozen=True)
class Annotation:
    anchor: Span
    support: tuple[Span, ...]
    votes: tuple[Vote, ...]
    verdict: Verdict
    adjudicator: str
    reason: str


@dataclass(frozen=True)
class Protocol:
    detector_prompt: str
    author_prompt: str
    review_prompt: str
    model_configuration: str
    measurement_rules: str
    gate_rules: str
    order_seed: int


@dataclass(frozen=True)
class Gold:
    positive: tuple[Span, ...]
    negative: tuple[Span, ...]
    ambiguous: tuple[Span, ...]
    support: tuple[Span, ...] = ()


def _nonblank(*values: str) -> bool:
    return all(value.strip() for value in values)


def _verdict(value: str) -> bool:
    return value in ("positive", "negative", "ambiguous")


def adjudicated_gold(fields: tuple[Field, ...], annotations: tuple[Annotation, ...]) -> Gold:
    """Only designated anchors count as occurrences; support spans are evidence.

    Disagreements require a distinct adjudicator. Ambiguous anchors remain
    explicit and are not gold positives or negatives. The score() caller must
    report any detections on ambiguous anchors separately, not silently count
    them as confirmed semantic errors. Reviewer identifiers are attestations.
    """
    by_key = inventory(fields)
    validate_spans(tuple(row.anchor for row in annotations), by_key, unique=True)
    positive: list[Span] = []
    negative: list[Span] = []
    ambiguous: list[Span] = []
    for row in annotations:
        validate_spans(row.support, by_key, unique=True)
        if any(
            span == row.anchor
            or span.manuscript != row.anchor.manuscript
            or span.category != row.anchor.category
            for span in row.support
        ):
            raise ValueError("Invalid grouped supporting span")
        if not _verdict(row.verdict) or not _nonblank(row.adjudicator, row.reason):
            raise ValueError("Invalid adjudication")
        reviewers = {vote.reviewer for vote in row.votes}
        if len(reviewers) != len(row.votes) or len(reviewers) < 2:
            raise ValueError("At least two distinct reviewer votes required")
        if any(
            not _verdict(vote.verdict) or not _nonblank(vote.reviewer, vote.reason)
            for vote in row.votes
        ):
            raise ValueError("Invalid reviewer vote")
        agreed = {vote.verdict for vote in row.votes}
        if len(agreed) == 1 and row.verdict not in agreed:
            raise ValueError("Final verdict contradicts unanimous votes")
        if len(agreed) > 1 and row.adjudicator in reviewers:
            raise ValueError("Disagreement requires an independent adjudicator")
        {"positive": positive, "negative": negative, "ambiguous": ambiguous}[row.verdict].append(
            row.anchor
        )
    if any(_matches(a, b, exact=False) for a in positive for b in negative):
        raise ValueError("Conflicting positive and negative annotations")
    # Shared context is allowed; an independently adjudicated anchor always
    # takes priority over its use as supporting evidence elsewhere.
    support = {span for row in annotations for span in row.support}
    support.difference_update((*positive, *negative, *ambiguous))
    return Gold(
        tuple(sorted(positive)),
        tuple(sorted(negative)),
        tuple(sorted(ambiguous)),
        tuple(sorted(support)),
    )


def seal(
    fields: tuple[Field, ...],
    sources: tuple[Source, ...],
    annotations: tuple[Annotation, ...],
    protocol: Protocol,
) -> str:
    """Hash canonical input bytes, source metadata, labels and frozen protocol."""
    by_key = inventory(fields)
    by_manuscript = {source.manuscript: source for source in sources}
    if len(by_manuscript) != len(sources) or set(by_manuscript) != {
        field.manuscript for field in fields
    }:
        raise ValueError("Missing or duplicate source record")
    for source in sources:
        if (
            not _nonblank(source.reference, source.rights, source.commission)
            or source.domain not in ("policy", "math", "engineering", "science")
            or source.kind not in ("natural", "synthetic")
        ):
            raise ValueError("Invalid source provenance")
    if (
        not _nonblank(
            protocol.detector_prompt,
            protocol.author_prompt,
            protocol.review_prompt,
            protocol.model_configuration,
            protocol.measurement_rules,
            protocol.gate_rules,
        )
        or type(protocol.order_seed) is not int
    ):
        raise ValueError("Incomplete frozen protocol")
    # Fail closed on exact nonempty duplicate editable text across splits.
    # A future reviewed boilerplate exception must be explicit and sealed.
    text_splits: dict[str, str] = {}
    for field in fields:
        if field.text.strip() and text_splits.setdefault(field.text, field.split) != field.split:
            raise ValueError("Exact text leaks across corpus splits")
    reference_families: dict[str, str] = {}
    for source in sources:
        family = next(field.family for field in fields if field.manuscript == source.manuscript)
        if reference_families.setdefault(source.reference, family) != family:
            raise ValueError("Source reference assigned to multiple families")
    adjudicated_gold(fields, annotations)

    # Normalize input ordering without normalizing text or Unicode. Changes to
    # even one character in evidence, reasons, prompts or gates change the seal.
    payload = {
        "version": VERSION,
        "catalog": ANTIPATTERNS,
        "fields": [asdict(field) for _, field in sorted(by_key.items())],
        "sources": [asdict(source) for _, source in sorted(by_manuscript.items())],
        "annotations": [
            asdict(
                Annotation(
                    row.anchor,
                    tuple(sorted(row.support)),
                    tuple(sorted(row.votes, key=lambda vote: vote.reviewer)),
                    row.verdict,
                    row.adjudicator,
                    row.reason,
                )
            )
            for row in sorted(annotations, key=lambda row: row.anchor)
        ],
        "protocol": asdict(protocol),
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


def verify_seal(
    expected: str,
    fields: tuple[Field, ...],
    sources: tuple[Source, ...],
    annotations: tuple[Annotation, ...],
    protocol: Protocol,
) -> None:
    if seal(fields, sources, annotations, protocol) != expected:
        raise ValueError("Frozen corpus or protocol has changed")
