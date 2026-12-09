"""C9: bridge whole-manuscript exposition to actual PaperDraft structures.

Cross direct structured authorship with prose-first adaptation, and fixed
section ordering with flexible ordering. No project or production writes.
"""

from __future__ import annotations

import asyncio
import json
import sys
from copy import deepcopy
from pathlib import Path
from time import monotonic
from typing import Any

from pydantic import ValidationError

from sigma import memory_guard, paper_rewind, papers
from sigma.openai_connection import auth_context
from sigma.paper_editorial_revision import Strict, digest
from sigma.projects import ProjectError, inspect_project
from sigma.proposals import configuration
from sigma.prose_campaign import AuthoredSection, Campaign, render_candidate, section_text
from sigma.prose_campaign_eight import author_prompt as free_prompt
from sigma.prose_campaign_five import PurposeVerdicts
from sigma.prose_campaign_six import (
    PURPOSE_WHOLE,
    STYLE_WHOLE,
    markers,
    purpose_packet,
    purpose_result,
    style_packet,
    style_result,
)
from sigma.prose_campaign_two import StyleVerdicts, citation_set
from sigma.prose_experiment import BASELINE_SHA
from sigma.standalone_paper_revision import _git_revision, _json, _output_directory, _write_json

NAME = "prose-campaign-9"
ARMS = ("direct_fixed", "direct_flexible", "staged_fixed", "staged_flexible")
REPLICATES = 3
PAPER_NUMBERS = (16, 17)
PAPER_COUNT = len(PAPER_NUMBERS)
INPUT_BYTES = 72000

STRUCTURE = """
Write the entire argument as structured sections. The supplied original section
identities each own protected tables, visual placements and claim associations.
Return each original section_index exactly once (one-based), with a descriptive
heading, full prose paragraphs, and the existing claim identifiers that support
the revised section. Keep the section count. Do not output tables, diagrams,
maps or examples, which will be retained programmatically. All existing claim
records are preserved by the system; do not reproduce them just to retain them.
A table's caption describes its content: ensure the associated prose gives it
a meaningful place. Refer to no absent table or visual. The surrounding abstract,
framing, methods and conclusions remain unchanged, so do not contradict them.
Maintain appropriate citations to the existing sources for retained assertions.
Use only known claim IDs. Choose the intellectual progression across the entire
manuscript, avoiding repeated generic caveats or signposting.
"""
FIXED = """
Return the section identities in their original order. You may rewrite the
heading and paragraphs, and redistribute reasoning across the sections when
the protected attachments remain coherent with their own section.
"""
FLEXIBLE = """
You may reorder the original section identities to improve the intellectual
progression. Each identity carries its existing tables and visual placements
with it. Do not force reordering merely to demonstrate flexibility.
"""
ADAPT = """
A free-form manuscript generated with the successful C8 method is supplied.
Use that manuscript's intellectual progression and voice as the starting point.
Adapt it to the required section identities and attachments, while checking
the original reference for consequential omissions and inaccuracies. Do not
re-expand harmless omissions to match the source paragraph by paragraph.
"""
STRUCTURED_PURPOSE = (
    PURPOSE_WHOLE
    + """
The revised body will appear between the unchanged surrounding fields and
alongside the supplied protected table and visual captions. Evaluate whether
the candidate remains consistent with those fields and gives the protected
attachments a meaningful context. A materially misleading inconsistency or
a consequential omission is a defect. Do not require repeating surrounding
fields verbatim. The original is the baseline for the identity control.
"""
)


class RevisedSection(Strict):
    section_index: int
    heading: str
    paragraphs: list[str]
    claim_ids: list[str]


class StructuredRevision(Strict):
    sections: list[RevisedSection]


def narrative(draft: dict[str, Any]) -> str:
    return "\n\n".join(
        section_text(section["heading"], section["paragraphs"]) for section in draft["sections"]
    )


def context(draft: dict[str, Any]) -> dict[str, Any]:
    return {
        "surrounding_fields": {
            key: draft.get(key)
            for key in (
                "title",
                "abstract",
                "problem_framing",
                "methods",
                "conclusions",
                "limitations",
            )
        },
        "sections": [
            {
                "section_index": i,
                "heading": section["heading"],
                "claim_ids": section["claim_ids"],
                "table_captions": [table["caption"] for table in section["tables"]],
            }
            for i, section in enumerate(draft["sections"], 1)
        ],
        "visual_captions": [
            {
                "caption": item["caption"],
                "placement_after_section": item.get("placement_after_section"),
            }
            for key in ("diagrams", "maps")
            for item in draft.get(key, [])
        ],
    }


