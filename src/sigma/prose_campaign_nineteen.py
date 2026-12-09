"""C19: recover all residual defects reported by the two C18 reviewers.

One calibrated review against C18; retain C18's previous comparisons as
evidence, and require zero detected residuals in all fourteen categories.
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

NAME = "prose-campaign-19"
C18_SHA = "f5a158824a514350c4874e24cb02bb245029a8fe29e9ef193a6f2458d8fd58c6"
C19_SHA = "185a2c0ac831a848bd5c574a07f9c760457f3b9aadf21f65ce4f2f7b1a4bc4f6"
METHOD = (
    "The legal assessment reads consultation and response provisions separately and "
    "identifies gaps that prevent applying maritime assistance provisions to this incident."
)
LIMITATIONS = (
    (
        "The supplied facts do not show whether qualifying care is attainable, "
        "or whether obtaining it would require abandonment."
    ),
    (
        "The analysis leaves responsibility for the clash, treaty compliance or breach, "
        "Article 98’s application, territorial entitlement and the legality of "
        "unspecified responses unresolved."
    ),
    (
        "Competing governmental interpretations and the shared-attribution comparison "
        "are conditional reasoning, not evidence of actual motives, cooperation, "
        "risk tolerances or likely outcomes."
    ),
)
CONCLUSION = (
    "The exercise demonstrates no qualifying-care outcome, leaving unresolved "
    "whether such care is attainable only with abandonment."
)
DEFECTS = {METHOD, *LIMITATIONS}


def load_prior(root: Path, original: dict, config: dict):
    def read(name):
        return json.loads((root / name).read_text(encoding="utf-8"))

    meta, result = read("metadata.json"), read("metrics.json")
    proposal, incumbent = read("revised.json"), read("baseline.json")
    if (
        meta.get("experiment") != "prose-campaign-18"
        or meta.get("model") != config["model"]
        or meta.get("thinking") != config["reasoning_effort"]
        or read("original.json") != original
        or digest(incumbent) != C15_SHA
        or digest(proposal) != C18_SHA
        or result.get("candidate_sha256") != C18_SHA
        or result.get("status") != "not_advanced"
        or result.get("structure") != "pass"
        or result.get("new_validation_warnings")
    ):
        raise ProjectError("C19 requires the verified C18 archive.")
    defects = set()
    for review in (result, result.get("comparison_c17", {})):
        relative = review.get("antipattern_audit", {})
        absolute = review.get("absolute_audit", {})
        if (
            not review.get("calibrated")
            or not review.get("preservation_passed")
            or not review.get("candidate_purpose", {}).get("accepted")
            or not relative.get("passed")
            or not absolute.get("valid")
            or absolute.get("blocked_categories") != ["signposting"]
        ):
            raise ProjectError("C18 comparison evidence differs.")
        defects.update(
            quote for quotes in absolute["remaining_defects"].values() for quote in quotes
        )
    if defects != DEFECTS:
        raise ProjectError("C18 residual evidence differs.")
    return proposal, incumbent


def repair(source: dict):
    candidate = deepcopy(source)
    edits = []
    for field, quote, anchor in (
        ("methods", METHOD, " " + METHOD),
        ("conclusions", CONCLUSION, CONCLUSION + " "),
    ):
        text = candidate[field][0]
        if text.count(anchor) != 1:
            raise ProjectError(f"Unexpected {field} repair anchor.")
        candidate[field][0] = text.replace(anchor, "", 1)
        edits.append({"field": field, "removed": quote})
    if tuple(candidate["limitations"][:3]) != LIMITATIONS or len(candidate["limitations"]) != 4:
        raise ProjectError("Unexpected C18 limitations.")
    candidate["limitations"] = candidate["limitations"][3:]
    edits.extend({"field": "limitations", "removed": quote} for quote in LIMITATIONS)
    if {k for k in source if source[k] != candidate[k]} != {
        "methods",
        "limitations",
        "conclusions",
    }:
        raise ProjectError("Unexpected C19 projection change.")
    if any(quote in reading_text(candidate) for quote in DEFECTS | {CONCLUSION}):
        raise ProjectError("A known redundant passage survived.")
    return candidate, edits


def all_clear(residual: dict) -> bool:
    return bool(residual.get("valid") and residual.get("remaining_defects") == {})


async def campaign(path, number, output_dir, prior_dir, resume_dir):
    if number != 17 or not prior_dir:
        raise ProjectError("C19 requires Paper 17 and --prior-dir pointing to C18.")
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
    if digest(candidate) != C19_SHA:
        raise ProjectError("C19 candidate digest mismatch.")
    checked = papers.PaperDraft.model_validate(candidate)
    if checked.model_dump(mode="json") != candidate:
        raise ProjectError("C19 projection was not canonical.")
    warnings = papers._validate(checked, package)
    baseline_warnings = papers._validate(papers.PaperDraft.model_validate(incumbent), package)
    new_warnings = sorted(set(warnings) - set(baseline_warnings))
    reference, working, revised = map(reading_text, (original, proposal, candidate))
    added = sorted(citation_set(revised) - citation_set(reference))
    if new_warnings or added:
        raise ProjectError("C19 deterministic validation failed before review.")
    identity = {
        "experiment": NAME,
        "baseline_sha256": BASELINE_SHA,
        "working_sha256": C18_SHA,
        "accepted_incumbent_sha256": C15_SHA,
        "candidate_sha256": digest(candidate),
        "model": config["model"],
        "thinking": config["reasoning_effort"],
    }
    resume = Path(resume_dir).expanduser().resolve() if resume_dir else None
    if resume:
        saved = json.loads((resume / "metadata.json").read_text(encoding="utf-8"))
        if any(saved.get(k) != v for k, v in identity.items()):
            raise ProjectError("Resume directory does not match C19.")
    directory = _output_directory(path, number, output_dir)
    runner = Campaign(directory, path, view.project.id, binding, config, 1, resume)
    metadata = {
        **identity,
        "git_commit": _git_revision(),
        "paper_number": number,
        "baseline_trial": "C18 verified proposal",
        "parallel": 1,
        "planned_calls_max": 1,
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
    pp, key = review_packet(reference, working, revised, commission, proposal)
    protected_context = context(proposal)
    protected_context.pop("surrounding_fields", None)
    pp["protected_context"] = protected_context
    _write_json(directory / "blind-key.json", key)
    heartbeat = asyncio.create_task(runner.heartbeat())
    try:
        review = await runner.call(
            "review",
            REVIEW
            + """
Audit all fourteen categories for actual residual defects. Distinguish repeated
uncertainty from an essential source boundary. Check that shorter methods,
limitations and conclusions preserve every consequential judgment in the
unchanged narrative. No need to invent a defect to fill a category row.
""",
            pp,
            FullReview,
            max_input_bytes=INPUT_BYTES,
        )
        case = assessment(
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
        passed = bool(
            case.get("advance")
            and audit.get("passed")
            and preservation_gate(case, audit)
            and all_clear(residual)
        )
        case.update(
            advance=passed,
            status="accepted"
            if passed
            else (
                "not_advanced"
                if case.get("calibrated") and audit.get("valid") and residual.get("valid")
                else "unavailable"
            ),
            structure="pass",
            antipattern_audit=audit,
            absolute_audit=residual,
            all_categories_clear=all_clear(residual),
            unchanged_body=True,
            diagnostics=markers(revised),
            new_validation_warnings=new_warnings,
            added_citations=added,
            candidate_sha256=digest(candidate),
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
        "# C19: zero residual defects\n\n"
        + _json(metadata)
        + "\n\n"
        + _json(case)
        + "\n\n## C18 baseline\n\n"
        + working
        + "\n\n## C19 candidate\n\n"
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
