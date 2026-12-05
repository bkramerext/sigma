"""Deterministic publication-requirement and repeated-prose audit.

Audits are conservative. Presence of a structure is never proof that a
scientific or editorial obligation was fulfilled. Each accepted requirement
remains visible in the saved paper, including requirements too complex to
verify mechanically.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from copy import deepcopy
from typing import Any


# This is a deliberately narrow recognizer, not a natural-language evaluator.
# Uncertain applicability and alternatives remain visible for independent review.
_ARTIFACT = (
    r"(?:tables?|tabulations?|diagrams?|figures?|charts?|plots?|"
    r"worked examples?|illustrations?)"
)
_ARTIFACT_PHRASE = (
    r"(?:(?:a|an|the|one|at least one|at least two|two|each|all)\s+)?"
    r"(?:(?:counterexample|summary|comparative|comparison|data|results?|schematic|"
    r"annotated|labeled|labelled|illustrative|concrete|numerical|representative)\s+)*"
    rf"(?P<artifact>{_ARTIFACT})\b"
)
_DIRECTIVE = re.compile(
    r"^(?:(?:the (?:paper|manuscript|report|author)\s+)?(?:must|shall)\s+)?"
    r"(?:include|provide|present|add|supply|show|use|contain|require)\s+|^required:\s*"
)
_OBJECT = re.compile(_ARTIFACT_PHRASE)
_REQUIRED_SUBJECT = re.compile(
    rf"^{_ARTIFACT_PHRASE}(?:\s+of\s+[^;,.]+?)?\s+"
    r"(?:(?:is|are)\s+(?:required|mandatory)|(?:must|shall)\s+be\s+"
    r"(?:included|provided|presented|added|supplied|shown|used))\b"
)
_NONMANDATORY = re.compile(
    r"\b(?:if|unless|when|whenever|where|wherever|optional(?:ly)?|may|might|could|"
    r"conditional(?:ly)?|as (?:needed|appropriate|applicable|useful|warranted|long as)|"
    r"at (?:the author's|your) discretion|not (?:required|necessary|mandatory)|"
    r"only (?:in|for|with|to)|provided that|depending on)\b"
)
_CLAUSE_BOUNDARY = re.compile(
    r";\s*|(?<=[.!?])\s+|\s+and\s+(?=optionally\b)|"
    r",\s+but\s+(?=(?:include|provide|present|add|supply|show|use|do not)\b|"
    rf"{_ARTIFACT}\s+(?:is|are)\s+optional\b)"
)
_NEXT_OBJECT = re.compile(r"\s*(?:,\s*(?:and\s+)?|\s+and\s+)")
_ALTERNATIVE = re.compile(r"\b(?:or|either)\b")


def _lines(markdown: str) -> list[tuple[str, bool]]:
    """Retain legacy line text and carry recognizable conditional heading scope."""
    result: list[tuple[str, bool]] = []
    heading_level: int | None = None
    continuation = False
    pending = False
    for line in markdown.splitlines():
        cleaned = re.sub(r"^\s*(?:[-*+]\s+|\d+[.)]\s+|#{1,6}\s+)", "", line).strip()
        if not cleaned:
            if not pending:
                continuation = False
            continue
        heading = re.match(r"^\s*(#{1,6})\s+", line)
        uncertain = _NONMANDATORY.search(cleaned.casefold()) is not None
        if heading:
            level = len(heading[1])
            if heading_level is not None and level <= heading_level:
                heading_level = None
            continuation = pending = False
            if uncertain and heading_level is None:
                heading_level = level
        elif cleaned.endswith(":"):
            continuation = pending = uncertain
        elif uncertain and cleaned.endswith(","):
            continuation = pending = True
        else:
            pending = False
        result.append((cleaned, heading_level is not None or continuation))
    return result or ([(markdown.strip(), False)] if markdown.strip() else [])


def _required_artifacts(requirement: str) -> list[str]:
    """Recognize only explicit, unconditional artifact requests within a clause."""
    artifacts: list[str] = []
    for clause in _CLAUSE_BOUNDARY.split(requirement.casefold()):
        clause = clause.strip()
        if _NONMANDATORY.search(clause) or _ALTERNATIVE.search(clause):
            continue
        subject = _REQUIRED_SUBJECT.match(clause)
        if subject:
            artifacts.append(subject["artifact"])
            continue
        directive = _DIRECTIVE.match(clause)
        if not directive:
            continue
        found: list[str] = []
        obj = _OBJECT.match(clause, directive.end())
        while obj:
            found.append(obj["artifact"])
            separator = _NEXT_OBJECT.match(clause, obj.end())
            if separator:
                next_directive = _DIRECTIVE.match(clause[separator.end() :])
                offset = separator.end() + (next_directive.end() if next_directive else 0)
                obj = _OBJECT.match(clause, offset)
            else:
                obj = None
        artifacts.extend(found)
    return artifacts


def reconcile(requirements: str, paper: Mapping[str, Any]) -> list[dict[str, str]]:
    """Do not infer fulfillment from prose similarity or author assertions."""
    sections = paper.get("sections", [])
    if not isinstance(sections, list):
        sections = []
    tables = [
        table
        for section in sections
        if isinstance(section, dict)
        for table in section.get("tables", [])
        if isinstance(table, dict)
    ]
    diagrams = [item for item in paper.get("diagrams", []) if isinstance(item, dict)]
    maps = [item for item in paper.get("maps", []) if isinstance(item, dict)]
    examples = [
        item
        for section in sections
        if isinstance(section, dict)
        for item in section.get("examples", [])
        if isinstance(item, dict)
    ]
    result: list[dict[str, str]] = []
    for requirement, conditional in _lines(requirements):
        artifacts = [] if conditional else _required_artifacts(requirement)
        status = "needs_review"
        notes: list[str] = []
        if any(re.fullmatch(r"tables?|tabulations?", artifact) for artifact in artifacts):
            if not tables:
                status = "missing"
                notes.append("A table was requested, but the paper has no table.")
            elif re.search(r"\bcounterexamples?\b", requirement.casefold()):
                has_counterexample_table = any(
                    re.search(r"\bcounterexamples?\b", str(table).casefold()) for table in tables
                )
                if not has_counterexample_table:
                    notes.append(
                        "Tables exist, but no counterexample table was identified; "
                        "inspect their contents."
                    )
                else:
                    notes.append(
                        "A candidate counterexample table exists; verify it meets the requirement."
                    )
            else:
                notes.append("A table exists; verify its content meets the requirement.")
        if any(re.fullmatch(r"diagrams?|charts?|plots?", item) for item in artifacts):
            if not diagrams:
                status = "missing"
                notes.append("A diagram or figure was requested, but none was included.")
            else:
                notes.append("A diagram exists; verify its content meets the requirement.")
        if any(re.fullmatch(r"figures?", item) for item in artifacts):
            if not (diagrams or maps):
                status = "missing"
                notes.append("A figure was requested, but no diagram or map was included.")
            else:
                notes.append("A candidate figure exists; verify its content meets the requirement.")
        if any(re.fullmatch(r"illustrations?", item) for item in artifacts):
            if not (diagrams or maps or examples):
                status = "missing"
                notes.append("An illustration was requested, but no candidate was included.")
            else:
                notes.append("A candidate illustration exists; verify it meets the requirement.")
        if any(re.fullmatch(r"worked examples?", item) for item in artifacts):
            if not examples:
                status = "missing"
                notes.append("A worked example was requested, but none was included.")
            else:
                notes.append("An example exists; verify that it meets the requirement.")
        note = (
            " ".join(notes) or "Scientific and editorial fulfillment requires independent review."
        )
        result.append({"text": requirement, "status": status, "note": note})
    return result


def overlap_warnings(paper: Mapping[str, Any]) -> list[str]:
    """Flag near-duplicated substantial prose across editorial components.

    Include abstract, framing, methods, body sections, limitations, and
    conclusions; repetition can occur outside the body sections. The high
    overlap threshold and length gate avoid flagging ordinary technical
    terminology or concise summaries. Never rewrite scientific content.
    """
    blocks: list[tuple[str, str]] = []

    def add_prose(label: str, value: Any) -> None:
        if isinstance(value, str):
            blocks.append((label, value))
        elif isinstance(value, list):
            blocks.extend((label, item) for item in value if isinstance(item, str))

    add_prose("Abstract", paper.get("abstract"))
    add_prose("Problem framing", paper.get("problem_framing"))
    add_prose("Methods", paper.get("methods"))
    sections = paper.get("sections", [])
    if isinstance(sections, list):
        for section in sections:
            if isinstance(section, dict):
                add_prose(str(section.get("heading", "Unnamed section")), section.get("paragraphs"))
    add_prose("Limitations", paper.get("limitations"))
    add_prose("Conclusions", paper.get("conclusions"))

    prior: list[tuple[str, set[str]]] = []
    findings: list[str] = []
    for heading, paragraph in blocks:
        if len(paragraph) < 180:
            continue
        tokens = re.findall(r"[a-z0-9]+", paragraph.casefold())
        if len(tokens) < 35:
            continue
        shingles = {" ".join(tokens[i : i + 4]) for i in range(len(tokens) - 3)}
        if not shingles:
            continue
        for older_heading, older_shingles in prior:
            if older_heading == heading:
                continue
            score = len(shingles & older_shingles) / max(1, len(shingles | older_shingles))
            if score >= 0.82:
                findings.append(
                    f"Potential repeated argument across '{older_heading}' and '{heading}' "
                    f"(four-word overlap {score:.0%}); review without deleting distinct evidence."
                )
                break
        prior.append((heading, shingles))
    if len(findings) > 12:
        return [
            *findings[:12],
            f"{len(findings) - 12} more substantial paragraph overlaps require review.",
        ]
    return findings


# Only explicit author-numbered local results are eligible for normalization.
# Protect literal mathematics, code and quotations from editorial rewriting.
_RESULT_REF = re.compile(r"\b(Lemma|Proposition|Theorem|Corollary|Definition)\s+(\d+(?:\.\d+)+)\b")
_RESULT_DECLARATION = re.compile(
    r"^\s*(Lemma|Proposition|Theorem|Corollary|Definition)\s+"
    r"(\d+(?:\.\d+)+)(?=\s*[:.]|\s*\([a-z][^()\n]{0,120}\)\s*[:.]|\s*$)"
)
_LITERAL = re.compile(
    r"(?<!\\)\$\$.*?(?<!\\)\$\$|(?<!\\)\$.*?(?<!\\)\$|"
    r'\\\[.*?\\\]|\\\(.*?\\\)|\x60[^\x60]*\x60|“[^”]*”|"[^"\n]*"',
    re.DOTALL,
)
_EXTERNAL_QUALIFIER = re.compile(r"\s+(?:of|from|in)\s+(?:\[|[A-Z])|\s*\([A-Z][^()\n]*\)|\s*\[\d")
_EXTERNAL_PREFIX = re.compile(r"(?:[A-Z][\w-]*[’\']s|\[[^\]]+\])\s*$")
# A changed label in a quotation/code-bearing or externally attributed field
# cannot safely be bound by matching the number alone. Decline the entire
# projection rather than modifying a possibly external statement.
_ATTRIBUTION_CUE = re.compile(
    r"\b(?:according to|attributed to|stated|proved|shown|reported|described|cited|"
    r"(?:see|cf\.?)\s+[A-Z][a-z]+|(?:19|20)\d{2})\b",
    re.IGNORECASE,
)
_QUOTATION_OR_CODE = re.compile(r"[\x60\"“”‘]|(?<!\w)'|(?<!\w)’")


def _authored_text_slots(paper: dict[str, Any]) -> list[tuple[Any, Any]]:
    """Only manuscript fields, never source excerpts, IDs or intent quotes."""
    slots: list[tuple[Any, Any]] = []

    def add(obj: dict[str, Any], keys: tuple[str, ...]) -> None:
        for key in keys:
            value = obj.get(key)
            if isinstance(value, str):
                slots.append((obj, key))
            elif isinstance(value, list):
                slots.extend(
                    (value, index) for index, item in enumerate(value) if isinstance(item, str)
                )

    add(
        paper,
        (
            "title",
            "abstract",
            "problem_framing",
            "methods",
            "limitations",
            "open_obligations",
            "conclusions",
        ),
    )
    guide = paper.get("reader_guide")
    if isinstance(guide, dict):
        add(guide, ("question", "answer", "route", "boundary"))
    for section in paper.get("sections", []):
        add(section, ("heading", "paragraphs"))
        for table in section.get("tables", []):
            add(table, ("caption", "headers"))
            for row in table.get("rows", []):
                slots.extend(
                    (row, index) for index, item in enumerate(row) if isinstance(item, str)
                )
        for example in section.get("examples", []):
            add(example, ("title", "text"))
    for diagram in paper.get("diagrams", []):
        add(diagram, ("caption", "placement_after_section"))
        for item in [
            *diagram.get("nodes", []),
            *diagram.get("edges", []),
            *diagram.get("boundaries", []),
        ]:
            add(item, ("label",))
    # Claim notes are reader-facing when explicitly included. The archived
    # claim statement, reasoning and evidence records remain unchanged.
    for claim in paper.get("claims", []):
        add(claim, ("statement",))
    return slots


def local_numbering(paper: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Project unique local result labels onto actual section order.

    A single mapping rewrites declarations and references simultaneously,
    never chaining substitutions. Ambiguous duplicate labels, attributed
    references, or a collision with an unbound reference require review, not
    speculative relabeling. Return a copy; the archived draft is authoritative.
    """
    projected = deepcopy(dict(paper))
    layout = projected.get("publication_layout")
    offset = 2
    if isinstance(layout, dict):
        offset = sum(
            bool(projected.get(field) and layout.get(heading))
            for field, heading in (
                ("problem_framing", "framing_heading"),
                ("methods", "methods_heading"),
            )
        )
    mapping: dict[tuple[str, str], str] = {}
    for index, section in enumerate(projected.get("sections", []), offset + 1):
        ordinal = 0
        for paragraph in section.get("paragraphs", []):
            match = _RESULT_DECLARATION.match(paragraph)
            if match is None:
                # Ordinary references at paragraph start are not declarations.
                # A parenthetical source attribution is not a local title.
                continue
            key = (match[1], match[2])
            ordinal += 1
            if key in mapping:
                return projected, [
                    "Ambiguous duplicate local result label; check numbering and references."
                ]
            mapping[key] = f"{index}.{ordinal}"
    changes = {key: number for key, number in mapping.items() if key[1] != number}
    if not changes:
        return projected, []
    targets = {(kind, number) for (kind, _old), number in mapping.items()}
    slots = _authored_text_slots(projected)

    def key_for(match: re.Match[str]) -> tuple[str, str]:
        return match[1], match[2]

    for obj, key in slots:
        text = obj[key]
        literals = list(_LITERAL.finditer(text))
        for match in _RESULT_REF.finditer(text):
            ref = key_for(match)
            protected = any(
                literal.start() <= match.start() < literal.end() for literal in literals
            )
            attributed = (
                _EXTERNAL_QUALIFIER.match(text, match.end()) is not None
                or _EXTERNAL_PREFIX.search(text[: match.start()]) is not None
            )
            ambiguous_context = (
                _ATTRIBUTION_CUE.search(text) is not None
                or _QUOTATION_OR_CODE.search(text) is not None
            )
            if ref in changes and (protected or attributed or ambiguous_context):
                return projected, [
                    (
                        "A local result label also occurs in literal or attributed text; "
                        "numbering needs editorial review."
                    )
                ]
            if ref not in mapping and ref in targets:
                return projected, [
                    (
                        "A proposed local result number collides with an unbound reference; "
                        "numbering needs editorial review."
                    )
                ]

    def replace(match: re.Match[str]) -> str:
        number = changes.get(key_for(match))
        return f"{match[1]} {number}" if number is not None else match[0]

    for obj, key in slots:
        obj[key] = _RESULT_REF.sub(replace, obj[key])
    return projected, []


