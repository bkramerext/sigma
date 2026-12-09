"""C18: recover ONP defects and audit residuals across all categories.

Two blind reviews: against accepted C15 and C17. No author call.
"""

from __future__ import annotations

import asyncio
import json
import sys
from hashlib import sha256
from pathlib import Path
from time import monotonic
from typing import Protocol

from sigma import memory_guard, paper_rewind, papers
from sigma.openai_connection import auth_context
from sigma.paper_editorial_revision import Strict, digest
from sigma.projects import ProjectError, inspect_project
from sigma.proposals import configuration
from sigma.prose_campaign import Campaign
from sigma.prose_campaign_fifteen import REVIEW_PROMPT, preservation_gate
from sigma.prose_campaign_nine import context
from sigma.prose_campaign_six import markers
from sigma.prose_campaign_sixteen import (
    C15_SHA,
    PROTECTED_IDS,
    Decision,
    PublicationEdits,
    full_text,
    project,
    units,
)
from sigma.prose_campaign_ten import (
    ANTIPATTERNS,
    INPUT_BYTES,
    AntipatternReview,
    antipattern_gate,
    assessment,
    review_packet,
)
from sigma.prose_campaign_two import citation_set
from sigma.prose_experiment import BASELINE_SHA
from sigma.standalone_paper_revision import _git_revision, _json, _output_directory, _write_json

NAME = "prose-campaign-18"
C17_SHA = "da417ffaedaae50030c8ba8ed804cbee9db179da0eef5b5071b10d285ca43324"
RHYTHM_ID = "s3.p2"
RHYTHM_SHA = "f1c67ee49a7c07a0c169eec53b69a503ee9dc2a03ac3fb327a9d4870facbf8fa"
LOCKED_IDS = PROTECTED_IDS | {RHYTHM_ID}
NEW_DEFECT = "These stipulated decisions can be assessed while responsibility for the clash remains disputed."
RESIDUAL = "Humanitarian concern need not await those findings."
TARGETS = frozenset(
    {
        "signposting",
        "choppy_rhythm",
        "theatrical_prose",
        "clever_heading",
    }
)
LAYOUT_HEADINGS = {
    "summary_heading": "Summary",
    "framing_heading": "Crisis context",
    "methods_heading": "Analytical method",
    "conclusion_heading": "Conclusions",
}
REPAIRS = {
    "title": (
        "Operation Narrow Passage 1.5: Strategic Judgment at Second Thomas Shoal",
        ["clever_heading", "theatrical_prose"],
        "Use a literal geographic description while retaining project and version identity.",
    ),
    "methods.1": (
        (
            "The analysis treats the fictional incident and government reactions as "
            "stipulations and uses the supplied documents for attributed legal and "
            "institutional claims. It compares the possibilities for obtaining qualifying "
            "care with or without abandonment, including the possibility that such care "
            "is unavailable, and examines how agreed attribution would affect accountability "
            "while injuries and Beijing’s condition remain fixed. The legal assessment "
            "reads consultation and response provisions separately and identifies gaps "
            "that prevent applying maritime assistance provisions to this incident."
        ),
        ["choppy_rhythm", "abstract_accumulation"],
        "Vary sentence structure while preserving the actual analytical method.",
    ),
    "limitations.2": (
        (
            "The analysis leaves responsibility for the clash, treaty compliance or breach, "
            "Article 98’s application, territorial entitlement and the legality of "
            "unspecified responses unresolved."
        ),
        ["signposting", "defensive_qualification"],
        "State the unresolved questions rather than announcing the distinction.",
    ),
    "s1.p2": (
        (
            "Wounded personnel on both sides warrant urgent attention according to need, "
            "regardless of unresolved responsibility for the confrontation. The parties "
            "may bear different responsibility for the clash and different duties toward "
            "the wounded; leaders must also determine who has authority to take any "
            "proposed action. Deterioration of the BRP Sierra Madre raises legitimate "
            "safety concerns, but the exercise supplies no fixed deadline and does not "
            "show that the outpost is already unsafe or certain to collapse. An unsupported "
            "deadline could turn legitimate urgency into a false claim that only one "
            "political choice remains. [Exercise stipulations; C28; C29]"
        ),
        ["choppy_rhythm"],
        "Connect closely related statements without dropping any safety qualification.",
    ),
    "s2.heading": (
        "Care with and without abandonment",
        ["clever_heading"],
        "Use a descriptive heading that names the actual comparison.",
    ),
    "s2.p2": (
        (
            "Patients could receive qualifying care without abandonment, only with "
            "abandonment, or not at all under the relevant constraints. The exercise "
            "does not show which possibility applies. [C24; C26]"
        ),
        ["artificial_symmetry", "defensive_qualification", "choppy_rhythm"],
        "Express all three possibilities without repeated clauses or proof narration.",
    ),
    "s2.p3": (
        (
            "Evidence that one proposal would provide adequate and timely treatment for "
            "particular patients cannot be combined with evidence of authority or cooperation "
            "for a proposal with incompatible terms. Leaders need evidence of practical "
            "availability for that same proposal and must identify whose participation "
            "is indispensable and whose authorization is legally required. Political "
            "opposition alone cannot determine either question. Whether an actor may "
            "lawfully withhold a required contribution or can obstruct other options "
            "requires separate assessment. [C20; C21]"
        ),
        ["defensive_qualification", "choppy_rhythm"],
        "Preserve the incompatible-evidence example and remove a tautological sentence.",
    ),
    "s4.p1": (
        (
            "Manila could prefer continued presence and Beijing abandonment, with both "
            "ranking either outcome above war. The governments would still need agreed "
            "terms and could not assume control over each other’s responses. The exercise "
            "leaves their actual preference rankings, the prospects for compromise and "
            "the likelihood of escalation unresolved. [C13]"
        ),
        ["theatrical_prose", "signposting"],
        "Let the concrete hypothetical demonstrate why shared aversion to war is insufficient.",
    ),
    "s4.p4": (
        (
            "A finding adverse to Chinese personnel would strengthen accountability for "
            "their conduct; one adverse to Philippine personnel would require equally "
            "serious revision of incompatible claims. Any improvement in cooperation "
            "would depend on how governments responded. Patients would still need urgent "
            "care, the Philippine public would retain its interest in sovereign "
            "decision-making, and others would face the risks of wider conflict. A "
            "governmental agreement may be legitimate despite serious burdens on some "
            "groups. Leaders should account for those burdens without giving each group "
            "a veto or making favorable outcomes the sole test of legitimacy. [C12; C23; C16]"
        ),
        ["abstract_accumulation", "choppy_rhythm"],
        "Recover the concrete stakeholder-to-harm mapping noted by the C17 reviewer.",
    ),
}


