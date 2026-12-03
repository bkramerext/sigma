"""Bounded, exact passage retrieval from immutable paper evidence."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sigma import paper_source_citations

_WORDS = re.compile(r"[^\W_]+", re.UNICODE)
_STOP = {
    "a",
    "an",
    "as",
    "at",
    "be",
    "by",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "to",
    "the",
    "and",
    "for",
    "about",
    "analysis",
    "describe",
    "evidence",
    "explain",
    "paper",
    "research",
    "section",
    "their",
    "these",
    "those",
    "which",
    "with",
}
_ADVERSE = re.compile(
    r"objection|contradict|counterexample|negative|failure|failed|limitation|"
    r"caveat|unresolved|obligation|no evidence|not established|not verified",
    re.IGNORECASE,
)
_SUBSTANTIVE = re.compile(
    r"proof|reasoning|argument|result|conclusion|finding|construction|invariant|verification",
    re.IGNORECASE,
)
_WINDOW = 4_000
_OVERLAP = 600


def _terms(text: str) -> set[str]:
    return {word for word in _WORDS.findall(text.casefold()) if word not in _STOP}


@dataclass(frozen=True)
class _Passage:
    record: dict[str, Any]
    text: str
    encoding: str
    start: int
    end: int
    terms: set[str]
    adverse: bool
    order: int

    def excerpt(self, start: int, end: int) -> dict[str, Any]:
        row = {
            "source_ref": self.record["source_ref"],
            "field": self.record["field"],
            "content_excerpt": self.text[start:end],
            "truncated": start != 0 or end != len(self.text),
            "start_offset": start,
            "end_offset": end,
            "original_length": len(self.text),
            "text_encoding": self.encoding,
        }
        for key in ("source_material_disposition", "source_origin"):
            if key in self.record:
                row[key] = self.record[key]
        return row


class PassageIndex:
    """Cache windows only for referenced sources; never alter the frozen records."""

    def __init__(
        self,
        records: list[dict[str, Any]],
        encode: Callable[[Any], bytes],
    ) -> None:
        self._records: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for record in records:
            self._records[record["source_ref"]].append(record)
        self._cache: dict[str, list[_Passage]] = {}
        self._encode = encode

    def _passages(self, source_ref: str) -> list[_Passage]:
        if source_ref in self._cache:
            return self._cache[source_ref]
        passages: list[_Passage] = []
        for record in self._records.get(source_ref, []):
            content = record["content"]
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            encoding = "original_text" if isinstance(content, str) else "json"
            if not text.strip():
                continue
            field = str(record["field"])
            for start in range(0, len(text), _WINDOW - _OVERLAP):
                end = min(len(text), start + _WINDOW)
                # Adjacent windows overlap; prefer a nearby natural break
                # without losing any characters at a window boundary.
                if end < len(text):
                    boundary = max(
                        text.rfind("\n", end - 400, end), text.rfind(" ", end - 400, end)
                    )
                    if boundary > start:
                        end = boundary + 1
                excerpt = text[start:end]
                passages.append(
                    _Passage(
                        record,
                        text,
                        encoding,
                        start,
                        end,
                        _terms(excerpt),
                        bool(_ADVERSE.search(field) or _ADVERSE.search(excerpt)),
                        len(passages),
                    )
                )
                if end == len(text):
                    break
        self._cache[source_ref] = passages
        return passages

    def select(
        self,
        source_refs: set[str],
        purpose: str,
        byte_limit: int,
        *,
        require_relevance: bool = False,
        prefer_supplied: bool = False,
    ) -> list[dict[str, Any]]:
        if byte_limit < 2:
            return []
        query = _terms(purpose)
        all_passages = [passage for ref in sorted(source_refs) for passage in self._passages(ref)]
        candidates = [
            passage for passage in all_passages if not require_relevance or query & passage.terms
        ]
        by_field: dict[tuple[str, str], list[_Passage]] = defaultdict(list)
        for passage in all_passages:
            by_field[(passage.record["source_ref"], passage.record["field"])].append(passage)

        def rank(passage: _Passage) -> tuple[int, int, int, int, int, str, int]:
            return (
                -int(prefer_supplied and "source_material_disposition" in passage.record),
                -len(query & passage.terms),
                -int(passage.adverse),
                -int(bool(_SUBSTANTIVE.search(str(passage.record["field"])))),
                -len(query & _terms(str(passage.record["field"]))),
                passage.record["source_ref"],
                passage.order,
            )

        candidates.sort(key=rank)
        # First give each selected source a relevant (or explicitly contextual)
        # passage. Then fill remaining space in relevance/adverse-evidence order.
        first: list[_Passage] = []
        rest: list[_Passage] = []
        seen: set[str] = set()
        for passage in candidates:
            ref = passage.record["source_ref"]
            (rest if ref in seen else first).append(passage)
            seen.add(ref)
        result: list[dict[str, Any]] = []
        used = 2
        selected: dict[tuple[str, str], list[tuple[int, int]]] = defaultdict(list)

        def take(passage: _Passage, budget: int, *, contiguous: bool = False) -> bool:
            nonlocal used
            key = (passage.record["source_ref"], passage.record["field"])
            if any(start <= passage.start and passage.end <= end for start, end in selected[key]):
                return False
            separator = int(bool(result))
            allowance = min(budget, byte_limit - used - separator)
            if allowance <= 0:
                return False
            candidate = passage.excerpt(passage.start, passage.end)
            size = len(self._encode(candidate))
            if size > allowance:
                # Fit an exact contiguous slice around the best query match.
                # A short residual budget should not discard a whole record.
                window = passage.text[passage.start : passage.end]
                match = next(
                    (word for word in _WORDS.finditer(window) if word.group().casefold() in query),
                    None,
                )
                center = passage.start + (match.start() if match else 0)
                low, high = 1, passage.end - passage.start
                best: dict[str, Any] | None = None
                best_size = 0
                while low <= high:
                    width = (low + high) // 2
                    start = max(passage.start, min(center - width // 3, passage.end - width))
                    end = start + width
                    row = passage.excerpt(start, end)
                    encoded = len(self._encode(row))
                    if encoded <= allowance:
                        best, best_size = row, encoded
                        low = width + 1
                    else:
                        high = width - 1
                if best is None or not best["content_excerpt"].strip():
                    return False
                if match and not (
                    best["start_offset"] <= passage.start + match.start()
                    and best["end_offset"] >= passage.start + match.end()
                ):
                    return False
                candidate, size = best, best_size
            if any(
                start <= candidate["start_offset"] and candidate["end_offset"] <= end
                for start, end in selected[key]
            ):
                return False
            if contiguous and not any(
                candidate["start_offset"] <= end and candidate["end_offset"] >= start
                for start, end in selected[key]
            ):
                return False
            result.append(candidate)
            selected[key].append((candidate["start_offset"], candidate["end_offset"]))
            used += size + separator
            return True

        # Keep one distinct adverse passage per linked source in contention
        # with constructive evidence, instead of letting repeated positive
        # windows exhaust the budget before a material qualification appears.
        adverse_refs = {row.record["source_ref"] for row in first if row.adverse}
        adverse: list[_Passage] = []
        for passage in rest:
            ref = passage.record["source_ref"]
            if passage.adverse and ref not in adverse_refs:
                adverse.append(passage)
                adverse_refs.add(ref)
        constructive_refs = {
            row.record["source_ref"]
            for row in first
            if _SUBSTANTIVE.search(str(row.record["field"])) and not row.adverse
        }
        constructive: list[_Passage] = []
        for passage in rest:
            ref = passage.record["source_ref"]
            if (
                ref not in constructive_refs
                and _SUBSTANTIVE.search(str(passage.record["field"]))
                and not passage.adverse
            ):
                constructive.append(passage)
                constructive_refs.add(ref)
        priority = first + adverse + constructive
        for index, passage in enumerate(priority):
            take(passage, (byte_limit - used) // (len(priority) - index))
        # Extend a selected substantive passage through neighboring windows
        # before spending the residual budget on disconnected keyword hits.
        # Grow both directions from the selected interval; do not imply that
        # an omitted proof prefix/suffix was inspected.
        neighbors: list[list[_Passage]] = []
        for passage in priority:
            key = (passage.record["source_ref"], passage.record["field"])
            if not _SUBSTANTIVE.search(key[1]) or not selected[key]:
                continue
            field = by_field[key]
            position = next(i for i, item in enumerate(field) if item is passage)
            adjacent: list[_Passage] = []
            for distance in range(1, len(field)):
                for offset in (-distance, distance):
                    if 0 <= position + offset < len(field):
                        adjacent.append(field[position + offset])
            neighbors.append(adjacent)
        # Interleave expansion across selected arguments; keep the first
        # adverse/source pass intact. Only contiguous neighbors are eligible.
        for distance in range(max(map(len, neighbors), default=0)):
            for group in neighbors:
                if distance >= len(group):
                    continue
                passage = group[distance]
                key = (passage.record["source_ref"], passage.record["field"])
                if any(
                    passage.start <= end and passage.end >= start for start, end in selected[key]
                ):
                    take(passage, byte_limit - used, contiguous=True)
        for passage in rest:
            take(passage, byte_limit - used)
        # A small first-pass share is not a reason to lose available evidence.
        for passage in first:
            if not selected[(passage.record["source_ref"], passage.record["field"])]:
                take(passage, byte_limit - used)
        result.sort(key=lambda row: (row["source_ref"], row["field"], row["start_offset"]))
        return result


def supplied_records(package: dict[str, Any]) -> list[dict[str, Any]]:
    """Only exact saved retrieved text, never an unread current pointer as a read."""
    result = []
    for source in package.get("sources", []):
        scope = source.get("source_material_scope")
        data = source.get("data")
        if not isinstance(scope, dict) or not isinstance(data, dict):
            continue
        disposition = scope.get("disposition")
        excerpt = data.get("excerpt")
        if (
            disposition in {"historical_only", "prior_read_matches_selection"}
            and data.get("status") == "retrieved"
            and not data.get("retracted")
            and not data.get("retracted_by_artifact_ids")
            and isinstance(excerpt, str)
            and excerpt.strip()
            and (
                "excerpt_sha256" not in data
                or data["excerpt_sha256"] == hashlib.sha256(excerpt.encode()).hexdigest()
            )
        ):
            result.append(
                {
                    "source_ref": source["id"],
                    "field": "excerpt",
                    "content": excerpt,
                    "source_material_disposition": disposition,
                }
            )
    return result


def optional_records(package: dict[str, Any]) -> list[dict[str, Any]]:
    """Expose only exact saved optional versions, without implying supplied status."""
    result = []
    for source in package.get("sources", []):
        if source.get("kind") not in {"external_source", "external_scholarly_source"}:
            continue
        data = source.get("data")
        if not isinstance(data, dict) or source.get("source_material_scope") is not None:
            continue
        ref = paper_source_citations.saved_optional_ref(data)
        if ref is None or source.get("id") != ref:
            continue
        result.append(
            {
                "source_ref": ref,
                "field": "excerpt",
                "content": data["excerpt"],
                "source_origin": "optional_external_evidence",
            }
        )
    return result
