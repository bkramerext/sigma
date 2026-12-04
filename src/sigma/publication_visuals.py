"""Reader-facing references to the visuals actually retained in a publication."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Do not reinterpret mathematical literals, quoted source text or code.
_LITERAL = re.compile(
    r'\x60[^\x60]*\x60|“[^”]*”|"[^"\n]*"|‘[^’]*’|(?<!\w)'
    r"'[^'\n]*'|(?<!\\)\$\$.*?(?<!\\)\$\$|"
    r"(?<!\\)\$.*?(?<!\\)\$|\\\[.*?\\\]|\\\(.*?\\\)",
    re.DOTALL,
)
_WORD = (
    r"(?!(?:the|a|an|of|in|on|at|by|from|for|with|and|or|to|as|is|was|are|were|that|which)\b)"
    r"[\w-]+"
)
_REFERENCE = re.compile(
    r"\b(?:(?P<number_kind>table|figure|fig\.|diagram|map)\s+(?P<number>[1-9]\d*)"
    rf"|(?:the|this)\s+(?:(?P<subject>{_WORD}(?:[ \t]+{_WORD}){{0,2}})\s+)?"
    r"(?P<kind>table|figure|diagram|map|risk register(?!\s+table\b))(?!\s+\d))\b",
    re.IGNORECASE,
)
# Only presentation predicates are rewritten, and only if their named
# artifact cannot be established. All other prose remains as authored.
_REGISTER_VERBS = {
    "shows": "show",
    "lists": "list",
    "distinguishes": "distinguish",
    "identifies": "identify",
    "summarizes": "summarize",
    "summarises": "summarise",
    "separates": "separate",
    "presents": "present",
    "reports": "report",
    "records": "record",
    "compares": "compare",
    "contains": "contain",
    "keeps": "keep",
    "sets out": "set out",
    "illustrates": "illustrate",
}
# Qualified evidence-register titles can denote a structured table even when
# the prose never uses the word "table". Keep the pre-revision-9 pattern intact.
_REFERENCE_WITH_REGISTERS = re.compile(
    rf"\b(?:the|this)\s+(?P<register_subject>{_WORD}(?:[ \t]+{_WORD}){{0,2}})"
    r"[ \t]+evidence register\b(?![ \t]+table\b)"
    r"(?P<register_suffix>[ \t]*\([ \t]*Table[ \t]+[1-9]\d*[ \t]*\))?"
    rf"(?P<register_predicate>[ \t]+(?:{'|'.join(_REGISTER_VERBS)})\b)?"
    r"|" + _REFERENCE.pattern,
    re.IGNORECASE,
)
_ATTRIBUTION = re.compile(
    r"\b(?:according to|attributed to|quoted|cited|reported by|published by|"
    r"reproduced from|source's|source’s)\b",
    re.IGNORECASE,
)
_EXTERNAL_AFTER = re.compile(
    r"^\s+(?:of|from|in)\s+(?!this\s+(?:paper|section|article)\b)", re.IGNORECASE
)
_LOCAL_AFTER = re.compile(
    r"^\s+(?:below|above|in this (?:paper|section|article)|"
    r"shows?|lists?|distinguishes?|identifies?|summari[sz]es?|separates?|"
    r"presents?|reports?|records?|compares?|contains?|keeps?|sets out|illustrates?)\b",
    re.IGNORECASE,
)
_LOCAL_BEFORE = re.compile(
    r"\b(?:see|shown in|listed in|described in|displayed in|summari[sz]ed in|"
    r"illustrated in|recorded in|criteria in|entries in|rows in|columns in)\s*$",
    re.IGNORECASE,
)
_GENERIC = {"", "accompanying", "following", "preceding", "above", "below", "next"}


def _normalized(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


@dataclass(frozen=True)
class Visual:
    kind: str
    caption: str
    section: int | None
    number: int | None

    @property
    def label(self) -> str:
        return f"{'Table' if self.kind == 'table' else 'Figure'} {self.number}"


class ReferenceCatalog:
    """Bind only unambiguous local references; otherwise disclose uncertainty.

    The author's actual sentence remains intact. A reader can distinguish a
    missing illustration from a source claim, and the archived draft is unchanged.
    """

    def __init__(self, visuals: list[Visual], *, named_registers: bool = False) -> None:
        self.visuals = visuals
        self.named_registers = named_registers

    def project(self, text: str, section: int | None = None) -> str:
        literals = list(_LITERAL.finditer(text))

        def replace(match: re.Match[str]) -> str:
            original = match[0]
            if any(literal.start() <= match.start() < literal.end() for literal in literals):
                return original
            before = re.split(r"[.!?;\n]", text[: match.start()])[-1]
            register_subject = match.groupdict().get("register_subject")
            register_suffix = match.groupdict().get("register_suffix")
            register_predicate = match.groupdict().get("register_predicate") or ""
            # The locality guards must see the unmodified following predicate.
            after = register_predicate + text[match.end() :]
            if (
                _ATTRIBUTION.search(before)
                or (match["number"] is not None and _EXTERNAL_AFTER.match(after))
                or re.search(r"(?:[’']s|\[[^\]]+\])\s*$", before)
            ):
                return original
            if register_subject is not None and _EXTERNAL_AFTER.match(after):
                return original
            subject = _normalized(register_subject or match["subject"] or "")
            if set(subject.split()) & {"source", "external", "published", "original", "quoted"}:
                return original
            # An accompanying/preceding *named* table still has a subject.
            words = subject.split()
            local_modifier = bool(words and words[0] in _GENERIC)
            if local_modifier:
                subject = " ".join(words[1:])
            if register_subject is not None:
                if not subject:
                    return original
                kind = "table"
                subject += " evidence register"
            else:
                raw_kind = (match["number_kind"] or match["kind"]).casefold()
                kind = "figure" if raw_kind == "fig." else raw_kind
            if kind == "risk register":
                kind = "table"
                subject = "risk register"
            number = match["number"]
            # A descriptive complement is local only when the clause contains
            # a definite presentation verb; external source attributions stay untouched.
            local_complement = bool(
                re.match(
                    r"\s+of (?:the|these|this|our)\s+(?!(?:original|published|external|"
                    r"source|cited|prior)\b)[^.!?;\n]{1,100}\b"
                    r"(?:shows?|lists?|distinguishes?|identifies?|presents?|records?|compares?)\b",
                    after,
                    re.IGNORECASE,
                )
            )
            if number is None and _EXTERNAL_AFTER.match(after) and not local_complement:
                return original
            if (
                number is None
                and not local_modifier
                and not register_suffix
                and not _LOCAL_BEFORE.search(before)
                and not _LOCAL_AFTER.match(after)
                and not local_complement
            ):
                return original
            if number is None and re.match(r"\s*\((?:Table|Figure|Fig\.|Map)\s+\d+", after):
                # The explicit number is checked separately, not twice.
                return original
            # A stated number is not evidence that a differently named table
            # contains the promised register. Resolve the name first.
            if register_subject is not None:
                original = original[: len(original) - len(register_predicate)]
                if register_suffix:
                    original = original[: -len(register_suffix)]
            candidates = [
                item
                for item in self.visuals
                if item.kind == kind or (kind == "figure" and item.kind in {"diagram", "map"})
            ]
            if number is not None:
                candidates = [item for item in candidates if item.number == int(number)]
                if section is not None and re.match(r"\s+in this section\b", after, re.IGNORECASE):
                    candidates = [item for item in candidates if item.section == section]
            elif subject in _GENERIC:
                # Without a known local target, a sole remote table is not
                # evidence that it accompanies or follows this passage.
                candidates = [item for item in candidates if item.section == section]
            else:
                # Exact, normalized caption subject only. Topic overlap does
                # not authorize a fabricated reference to an unrelated table.
                candidates = [
                    item
                    for item in candidates
                    if (
                        _normalized(item.caption) == subject
                        if register_subject is not None
                        else f" {subject} " in f" {_normalized(item.caption)} "
                    )
                ]
                local = [item for item in candidates if item.section == section]
                if local:
                    candidates = local
                elif section is not None and (
                    local_modifier or re.match(r"\s+(?:below|above)\b", after, re.IGNORECASE)
                ):
                    candidates = []
            if register_subject is not None and len(candidates) != 1:
                # Describe the intended artifact, not evidence from a table
                # that the final publication cannot actually establish.
                article, name = original.split(maxsplit=1)
                notice = (
                    "not included in this paper"
                    if not candidates
                    else "not uniquely resolved to an included table"
                )
                predicate = register_predicate.strip().casefold()
                conditional = f" would {_REGISTER_VERBS[predicate]}" if predicate else ""
                return f"{article} intended {name} ({notice}){conditional}"
            if not candidates:
                return f"{original} (no matching {kind} is included in this paper)"
            if len(candidates) != 1:
                return f"{original} (the {kind} reference is not uniquely resolved)"
            candidate = candidates[0]
            if candidate.number is None:
                return f"{original} (presented as an unnumbered relationship list)"
            if number is None or kind in {"diagram", "map"}:
                return f"{original} ({candidate.label}){register_predicate}"
            return original

        pattern = _REFERENCE_WITH_REGISTERS if self.named_registers else _REFERENCE
        return pattern.sub(replace, text)