class ResidualCategory(Strict):
    category: str
    defects_a: list[str]
    defects_b: list[str]
    reason: str


class FullReview(AntipatternReview):
    residuals: list[ResidualCategory]


REVIEW = (
    REVIEW_PROMPT
    + """
Independently audit both complete publication paths for residual defects in
all fourteen categories, including unchanged defects. Return exactly one
residuals row per category, with defects_a and defects_b containing exact
contiguous quotations from the corresponding paths. Use an empty list only
when no actual defect is found in that path. Explain the finding or why
apparently similar language is substantively needed. These are absolute
findings, distinct from relative preferences: a tie may mean both are clean
or both contain defects. Never infer absence from a tie. Pay special attention
to repetitive signposting, choppy rhythm, theatrical prose and clever headings,
including actual publication layout headings. A short sentence is not inherently
choppy. Distinguish substantive strategic risk from decorative drama. A plain
descriptive heading can convey a finding without being clever. Preserve legal
conditions, source boundaries and the incompatible-evidence example. The
relative comparison still concerns all fourteen categories and all five
editorial dimensions. Assess accuracy against the original evidence boundary.
"""
)


def reading_text(draft: dict) -> str:
    """Include the actual layout headings rather than generic field labels."""
    layout = draft.get("publication_layout") or {}
    parts = [f"# {draft['title']}"]
    for field, key, fallback in (
        ("abstract", "summary_heading", "Abstract"),
        ("problem_framing", "framing_heading", "Problem framing"),
        ("methods", "methods_heading", "Methods"),
    ):
        value = draft[field]
        if value:
            parts.append(f"## {layout.get(key) or fallback}")
            parts.extend([value] if isinstance(value, str) else value)
    for section in draft["sections"]:
        parts.extend([f"## {section['heading']}", *section["paragraphs"]])
    for field, key, fallback in (
        ("limitations", "uncertainty_heading", "Limitations"),
        ("conclusions", "conclusion_heading", "Conclusions"),
    ):
        if draft[field]:
            parts.extend([f"## {layout.get(key) or fallback}", *draft[field]])
    return "\n\n".join(parts)


class ResidualAudit(Protocol):
    residuals: list[ResidualCategory]