def project_revision(
    original: dict[str, Any],
    revision: StructuredRevision,
    *,
    flexible: bool,
) -> dict[str, Any]:
    """Rebuild only the permitted narrative structure; retain attachment identity."""
    count = len(original["sections"])
    order = [item.section_index for item in revision.sections]
    if sorted(order) != list(range(1, count + 1)):
        raise ProjectError("Section identities must be an exact permutation.")
    if not flexible and order != list(range(1, count + 1)):
        raise ProjectError("Fixed-order author changed section order.")
    headings = [item.heading.strip() for item in revision.sections]
    if any(not heading for heading in headings) or len(set(headings)) != count:
        raise ProjectError("Empty or duplicate revised section heading.")
    old_headings = [section["heading"] for section in original["sections"]]
    if len(set(old_headings)) != count:
        raise ProjectError("Original section headings are ambiguous.")
    known = {item["id"] for item in original["claims"]}
    candidate = deepcopy(original)
    sections = []
    heading_map = {}
    index_map = {}
    for new_index, edit in enumerate(revision.sections, 1):
        old = original["sections"][edit.section_index - 1]
        if old.get("examples"):
            raise ProjectError("C9 does not move paragraph-anchored examples.")
        if not edit.paragraphs or any(not p.strip() for p in edit.paragraphs):
            raise ProjectError("Empty section paragraph.")
        if not set(edit.claim_ids) <= known:
            raise ProjectError("Structured author selected an unknown claim ID.")
        section = deepcopy(old)
        section["heading"] = edit.heading.strip()
        section["paragraphs"] = edit.paragraphs
        # Retain existing links (including table links) and add newly used
        # references deterministically; the author cannot delete claim records.
        inline = citation_set("\n".join(edit.paragraphs)) & known
        section["claim_ids"] = list(
            dict.fromkeys([*old["claim_ids"], *edit.claim_ids, *sorted(inline)])
        )
        sections.append(section)
        heading_map[old["heading"]] = section["heading"]
        index_map[edit.section_index] = new_index
    candidate["sections"] = sections
    for key in ("diagrams", "maps"):
        for item in candidate.get(key, []):
            anchor = item.get("placement_after_section")
            if anchor in heading_map:
                item["placement_after_section"] = heading_map[anchor]
            elif anchor is not None:
                raise ProjectError("Unknown original visual placement.")
    for item in candidate.get("intent_coverage", []):
        numbers = item.get("section_numbers", [])
        if not set(numbers) <= index_map.keys():
            raise ProjectError("Unknown original intent-coverage section.")
        item["section_numbers"] = sorted(index_map[number] for number in numbers)
    # The production schema is a mandatory gate, not just model assessment.
    checked = papers.PaperDraft.model_validate(candidate).model_dump(mode="json")
    if checked != candidate:
        raise ProjectError("Structured projection was not canonical.")
    return candidate


def author_prompt(arm: str) -> str:
    if arm not in ARMS:
        raise ProjectError("Unknown C9 arm.")
    base = free_prompt("relevant_target")
    old = (
        "Return the manuscript's\n"
        "title as heading and all paragraphs in order; use standalone Markdown\n"
        "subheading strings when useful."
    )
    if old not in base:
        raise ProjectError("Frozen free-form prompt no longer matches C9.")
    base = base.replace(old, "Return the structured sections in the required schema.")
    return (
        base
        + STRUCTURE
        + (FLEXIBLE if arm.endswith("flexible") else FIXED)
        + (ADAPT if arm.startswith("staged") else "")
    )


