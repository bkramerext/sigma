"""Bounded, exact passage retrieval from immutable paper evidence."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

_WORDS = re.compile(r"[^\W_]+", re.UNICODE)
_STOP = {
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
_WINDOW = 4_000
_OVERLAP = 600


def _terms(text: str) -> set[str]:
    return {
        word
        for word in _WORDS.findall(text.casefold())
        if (len(word) >= 3 or word.isdigit()) and word not in _STOP
    }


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
        if "source_material_disposition" in self.record:
            row["source_material_disposition"] = self.record["source_material_disposition"]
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
    ) -> list[dict[str, Any]]:
        if byte_limit < 2:
            return []
        query = _terms(purpose)
        candidates = [
            passage
            for ref in sorted(source_refs)
            for passage in self._passages(ref)
            if not require_relevance or query & passage.terms
        ]

        def rank(passage: _Passage) -> tuple[int, int, int, str, int]:
            return (
                -len(query & passage.terms),
                -int(passage.adverse),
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

        def take(passage: _Passage, budget: int) -> None:
            nonlocal used
            key = (passage.record["source_ref"], passage.record["field"])
            if any(start <= passage.start and passage.end <= end for start, end in selected[key]):
                return
            separator = int(bool(result))
            allowance = min(budget, byte_limit - used - separator)
            if allowance <= 0:
                return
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
                    return
                if match and not (
                    best["start_offset"] <= passage.start + match.start()
                    and best["end_offset"] >= passage.start + match.end()
                ):
                    return
                candidate, size = best, best_size
            if any(
                start <= candidate["start_offset"] and candidate["end_offset"] <= end
                for start, end in selected[key]
            ):
                return
            result.append(candidate)
            selected[key].append((candidate["start_offset"], candidate["end_offset"]))
            used += size + separator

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
        priority = first + adverse
        for index, passage in enumerate(priority):
            take(passage, (byte_limit - used) // (len(priority) - index))
        for passage in rest:
            take(passage, byte_limit - used)
        # A small first-pass share is not a reason to lose available evidence.
        for passage in first:
            if not selected[(passage.record["source_ref"], passage.record["field"])]:
                take(passage, byte_limit - used)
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
            and isinstance(excerpt, str)
            and excerpt.strip()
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
