"""C23: recover all five C22 residuals and verify a clean cumulative baseline.

Two blinded comparisons, against C22 and the accepted C15 incumbent.
"""

from __future__ import annotations

import asyncio
import json
import sys
from copy import deepcopy
from pathlib import Path
from time import monotonic

from sigma import memory_guard, paper_rewind, papers
from sigma.openai_connection import auth_context
from sigma.paper_editorial_revision import digest
from sigma.projects import ProjectError, inspect_project
from sigma.proposals import configuration
from sigma.prose_campaign import Campaign
from sigma.prose_campaign_eighteen import REVIEW, FullReview, absolute_gate, reading_text
from sigma.prose_campaign_fifteen import preservation_gate
from sigma.prose_campaign_nine import context
from sigma.prose_campaign_six import markers
from sigma.prose_campaign_sixteen import C15_SHA
from sigma.prose_campaign_ten import INPUT_BYTES, antipattern_gate, assessment, review_packet
from sigma.prose_campaign_two import citation_set
from sigma.prose_experiment import BASELINE_SHA
from sigma.standalone_paper_revision import _git_revision, _json, _output_directory, _write_json

NAME = "prose-campaign-23"
C22_SHA = "f3d59ca4f40d3b8f914cf4610815a98e0ada4cbce8bae58add583c2342e60603"
C23_SHA = "cba1bb0bf65d70f62fe61a553ad775abb532cff8645236a18b89e2d50ab36fd8"
PREFERENCES = (
    "The exercise leaves their actual preference rankings, the prospects for compromise "
    "and the likelihood of escalation unresolved."
)
CREDIBILITY = "Washington’s credibility depends on conduct as well as firm assurances."
BURDENS = (
    "Leaders should account for those burdens without giving each group a veto "
    "or making favorable outcomes the sole test of legitimacy."
)
CATALOGUE = (
    "Leaders should assess consultation, reaffirmation, agreement and restraint "
    "by the obligations and effects of each, and revise factual judgments when new "
    "evidence warrants it."
)
METHOD = (
    "The analysis treats the fictional incident and government reactions as stipulations "
    "and uses the supplied documents for attributed legal and institutional claims."
)
FRAMING = (
    "The incident and government reactions are stipulated for this exercise. "
    "The legal and institutional discussion draws on the supplied documents."
)
DEFECTS = {
    "abstract_accumulation": [CATALOGUE],
    "defensive_qualification": [PREFERENCES, "without giving each group a veto"],
    "overstructure": ["## Analytical method\n\n" + METHOD],
    "signposting": [CREDIBILITY],
}
REPAIRS = (
    (3, 0, " " + PREFERENCES, ""),
    (3, 2, " " + CREDIBILITY, ""),
    (3, 3, " " + BURDENS, ""),
    (
        4,
        2,
        CATALOGUE + " ",
        "When new evidence warrants it, leaders should revise their factual judgments. ",
    ),
)


def load_prior(root: Path, original: dict, config: dict):
    def read(name):
        return json.loads((root / name).read_text(encoding="utf-8"))

    meta, result = read("metadata.json"), read("metrics.json")
    proposal, incumbent = read("revised.json"), read("incumbent.json")
    audit = result.get("antipattern_audit", {})
    residual = result.get("absolute_audit", {})
    if (
        meta.get("experiment") != "prose-campaign-22"
        or meta.get("model") != config["model"]
        or meta.get("thinking") != config["reasoning_effort"]
        or read("original.json") != original
        or digest(incumbent) != C15_SHA
        or digest(proposal) != C22_SHA
        or result.get("candidate_sha256") != C22_SHA
        or result.get("status") != "not_advanced"
        or result.get("structure") != "pass"
        or result.get("new_validation_warnings")
        or result.get("added_citations")
        or not audit.get("passed")
        or not preservation_gate(result, audit)
        or not residual.get("valid")
        or residual.get("remaining_defects") != DEFECTS
    ):
        raise ProjectError("C23 requires the verified C22 archive.")
    return proposal, incumbent


def repair(source: dict):
    candidate = deepcopy(source)
    edits = []
    for section, paragraph, anchor, replacement in REPAIRS:
        paragraphs = candidate["sections"][section]["paragraphs"]
        if paragraphs[paragraph].count(anchor) != 1:
            raise ProjectError(f"Unexpected C23 repair anchor at {section + 1}/{paragraph + 1}.")
        paragraphs[paragraph] = paragraphs[paragraph].replace(anchor, replacement, 1)
        edits.append(
            {
                "section": section + 1,
                "paragraph": paragraph + 1,
                "before": anchor,
                "after": replacement,
            }
        )
    if candidate["methods"] != [METHOD]:
        raise ProjectError("Unexpected C22 methods.")
    candidate["problem_framing"].append(FRAMING)
    candidate["methods"] = []
    candidate["problem_framing_claim_ids"] = list(
        dict.fromkeys(candidate["problem_framing_claim_ids"] + candidate["methods_claim_ids"])
    )
    candidate["methods_claim_ids"] = []
    candidate["publication_layout"]["methods_heading"] = None
    edits.append(
        {
            "field": "methods",
            "moved_to": "problem_framing",
            "before": METHOD,
            "after": FRAMING,
            "claim_ids": source["methods_claim_ids"],
        }
    )
    revised = reading_text(candidate)
    if any(quote in revised for quotes in DEFECTS.values() for quote in quotes):
        raise ProjectError("A targeted defect survived C23.")
    return candidate, edits


