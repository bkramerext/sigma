"""C16: comprehensive publication-level prose refinement from accepted C15.

Two sequential calls at most. All publication prose units are covered in
one author pass, with all anti-pattern categories considered together.
"""

from __future__ import annotations

import asyncio
import json
import sys
from copy import deepcopy
from pathlib import Path
from time import monotonic
from typing import Literal

from sigma import memory_guard, paper_rewind, papers
from sigma.openai_connection import auth_context
from sigma.paper_editorial_revision import Strict, digest
from sigma.projects import ProjectError, inspect_project
from sigma.proposals import configuration
from sigma.prose_campaign import Campaign
from sigma.prose_campaign_fifteen import (
    ENDORSED,
    PROTECTED_PARAGRAPHS,
    REVIEW_PROMPT,
    preservation_gate,
)
from sigma.prose_campaign_nine import context
from sigma.prose_campaign_six import markers
from sigma.prose_campaign_ten import (
    ANTIPATTERNS,
    CATALOG,
    INPUT_BYTES,
    READER,
    AntipatternReview,
    antipattern_gate,
    assessment,
    review_packet,
)
from sigma.prose_campaign_two import citation_set
from sigma.prose_experiment import BASELINE_SHA
from sigma.standalone_paper_revision import _git_revision, _json, _output_directory, _write_json

NAME = "prose-campaign-16"
C15_SHA = "0af245716624135a86fc4895305b3db91fdfdc4f1253bac66a9580f08c72b751"
FIELDS = ("problem_framing", "methods", "limitations", "conclusions")
PROTECTED_IDS = {f"s{s}.p{p}" for s, p in PROTECTED_PARAGRAPHS}

AUTHOR = (
    """
Read the entire publication before editing. Write for the reader, in ordinary
professional English. In ONE pass, examine every editable unit against ALL
fourteen categories together. Find and repair every consequential defect you
can safely improve, including combinations of defects in the same passage.
No edit quota, no minimum edit count and no word-count target. Do not optimize
marker frequencies or substitute synonyms for defective reasoning. Preserve
useful contrasts, uncertainty, genuinely distinct alternatives and precise
legal conditions. Do not repeat the analysis of prior drafts just to show work.

The positive model is the user-endorsed Manila sentence: concrete actor,
specific interpretation and meaningful qualification in natural syntax.
Write that way throughout, without turning it into a template. Preserve the
three locked paragraphs exactly. Account for every other unit exactly once:
retain effective text, replace deficient text or remove a redundant body
paragraph if the complete section remains intelligible. For each edit, give
the actual reason and all applicable catalog categories; a semantic recovery
may have no category. Do not claim to fix an absent defect. Never change the
title's identity, section order, claim records, tables, visual content or
publication structure. Keep citation support for retained propositions.
The immutable attachments may supply context but are outside the edit scope.

Specific remaining defects in C15, not an exhaustive list:
- The opening's long nominalized list of the three governments' decisions.
- Repeated urgent-need and care-feasibility statements across sections 1-2.
- The repetitive conclusion, which merely recapitulates the accountability
  framework; consolidate it around the consequential takeaway.
- Stacks of legal and epistemic qualifications, including repetitious
  "insufficient", "requires evidence" and "does not" constructions. Retain
  actual conditions and limits, but stop explaining elementary inference.
- Repeated conditional and parallel sentence patterns that flatten rhythm.
- The abstract, framing, methods, limitations and conclusions have never
  received the same editorial pass. They still contain formulaic antithesis,
  nominalizations, defensive qualification and redundant synthesis. These
  fields must be evaluated and revised along with the main narrative.
The abstract should be a useful stand-alone summary, not a proof transcript.
Methods should explain what was actually done; preserve source boundaries.
Keep the evidence limitations explicit where necessary, and distinguish
stipulated fiction from real documents. Remove unnecessary repetition within
each part, recognizing that an abstract necessarily summarizes the body.

Treat the supplied original as the permanent evidence boundary. Do not add
facts, authorities, obligations, military operational advice or invented
capabilities. Do not remove consequential findings. Do not use an empty
paragraph as a disguised conclusion. In the output, replacement is null for
retain or remove, and nonempty text for replace. Category names must be exact.
Return an exhaustive unit ledger, not a selection of favorite examples.
"""
    + READER
    + "\nCatalog:\n"
    + CATALOG
)