def absolute_gate(review: ResidualAudit, key: dict, packet: dict) -> dict:
    rows = {row.category: row for row in review.residuals}
    invalid = {"valid": False, "passed": False}
    if len(rows) != len(review.residuals) or set(rows) != set(ANTIPATTERNS):
        return invalid
    pair = next(p for p in packet["pairs"] if p["id"] == "real")
    texts = {side: packet["texts"][pair[side]] for side in ("A", "B")}
    candidate = key["candidate_side"]
    remaining = {}
    for category, row in rows.items():
        if not row.reason.strip():
            return invalid
        for side in ("A", "B"):
            defects = getattr(row, "defects_" + side.lower())
            if any(not quote.strip() or quote not in texts[side] for quote in defects):
                return invalid
            if len(defects) != len(set(defects)):
                return invalid
        defects = getattr(row, "defects_" + candidate.lower())
        if defects:
            remaining[category] = defects
    blocked = sorted(TARGETS & set(remaining))
    return {
        "valid": True,
        "passed": not blocked,
        "target_categories": sorted(TARGETS),
        "blocked_categories": blocked,
        "remaining_defects": remaining,
        "evidence": [row.model_dump(mode="json") for row in review.residuals],
    }


def load_prior(root: Path, original: dict, config: dict):
    def read(name):
        return json.loads((root / name).read_text(encoding="utf-8"))

    meta, result = read("metadata.json"), read("metrics.json")
    baseline, proposal = read("baseline.json"), read("revised.json")
    if (
        meta.get("experiment") != "prose-campaign-17"
        or meta.get("model") != config["model"]
        or meta.get("thinking") != config["reasoning_effort"]
        or read("original.json") != original
        or digest(baseline) != C15_SHA
        or digest(proposal) != C17_SHA
        or result.get("candidate_sha256") != C17_SHA
        or result.get("status") != "not_advanced"
        or result.get("structure") != "pass"
        or result.get("new_validation_warnings")
        or not result.get("candidate_purpose", {}).get("accepted")
        or not result.get("calibrated")
        or "loss" in result.get("comparisons", {}).values()
        or not result.get("antipattern_audit", {}).get("valid")
        or result["antipattern_audit"]["introduced_defects"] != {"signposting": [NEW_DEFECT]}
        or "loss" in result["antipattern_audit"]["comparisons"].values()
    ):
        raise ProjectError("C18 requires the verified C17 archive.")
    old, new = units(baseline), units(proposal)
    if any(old[identifier] != new[identifier] for identifier in PROTECTED_IDS):
        raise ProjectError("Protected C15 passage differs in C17.")
    if sha256(new[RHYTHM_ID].encode("utf-8")).hexdigest() != RHYTHM_SHA:
        raise ProjectError("The C16 rhythm improvement was not preserved.")
    return baseline, proposal


def repair(proposal: dict):
    source = units(proposal)
    repairs = dict(REPAIRS)
    for identifier, defect, reason in (
        ("s1.p3", NEW_DEFECT + " ", "Remove the exact C17 signposting defect."),
        ("s3.p6", " " + RESIDUAL, "Remove the redundant humanitarian reminder."),
    ):
        if source[identifier].count(defect) != 1:
            raise ProjectError(f"Repair anchor mismatch: {identifier}.")
        repairs[identifier] = (
            source[identifier].replace(defect, "", 1),
            ["signposting", "defensive_qualification"],
            reason,
        )
    if set(repairs) - set(source) or set(repairs) & LOCKED_IDS:
        raise ProjectError("Unknown or protected repair target.")
    rows = []
    for identifier in source:
        if identifier in repairs:
            text, categories, reason = repairs[identifier]
            rows.append(
                Decision(
                    id=identifier,
                    action="replace",
                    replacement=text,
                    categories=categories,
                    reason=reason,
                )
            )
        else:
            rows.append(
                Decision(
                    id=identifier,
                    action="retain",
                    replacement=None,
                    categories=[],
                    reason="Retain effective C17 prose.",
                )
            )
    candidate, coverage = project(proposal, PublicationEdits(decisions=rows))
    if any(units(candidate)[identifier] != source[identifier] for identifier in LOCKED_IDS):
        raise ProjectError("C18 changed a protected passage.")
    if NEW_DEFECT in full_text(candidate) or RESIDUAL in full_text(candidate):
        raise ProjectError("Known repetition survived C18 repair.")
    layout = candidate.get("publication_layout")
    if not layout:
        raise ProjectError("C18 expected the archived ONP publication layout.")
    layout.update(LAYOUT_HEADINGS)
    coverage["layout_headings"] = dict(LAYOUT_HEADINGS)
    coverage["protected_units"] = sorted(LOCKED_IDS)
    return candidate, coverage, PublicationEdits(decisions=rows)