def all_clear(residual: dict) -> bool:
    return bool(residual.get("valid") and residual.get("remaining_defects") == {})


async def campaign(path, number, output_dir, prior_dir, resume_dir):
    if number != 17 or not prior_dir:
        raise ProjectError("C23 requires Paper 17 and --prior-dir pointing to C22.")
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
    proposal, incumbent = load_prior(Path(prior_dir).expanduser(), original, config)
    candidate, edits = repair(proposal)
    if digest(candidate) != C23_SHA:
        raise ProjectError("C23 candidate digest mismatch.")
    checked = papers.PaperDraft.model_validate(candidate)
    if checked.model_dump(mode="json") != candidate:
        raise ProjectError("C23 projection was not canonical.")
    warnings = papers._validate(checked, package)
    baseline_warnings = papers._validate(papers.PaperDraft.model_validate(incumbent), package)
    new_warnings = sorted(set(warnings) - set(baseline_warnings))
    reference, working, revised = map(reading_text, (original, proposal, candidate))
    added = sorted(citation_set(revised) - citation_set(reference))
    if new_warnings or added:
        raise ProjectError("C23 deterministic validation failed before review.")
    identity = {
        "experiment": NAME,
        "baseline_sha256": BASELINE_SHA,
        "working_sha256": C22_SHA,
        "accepted_incumbent_sha256": C15_SHA,
        "candidate_sha256": digest(candidate),
        "model": config["model"],
        "thinking": config["reasoning_effort"],
    }
    resume = Path(resume_dir).expanduser().resolve() if resume_dir else None
    if resume:
        saved = json.loads((resume / "metadata.json").read_text(encoding="utf-8"))
        if any(saved.get(k) != v for k, v in identity.items()):
            raise ProjectError("Resume directory does not match C23.")
    directory = _output_directory(path, number, output_dir)
    runner = Campaign(directory, path, view.project.id, binding, config, 1, resume)
    metadata = {
        **identity,
        "git_commit": _git_revision(),
        "paper_number": number,
        "baseline_trial": "C22 verified proposal",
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
        ("baseline", proposal),
        ("incumbent", incumbent),
        ("revised", candidate),
        ("edits", edits),
    ):
        _write_json(directory / f"{name}.json", value)
    (directory / "baseline.md").write_text(working + "\n", encoding="utf-8")
    (directory / "revised.md").write_text(revised + "\n", encoding="utf-8")
    heartbeat = asyncio.create_task(runner.heartbeat())
    try:
        results = {}
        for label, prior in (("c22", proposal), ("c15", incumbent)):
            pp, key = review_packet(reference, reading_text(prior), revised, commission, prior)
            protected_context = context(prior)
            protected_context.pop("surrounding_fields", None)
            pp["protected_context"] = protected_context
            _write_json(directory / f"blind-key-{label}.json", key)
            review = await runner.call(
                f"review-{label}",
                REVIEW
                + """
Audit all fourteen categories independently, including shared defects.
Distinguish a genuine source boundary from redundant method narration.
Check whether the remaining hypothetical language and legal qualifications
preserve material uncertainty. Judge all five quality dimensions and
consequential coverage against the original. No need to manufacture a
defect or a preference. A tie is not proof of absence.
""",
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
                all_categories_clear=all_clear(residual),
            )
            results[label] = result
            _write_json(directory / f"comparison-{label}.json", result)
        case = dict(results["c22"])
        union = {}
        for result in results.values():
            for category, quotes in result["absolute_audit"].get("remaining_defects", {}).items():
                union[category] = sorted(set(union.get(category, []) + quotes))
        passed = bool(
            results["c15"].get("advance")
            and results["c15"]["antipattern_audit"].get("passed")
            and all(
                r["preservation_passed"] and r["all_categories_clear"] for r in results.values()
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
            residual_union=union,
            all_categories_clear=all(r["all_categories_clear"] for r in results.values()),
            diagnostics=markers(revised),
            new_validation_warnings=new_warnings,
            added_citations=added,
            candidate_sha256=digest(candidate),
            comparison_c15=results["c15"],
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
        "# C23: zero residual defects\n\n"
        + _json(metadata)
        + "\n\n"
        + _json(case)
        + "\n\n## C22 baseline\n\n"
        + working
        + "\n\n## C23 candidate\n\n"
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