class Decision(Strict):
    id: str
    action: Literal["retain", "replace", "remove"]
    replacement: str | None
    categories: list[str]
    reason: str


class PublicationEdits(Strict):
    decisions: list[Decision]


def units(draft: dict) -> dict[str, str]:
    result = {"title": draft["title"], "abstract": draft["abstract"]}
    for field in FIELDS:
        for i, value in enumerate(draft[field], 1):
            result[f"{field}.{i}"] = value
    for s, section in enumerate(draft["sections"], 1):
        result[f"s{s}.heading"] = section["heading"]
        for p, paragraph in enumerate(section["paragraphs"], 1):
            result[f"s{s}.p{p}"] = paragraph
    return result


def full_text(draft: dict) -> str:
    parts = [f"# {draft['title']}", "## Abstract", draft["abstract"]]
    for field in ("problem_framing", "methods"):
        if draft[field]:
            parts.extend([f"## {field.replace('_', ' ').title()}", *draft[field]])
    for section in draft["sections"]:
        parts.extend([f"## {section['heading']}", *section["paragraphs"]])
    for field in ("limitations", "conclusions"):
        if draft[field]:
            parts.extend([f"## {field.title()}", *draft[field]])
    return "\n\n".join(parts)


def project(source: dict, response: PublicationEdits) -> tuple[dict, dict]:
    old = units(source)
    decisions = {row.id: row for row in response.decisions}
    if len(decisions) != len(response.decisions) or set(decisions) != set(old):
        raise ProjectError("C16 requires every publication unit exactly once.")
    revised = dict(old)
    removed = set()
    counts = {category: 0 for category in ANTIPATTERNS}
    for identifier, row in decisions.items():
        if not row.reason.strip() or len(row.categories) != len(set(row.categories)):
            raise ProjectError(f"Invalid rationale or category list: {identifier}.")
        if set(row.categories) - set(ANTIPATTERNS):
            raise ProjectError(f"Unknown anti-pattern category: {identifier}.")
        if identifier in PROTECTED_IDS and row.action != "retain":
            raise ProjectError(f"Protected passage changed: {identifier}.")
        if row.action == "retain":
            if row.replacement is not None:
                raise ProjectError(f"Retained unit carries a replacement: {identifier}.")
            continue
        if row.action == "remove":
            if row.replacement is not None or not (
                (identifier.startswith("s") and ".p" in identifier)
                or identifier.startswith("conclusions.")
            ):
                raise ProjectError(
                    f"Only redundant body or conclusion paragraphs may be removed: {identifier}."
                )
            removed.add(identifier)
        else:
            text = row.replacement
            if not text or not text.strip() or text == old[identifier]:
                raise ProjectError(f"Empty or unchanged replacement: {identifier}.")
            revised[identifier] = text
        for category in row.categories:
            counts[category] += 1

    candidate = deepcopy(source)
    for field in ("title", "abstract"):
        candidate[field] = revised[field]
    for field in FIELDS:
        candidate[field] = [
            revised[f"{field}.{i}"]
            for i in range(1, len(source[field]) + 1)
            if f"{field}.{i}" not in removed
        ]
        if source[field] and not candidate[field]:
            raise ProjectError(f"Cannot remove the entire {field} field.")
    heading_map = {}
    for s, section in enumerate(candidate["sections"], 1):
        old_heading = section["heading"]
        section["heading"] = revised[f"s{s}.heading"]
        heading_map[old_heading] = section["heading"]
        section["paragraphs"] = [
            revised[f"s{s}.p{p}"]
            for p in range(1, len(source["sections"][s - 1]["paragraphs"]) + 1)
            if f"s{s}.p{p}" not in removed
        ]
        if not section["paragraphs"]:
            raise ProjectError("Cannot remove an entire section.")
        if (
            removed
            and section.get("examples")
            and any(identifier.startswith(f"s{s}.") for identifier in removed)
        ):
            raise ProjectError("Cannot remove paragraphs with example anchors.")
    headings = [section["heading"] for section in candidate["sections"]]
    if len(headings) != len(set(headings)):
        raise ProjectError("Duplicate section headings.")
    for field in ("diagrams", "maps"):
        for item in candidate.get(field, []):
            anchor = item.get("placement_after_section")
            if anchor in heading_map:
                item["placement_after_section"] = heading_map[anchor]
    if full_text(candidate).count(ENDORSED) != 1:
        raise ProjectError("User-endorsed sentence must remain verbatim.")
    return candidate, {
        "reviewed": len(old),
        "edited": sum(r.action != "retain" for r in decisions.values()),
        "removed": sorted(removed),
        "author_category_counts": counts,
        "protected_units": sorted(PROTECTED_IDS),
    }