async def campaign(path, number, output_dir, prior_dir, resume_dir):
    if number != 17 or not prior_dir:
        raise ProjectError("C18 requires Paper 17 and --prior-dir pointing to C17.")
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
    baseline, proposal = load_prior(Path(prior_dir).expanduser(), original, config)
    candidate, coverage, edits = repair(proposal)
    checked = papers.PaperDraft.model_validate(candidate)
    if checked.model_dump(mode="json") != candidate:
        raise ProjectError("C18 projection was not canonical.")
    warnings = papers._validate(checked, package)
    baseline_warnings = papers._validate(papers.PaperDraft.model_validate(baseline), package)
    new_warnings = sorted(set(warnings) - set(baseline_warnings))
    reference, working, revised = map(reading_text, (original, baseline, candidate))
    added = sorted(citation_set(revised) - citation_set(reference))
    if new_warnings or added:
        raise ProjectError("C18 deterministic validation failed before review.")
    identity = {
        "experiment": NAME,
        "baseline_sha256": BASELINE_SHA,
        "working_sha256": C15_SHA,
        "proposal_sha256": C17_SHA,
        "candidate_sha256": digest(candidate),
        "model": config["model"],
        "thinking": config["reasoning_effort"],
    }
    resume = Path(resume_dir).expanduser().resolve() if resume_dir else None
    if resume:
        saved = json.loads((resume / "metadata.json").read_text(encoding="utf-8"))
        if any(saved.get(k) != v for k, v in identity.items()):
            raise ProjectError("Resume directory does not match C18.")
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
        "original_diagnostics": markers(reference),
        "baseline_diagnostics": markers(working),
        "proposal_diagnostics": markers(reading_text(proposal)),
    }
    _write_json(directory / "metadata.json", metadata)
    for name, value in (
        ("original", original),
        ("baseline", baseline),
        ("proposal", proposal),
        ("revised", candidate),
        ("edits", edits.model_dump(mode="json")),
    ):
        _write_json(directory / f"{name}.json", value)
    (directory / "baseline.md").write_text(working + "\n", encoding="utf-8")
    (directory / "revised.md").write_text(revised + "\n", encoding="utf-8")
    heartbeat = asyncio.create_task(runner.heartbeat())
    try:
        results = {}
        for label, prior in (("c15", baseline), ("c17", proposal)):
            pp, key = review_packet(reference, reading_text(prior), revised, commission, prior)
            protected_context = context(prior)
            protected_context.pop("surrounding_fields", None)
            pp["protected_context"] = protected_context
            _write_json(directory / f"blind-key-{label}.json", key)
            review = await runner.call(
                f"review-{label}",
                REVIEW,
                pp,
                FullReview,
                max_input_bytes=INPUT_BYTES,
            )
            result = assessment(
                review if isinstance(review, FullReview) else None,
                key,
                added,
                new_warnings,
                targeted=True,
            )
            audit = (
                antipattern_gate(review, key, pp)
                if isinstance(review, FullReview)
                else {"valid": False, "passed": False}
            )
            residual = (
                absolute_gate(review, key, pp)
                if isinstance(review, FullReview)
                else {"valid": False, "passed": False}
            )
            result.update(
                antipattern_audit=audit,
                absolute_audit=residual,
                preservation_passed=preservation_gate(result, audit),
            )
            results[label] = result
            _write_json(directory / f"comparison-{label}.json", result)
        case = dict(results["c15"])
        passed = bool(
            case.get("advance")
            and case["antipattern_audit"].get("passed")
            and all(
                r["preservation_passed"] and r["absolute_audit"].get("passed")
                for r in results.values()
            )
        )
        case.update(
            advance=passed,
            status="accepted"
            if passed
            else (
                "not_advanced"
                if all(
                    r.get("calibrated")
                    and r["antipattern_audit"].get("valid")
                    and r["absolute_audit"].get("valid")
                    for r in results.values()
                )
                else "unavailable"
            ),
            structure="pass",
            coverage=coverage,
            diagnostics=markers(revised),
            new_validation_warnings=new_warnings,
            added_citations=added,
            candidate_sha256=digest(candidate),
            comparison_c17=results["c17"],
            c16_rhythm_passage_preserved=True,
        )
        if passed:
            _write_json(directory / "accepted.json", candidate)
        _write_json(directory / "metrics.json", case)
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
    report = directory / "review.md"
    report.write_text(
        "# C18: ONP recovery and absolute residual audit\n\n"
        + _json(metadata)
        + "\n\n"
        + _json(case)
        + "\n\n## C15 baseline\n\n"
        + working
        + "\n\n## C17 candidate\n\n"
        + reading_text(proposal)
        + "\n\n## C18 candidate\n\n"
        + revised,
        encoding="utf-8",
    )
    runner.log(f"FINAL ONP={case['status']} {usage}")
    return report, int(case["status"] == "unavailable")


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