_INTERNAL_EDITORIAL_TERMS = re.compile(
    r"\b(?:bounded (?:outline )?preview|omission ledger|saved proof candidates?|"
    r"mandatory calibration|author(?:ing)? checkpoint|investigator/skeptic agreement)\b",
    re.IGNORECASE,
)


def editorial_warnings(paper: Mapping[str, Any]) -> list[str]:
    """Non-dispositive prompts for review, not a phrase ban or truth judgment."""
    slots = _authored_text_slots(dict(paper))
    terms = sorted(
        {
            match[0].casefold()
            for obj, key in slots
            for match in _INTERNAL_EDITORIAL_TERMS.finditer(obj[key])
        }
    )
    findings = []
    if terms:
        findings.append(
            "Possible internal research-process language in reader-facing text: "
            + ", ".join(terms[:8])
            + ". Explain the substantive limitation or finding instead where appropriate."
        )
    # Normal concise summary/conclusion repetition is permitted. Flag only
    # a substantial exact sentence recurring in several distinct components;
    # the independent scorer assesses paraphrased repetition and significance.
    regions: list[tuple[str, str]] = []

    def add_region(name: str, value: Any) -> None:
        if isinstance(value, str):
            regions.append((name, value))
        elif isinstance(value, list):
            regions.extend((name, item) for item in value if isinstance(item, str))

    for field in (
        "abstract",
        "problem_framing",
        "methods",
        "limitations",
        "open_obligations",
        "conclusions",
    ):
        add_region(field, paper.get(field))
    guide = paper.get("reader_guide")
    if isinstance(guide, dict):
        for value in guide.values():
            add_region("reader_guide", value)
    for index, section in enumerate(paper.get("sections", []), 1):
        add_region(f"section {index}", section.get("paragraphs"))
        for table in section.get("tables", []):
            add_region(f"section {index} table", table.get("caption"))
            for row in table.get("rows", []):
                add_region(f"section {index} table", row)
    repeats: dict[str, set[str]] = {}
    for region, text in regions:
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            tokens = re.findall(r"\w+", sentence.casefold())
            if len(tokens) >= 8:
                repeats.setdefault(" ".join(tokens), set()).add(region)
    repeated = [sorted(names) for names in repeats.values() if len(names) >= 3]
    if repeated:
        findings.append(
            f"Substantial repeated sentence(s) across {len(repeated)} sets of manuscript "
            "components (for example: " + ", ".join(repeated[0]) + "). "
            "Review for redundant qualifications; preserve distinct evidence and necessary summaries."
        )
    return findings