def sources(
    path: str,
    upper: int,
    project_id: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    eligible = sorted(
        (
            row
            for row in papers.list_papers(path)
            if row.get("paper_version") in PAPER_NUMBERS and row["paper_version"] <= upper
        ),
        key=lambda row: row["paper_version"],
        reverse=True,
    )
    selected = []
    excluded = []
    for row in eligible:
        version = row["paper_version"]
        try:
            source = paper_rewind.source_checkpoint(path, row["paper_id"], project_id)
            draft = source["draft"].model_dump(mode="json")
            fingerprint = digest(draft)
            if version == 17 and fingerprint != BASELINE_SHA:
                raise ProjectError("Development baseline mismatch.")
            if any(section.get("examples") for section in draft["sections"]):
                raise ProjectError("Paragraph-anchored examples are outside C9 scope.")
            original = narrative(draft)
            package = source["snapshot"]
            project_data = next(
                (item["data"] for item in package["sources"] if item["kind"] == "project"),
                {},
            )
            commission = {
                key: project_data.get(key)
                for key in (
                    "title",
                    "problem",
                    "investigation_type",
                    "paper_requirements",
                )
            }
            baseline_warnings = papers._validate(source["draft"], package)
            selected.append(
                {
                    "paper_number": version,
                    "draft_sha256": fingerprint,
                    "narrative_sha256": digest(original),
                    "original": original,
                    "commission": commission,
                    "draft": draft,
                    "package": package,
                    "baseline_warnings": baseline_warnings,
                }
            )
        except (ProjectError, OSError, KeyError, TypeError, ValueError) as exc:
            excluded.append({"paper_number": version, "reason": str(exc)})
    return selected, excluded


def manifest(paper: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in paper.items() if k not in {"original", "draft", "package"}}


def case_for(number: int, arm: str, replicate: int) -> dict[str, Any]:
    return {
        "paper_number": number,
        "arm": arm,
        "replicate": replicate,
        "trial": f"paper-{number}-{arm}-{replicate}",
        "structure": "unavailable",
        "style": {"outcome": "unavailable", "calibration": False},
        "purpose": {"accepted": False, "calibration": False},
        "accepted_substantial_win": False,
    }


class StructuredCampaign(Campaign):
    async def trial(
        self,
        paper: dict[str, Any],
        arm: str,
        replicate: int,
        seed: str | None,
    ) -> dict[str, Any]:
        case = case_for(paper["paper_number"], arm, replicate)
        label = case["trial"]
        folder = self.directory / label
        folder.mkdir()
        original, commission = paper["original"], paper["commission"]
        if arm.startswith("staged") and seed is None:
            case["diagnostic"] = "Free-form seed unavailable."
            _write_json(folder / "result.json", case)
            return case
        packet = {
            "reference_narrative": original,
            "commission": commission,
            "protected_context": context(paper["draft"]),
            "claim_register": [
                {"id": item["id"], "statement": item["statement"]}
                for item in paper["draft"]["claims"]
            ],
        }
        if seed is not None:
            packet["free_form_seed"] = seed
        response = await self.call(
            f"{label}-author",
            author_prompt(arm),
            packet,
            StructuredRevision,
            max_input_bytes=INPUT_BYTES,
        )
        if not isinstance(response, StructuredRevision):
            _write_json(folder / "result.json", case)
            return case
        try:
            draft = project_revision(paper["draft"], response, flexible=arm.endswith("flexible"))
            validated = papers.PaperDraft.model_validate(draft)
            warnings = papers._validate(validated, paper["package"])
            case["new_validation_warnings"] = sorted(
                set(warnings) - set(paper["baseline_warnings"])
            )
        except (ProjectError, ValidationError, ValueError) as exc:
            case.update(structure="fail", diagnostic=str(exc))
            _write_json(folder / "result.json", case)
            return case
        case["structure"] = "pass"
        _write_json(folder / "revised.json", draft)
        candidate = narrative(draft)
        (folder / "manuscript.md").write_text(candidate + "\n", encoding="utf-8")
        case["diagnostics"] = markers(candidate)
        case["original_words"] = len(original.split())
        case["section_order"] = [item.section_index for item in response.sections]
        case["transport_ceiling_exceeded"] = case["diagnostics"]["utf8_bytes"] > 18000
        added = sorted(citation_set(candidate) - citation_set(original))
        case["added_citations"] = added
        case["unused_citations"] = sorted(citation_set(original) - citation_set(candidate))
        sp, key = style_packet(original, candidate, 3900 + replicate + paper["paper_number"])
        pp = purpose_packet(original, candidate, commission)
        pp["protected_context"] = context(draft)
        _write_json(folder / "blind-key.json", key)
        style, purpose = await asyncio.gather(
            self.call(
                f"{label}-style", STYLE_WHOLE, sp, StyleVerdicts, max_input_bytes=INPUT_BYTES
            ),
            self.call(
                f"{label}-purpose",
                STRUCTURED_PURPOSE,
                pp,
                PurposeVerdicts,
                max_input_bytes=INPUT_BYTES,
            ),
        )
        case["style"] = style_result(style if isinstance(style, StyleVerdicts) else None, key)
        case["purpose"] = purpose_result(
            purpose if isinstance(purpose, PurposeVerdicts) else None, added
        )
        case["accepted_substantial_win"] = (
            case["structure"] == "pass"
            and case["purpose"]["accepted"]
            and case["style"]["outcome"] == "substantial_win"
        )
        _write_json(folder / "result.json", case)
        self.log(
            f"{label}: structure=pass {case['style']['outcome']} "
            f"accepted={case['purpose']['accepted']}"
        )
        return case

    async def manuscript(self, paper: dict[str, Any]) -> list[dict[str, Any]]:
        number = paper["paper_number"]
        folder = self.directory / f"paper-{number}"
        folder.mkdir()
        (folder / "original.md").write_text(paper["original"] + "\n", encoding="utf-8")
        _write_json(folder / "original.json", paper["draft"])
        _write_json(folder / "source.json", manifest(paper))

        async def staged(rep: int) -> list[Any]:
            response = await self.call(
                f"paper-{number}-seed-{rep}",
                free_prompt("relevant_target"),
                {"reference_narrative": paper["original"], "commission": paper["commission"]},
                AuthoredSection,
                max_input_bytes=INPUT_BYTES,
            )
            seed = None
            if isinstance(response, AuthoredSection):
                try:
                    seed = render_candidate(response)
                except ProjectError:
                    pass
            if seed is not None:
                (folder / f"seed-{rep}.md").write_text(seed + "\n", encoding="utf-8")
            return await asyncio.gather(
                *(self.trial(paper, arm, rep, seed) for arm in ARMS if arm.startswith("staged")),
                return_exceptions=True,
            )

        direct_specs = [
            (arm, rep)
            for arm in ARMS
            if arm.startswith("direct")
            for rep in range(1, REPLICATES + 1)
        ]
        staged_specs = [
            (arm, rep)
            for rep in range(1, REPLICATES + 1)
            for arm in ARMS
            if arm.startswith("staged")
        ]
        direct, staged_groups = await asyncio.gather(
            asyncio.gather(
                *(self.trial(paper, arm, rep, None) for arm, rep in direct_specs),
                return_exceptions=True,
            ),
            asyncio.gather(*(staged(rep) for rep in range(1, REPLICATES + 1))),
        )
        cases = []
        results = [*direct, *(row for group in staged_groups for row in group)]
        for (arm, rep), result in zip([*direct_specs, *staged_specs], results, strict=True):
            if isinstance(result, BaseException):
                case = case_for(number, arm, rep)
                case["diagnostic"] = type(result).__name__
                cases.append(case)
            else:
                cases.append(result)
        return cases


def summarize(cases: list[dict[str, Any]]) -> dict[str, Any]:
    def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "trials": len(rows),
            "structure_passes": sum(row["structure"] == "pass" for row in rows),
            "structure_failures": sum(row["structure"] == "fail" for row in rows),
            "accepted": sum(row["purpose"]["accepted"] for row in rows),
            "substantial_wins": sum(row["style"]["outcome"] == "substantial_win" for row in rows),
            "accepted_substantial_wins": sum(row["accepted_substantial_win"] for row in rows),
            "unavailable": sum(
                row["structure"] == "unavailable"
                or (
                    row["structure"] == "pass"
                    and not (row["style"]["calibration"] and row["purpose"]["calibration"])
                )
                for row in rows
            ),
            "candidate_words": [
                row["diagnostics"]["words"] for row in rows if "diagnostics" in row
            ],
            "new_validation_warning_trials": sum(
                bool(row.get("new_validation_warnings")) for row in rows
            ),
            "transport_ceiling_exceeded": sum(
                row.get("transport_ceiling_exceeded", False) for row in rows
            ),
        }

    return {
        "by_arm": {arm: aggregate([row for row in cases if row["arm"] == arm]) for arm in ARMS},
        "by_paper": {
            str(number): {
                arm: aggregate(
                    [row for row in cases if row["paper_number"] == number and row["arm"] == arm]
                )
                for arm in ARMS
            }
            for number in sorted({row["paper_number"] for row in cases})
        },
        "overall": aggregate(cases),
    }