def load_prior(root: Path, original: dict, config: dict) -> dict:
    def read(name):
        return json.loads((root / name).read_text(encoding="utf-8"))

    meta, result, saved = read("metadata.json"), read("metrics.json"), read("accepted.json")
    if (
        meta.get("experiment") != "prose-campaign-15"
        or meta.get("model") != config["model"]
        or meta.get("thinking") != config["reasoning_effort"]
        or read("original.json") != original
        or digest(saved) != C15_SHA
        or result.get("candidate_sha256") != C15_SHA
        or result.get("status") != "accepted"
        or not result.get("advance")
        or result.get("structure") != "pass"
        or result.get("new_validation_warnings")
        or not result.get("antipattern_audit", {}).get("passed")
        or not result.get("comparison_c14", {}).get("preservation_passed")
    ):
        raise ProjectError("C16 requires the verified accepted C15 archive.")
    return saved


async def campaign(path, number, output_dir, prior_dir, resume_dir):
    if number != 17 or not prior_dir:
        raise ProjectError("C16 requires Paper 17 and --prior-dir pointing to accepted C15.")
    view = inspect_project(path)
    matches = [row for row in papers.list_papers(path) if row.get("paper_version") == number]
    if len(matches) != 1:
        raise ProjectError("Expected exactly one published Paper 17.")
    source = paper_rewind.source_checkpoint(path, matches[0]["paper_id"], view.project.id)
    original = source["draft"].model_dump(mode="json")
    if digest(original) != BASELINE_SHA:
        raise ProjectError("Original Paper 17 has changed.")
    package = source["snapshot"]
    project_data = next((s["data"] for s in package["sources"] if s["kind"] == "project"), {})
    commission = {
        k: project_data.get(k)
        for k in ("title", "problem", "investigation_type", "paper_requirements")
    }
    memory_guard.require_capacity()
    binding = await auth_context()
    config = await configuration(view=view, context=binding)
    if not config["available"]:
        raise ProjectError(config["message"])
    baseline = load_prior(Path(prior_dir).expanduser(), original, config)
    reference, working = map(full_text, (original, baseline))
    baseline_warnings = papers._validate(papers.PaperDraft.model_validate(baseline), package)
    identity = {
        "experiment": NAME,
        "baseline_sha256": BASELINE_SHA,
        "working_sha256": C15_SHA,
        "model": config["model"],
        "thinking": config["reasoning_effort"],
    }
    resume = Path(resume_dir).expanduser().resolve() if resume_dir else None
    if resume:
        saved = json.loads((resume / "metadata.json").read_text(encoding="utf-8"))
        if any(saved.get(k) != v for k, v in identity.items()):
            raise ProjectError("Resume directory does not match C16.")
    directory = _output_directory(path, number, output_dir)
    runner = Campaign(directory, path, view.project.id, binding, config, 1, resume)
    metadata = {
        **identity,
        "git_commit": _git_revision(),
        "paper_number": number,
        "baseline_trial": "C15 accepted",
        "parallel": 1,
        "planned_calls_max": 2,
        "status": "started",
        "commission": commission,
        "input_bytes": INPUT_BYTES,
        "scope": "title, abstract, framing, methods, body, limitations, conclusions",
        "original_diagnostics": markers(reference),
        "baseline_diagnostics": markers(working),
    }
    _write_json(directory / "metadata.json", metadata)
    _write_json(directory / "original.json", original)
    _write_json(directory / "baseline.json", baseline)
    (directory / "baseline.md").write_text(working + "\n", encoding="utf-8")
    case = {"status": "unavailable", "advance": False}
    protected_context = context(baseline)
    protected_context.pop("surrounding_fields", None)
    heartbeat = asyncio.create_task(runner.heartbeat())
    try:
        response = await runner.call(
            "author",
            AUTHOR,
            {
                "reference": reference,
                "commission": commission,
                "working_units": units(baseline),
                "protected_ids": sorted(PROTECTED_IDS),
                "protected_context": protected_context,
            },
            PublicationEdits,
            max_input_bytes=INPUT_BYTES,
        )
        if isinstance(response, PublicationEdits):
            _write_json(directory / "edits.json", response.model_dump(mode="json"))
            candidate, coverage = project(baseline, response)
            case["coverage"] = coverage
            if candidate == baseline:
                case["status"] = "no_edits"
            else:
                checked = papers.PaperDraft.model_validate(candidate)
                if checked.model_dump(mode="json") != candidate:
                    raise ProjectError("C16 projection was not canonical.")
                warnings = papers._validate(checked, package)
                new_warnings = sorted(set(warnings) - set(baseline_warnings))
                revised = full_text(candidate)
                added = sorted(citation_set(revised) - citation_set(reference))
                _write_json(directory / "revised.json", candidate)
                (directory / "revised.md").write_text(revised + "\n", encoding="utf-8")
                if new_warnings or added:
                    raise ProjectError("C16 deterministic validation failed before review.")
                pp, key = review_packet(reference, working, revised, commission, baseline)
                pp["protected_context"] = protected_context
                _write_json(directory / "blind-key.json", key)
                review = await runner.call(
                    "review",
                    REVIEW_PROMPT
                    + """
Both real reading paths include all publication prose, including front matter
and limitations. Assess the abstract on its standalone merit and the complete
publication for consistent evidence boundaries. Repeated core findings in a
standalone abstract are appropriate. Examine the entire anti-pattern catalog
for remaining defects, including unchanged ones; quote actual evidence.
Do not mistake absent defects for verified fixes. Check for newly introduced
defects within every edited field, and whether the conclusion now earns its
place. The original reference is the complete publication prose.
""",
                    pp,
                    AntipatternReview,
                    max_input_bytes=INPUT_BYTES,
                )
                case = assessment(
                    review if isinstance(review, AntipatternReview) else None,
                    key,
                    added,
                    new_warnings,
                    targeted=True,
                )
                audit = (
                    antipattern_gate(review, key, pp)
                    if isinstance(review, AntipatternReview)
                    else {"valid": False, "passed": False}
                )
                passed = bool(
                    case.get("advance") and audit.get("passed") and preservation_gate(case, audit)
                )
                case.update(
                    advance=passed,
                    status="accepted"
                    if passed
                    else (
                        "not_advanced"
                        if audit.get("valid") and case.get("calibrated")
                        else "unavailable"
                    ),
                    structure="pass",
                    antipattern_audit=audit,
                    coverage=coverage,
                    diagnostics=markers(revised),
                    new_validation_warnings=new_warnings,
                    added_citations=added,
                    candidate_sha256=digest(candidate),
                )
                if passed:
                    _write_json(directory / "accepted.json", candidate)
    except (ProjectError, ValueError) as exc:
        case.update(status="structural_failure", advance=False, diagnostic=str(exc))
        runner.log(f"STRUCTURAL FAILURE: {exc}")
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
    usage = {
        field: sum(r.get("usage", {}).get(field, 0) or 0 for r in runner.receipts.values())
        for field in ("input_tokens", "output_tokens", "estimated_cost_usd")
    }
    metadata.update(
        status=case["status"],
        elapsed_seconds=round(monotonic() - runner.started, 2),
        usage=usage,
        new_calls=sum(r["status"] != "reused" for r in runner.receipts.values()),
        reused_calls=sum(r["status"] == "reused" for r in runner.receipts.values()),
        baseline_advanced=case["advance"],
    )
    _write_json(directory / "metadata.json", metadata)
    _write_json(directory / "metrics.json", case)
    report = directory / "review.md"
    revised_path = directory / "revised.md"
    report.write_text(
        "# C16: whole-publication refinement\n\n"
        + _json(metadata)
        + "\n\n"
        + _json(case)
        + "\n\n## C15 baseline\n\n"
        + working
        + ("\n\n## Candidate\n\n" + revised_path.read_text() if revised_path.exists() else ""),
        encoding="utf-8",
    )
    runner.log(f"FINAL {case['status']} advance={case['advance']} {usage}")
    return report, int(case["status"] in {"unavailable", "structural_failure"})


def run(path, number, output_dir, prior_dir, resume_dir):
    from sigma.local_config import load_local_config

    try:
        load_local_config()
        report, code = asyncio.run(campaign(path, number, output_dir, prior_dir, resume_dir))
        print(report)
        return code
    except KeyboardInterrupt:
        return 130
    except (ProjectError, OSError, RuntimeError, ValueError) as exc:
        print(f"sigma revise_paper: {exc}", file=sys.stderr)
        return 2