async def campaign(
    path: str,
    number: int,
    output_dir: str | None,
    parallel: int,
    resume_dir: str | None,
) -> tuple[Path, int]:
    if not 1 <= parallel <= 8 or number != 17:
        raise ProjectError("Choose --parallel 1–8 and paper number 17 for the fixed 16/17 pair.")
    view = inspect_project(path)
    selected, excluded = sources(path, number, view.project.id)
    if not selected:
        raise ProjectError("No eligible archived narrative: " + _json(excluded))
    memory_guard.require_capacity()
    binding = await auth_context()
    config = await configuration(view=view, context=binding)
    if not config["available"]:
        raise ProjectError(config["message"])
    manifests = [manifest(paper) for paper in selected]
    fingerprint = digest(manifests)
    resume = Path(resume_dir).expanduser().resolve() if resume_dir else None
    if resume:
        previous = json.loads((resume / "metadata.json").read_text(encoding="utf-8"))
        if (
            previous.get("experiment") != NAME
            or previous.get("sources_sha256") != fingerprint
            or previous.get("model") != config["model"]
            or previous.get("thinking") != config["reasoning_effort"]
        ):
            raise ProjectError("Resume directory does not match selected sources or model.")
    directory = _output_directory(path, number, output_dir)
    runner = StructuredCampaign(directory, path, view.project.id, binding, config, parallel, resume)
    count = len(selected) * len(ARMS) * REPLICATES
    metadata = {
        "experiment": NAME,
        "git_commit": _git_revision(),
        "status": "started",
        "model": config["model"],
        "thinking": config["reasoning_effort"],
        "parallel": parallel,
        "sources": manifests,
        "sources_sha256": fingerprint,
        "excluded": excluded,
        "maximum_paper_number": number,
        "requested_papers": PAPER_COUNT,
        "arms": ARMS,
        "replicates": REPLICATES,
        "planned_trials": count,
        "planned_calls_max": 3 * count + len(selected) * REPLICATES,
        "experiment_input_bytes": INPUT_BYTES,
        "scope": "ONP 16/17 structured body; attachments and other fields retained",
        "metric": "production structural validation plus calibrated style and decision relevance",
    }
    _write_json(directory / "metadata.json", metadata)
    runner.log(f"{NAME}: {count} trials across {len(selected)} fixed manuscripts")
    heartbeat = asyncio.create_task(runner.heartbeat())
    try:
        results = await asyncio.gather(
            *(runner.manuscript(paper) for paper in selected), return_exceptions=True
        )
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
    cases = []
    for paper, result in zip(selected, results, strict=True):
        if isinstance(result, BaseException):
            for arm in ARMS:
                for rep in range(1, REPLICATES + 1):
                    case = case_for(paper["paper_number"], arm, rep)
                    case["diagnostic"] = type(result).__name__
                    cases.append(case)
        else:
            cases.extend(result)
    summary = summarize(cases)
    unavailable = summary["overall"]["unavailable"]
    usage = {
        field: sum(
            receipt.get("usage", {}).get(field, 0) or 0 for receipt in runner.receipts.values()
        )
        for field in ("input_tokens", "output_tokens", "estimated_cost_usd")
    }
    partial = bool(unavailable or len(selected) != PAPER_COUNT)
    metadata.update(
        status="partial" if partial else "complete",
        elapsed_seconds=round(monotonic() - runner.started, 2),
        new_calls=sum(r["status"] != "reused" for r in runner.receipts.values()),
        reused_calls=sum(r["status"] == "reused" for r in runner.receipts.values()),
        usage=usage,
        unjudged_trials=unavailable,
    )
    _write_json(directory / "metadata.json", metadata)
    _write_json(directory / "metrics.json", {"summary": summary, "trials": cases})
    lines = [
        "# C9: direct structured vs prose-first × fixed vs flexible order",
        "",
        "## Run metadata",
        "",
        _json(metadata),
        "",
        "## Results",
        "",
        _json(summary),
        "",
        "## Trial judgments",
        "",
        _json(cases),
    ]
    for case in cases:
        candidate = directory / case["trial"] / "manuscript.md"
        if candidate.is_file():
            lines.extend(["", f"## {case['trial']}", "", candidate.read_text(encoding="utf-8")])
    report = directory / "review.md"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    runner.log(f"FINAL {metadata['status']} {usage}; report={report}")
    return report, int(partial)


def run(
    path: str,
    number: int,
    output_dir: str | None,
    parallel: int,
    resume_dir: str | None,
) -> int:
    from sigma.local_config import load_local_config

    try:
        load_local_config()
        report, code = asyncio.run(campaign(path, number, output_dir, parallel, resume_dir))
        print(report)
        return code
    except KeyboardInterrupt:
        return 130
    except (ProjectError, OSError, RuntimeError, ValueError) as exc:
        print(f"sigma revise_paper: {exc}", file=sys.stderr)
        return 2
