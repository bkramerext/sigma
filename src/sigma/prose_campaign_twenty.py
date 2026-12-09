"""C20: remove the final detected C19 defect and independently audit all categories.

One calibrated review against C19, with the original evidence boundary.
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

NAME = "prose-campaign-20"
C19_SHA = "185a2c0ac831a848bd5c574a07f9c760457f3b9aadf21f65ce4f2f7b1a4bc4f6"
C20_SHA = "f6d8e85a26dbcccfc23265e897762547f4b7e48a6d265bc6c257a6d54b98e3dd"
DEFECT = "Even adequate care could not guarantee survival."


def load_prior(root: Path, original: dict, config: dict):
    def read(name):
        return json.loads((root / name).read_text(encoding="utf-8"))

    meta, result = read("metadata.json"), read("metrics.json")
    proposal, incumbent = read("revised.json"), read("incumbent.json")
    audit = result.get("antipattern_audit", {})
    residual = result.get("absolute_audit", {})
    if (
        meta.get("experiment") != "prose-campaign-19"
        or meta.get("model") != config["model"]
        or meta.get("thinking") != config["reasoning_effort"]
        or read("original.json") != original
        or digest(incumbent) != C15_SHA
        or digest(proposal) != C19_SHA
        or result.get("candidate_sha256") != C19_SHA
        or result.get("status") != "not_advanced"
        or result.get("structure") != "pass"
        or result.get("new_validation_warnings")
        or result.get("added_citations")
        or not audit.get("passed")
        or not preservation_gate(result, audit)
        or not residual.get("valid")
        or residual.get("remaining_defects") != {"defensive_qualification": [DEFECT]}
    ):
        raise ProjectError("C20 requires the verified C19 archive.")
    return proposal, incumbent


def repair(source: dict):
    candidate = deepcopy(source)
    paragraph = candidate["sections"][1]["paragraphs"][3]
    anchor = " " + DEFECT
    if paragraph.count(anchor) != 1 or reading_text(candidate).count(DEFECT) != 1:
        raise ProjectError("C20 survival-disclaimer anchor mismatch.")
    candidate["sections"][1]["paragraphs"][3] = paragraph.replace(anchor, "", 1)
    if DEFECT in reading_text(candidate):
        raise ProjectError("Known defensive qualification survived.")
    return candidate, [{"section": 2, "paragraph": 4, "removed": DEFECT}]


def all_clear(residual: dict) -> bool:
    return bool(residual.get("valid") and residual.get("remaining_defects") == {})


async def campaign(path, number, output_dir, prior_dir, resume_dir):
    if number != 17 or not prior_dir:
        raise ProjectError("C20 requires Paper 17 and --prior-dir pointing to C19.")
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
    if digest(candidate) != C20_SHA:
        raise ProjectError("C20 candidate digest mismatch.")
    checked = papers.PaperDraft.model_validate(candidate)
    if checked.model_dump(mode="json") != candidate:
        raise ProjectError("C20 projection was not canonical.")
    warnings = papers._validate(checked, package)
    baseline_warnings = papers._validate(papers.PaperDraft.model_validate(incumbent), package)
    new_warnings = sorted(set(warnings) - set(baseline_warnings))
    reference, working, revised = map(reading_text, (original, proposal, candidate))
    added = sorted(citation_set(revised) - citation_set(reference))
    if new_warnings or added:
        raise ProjectError("C20 deterministic validation failed before review.")
    identity = {
        "experiment": NAME,
        "baseline_sha256": BASELINE_SHA,
        "working_sha256": C19_SHA,
        "accepted_incumbent_sha256": C15_SHA,
        "candidate_sha256": digest(candidate),
        "model": config["model"],
        "thinking": config["reasoning_effort"],
    }
    resume = Path(resume_dir).expanduser().resolve() if resume_dir else None
    if resume:
        saved = json.loads((resume / "metadata.json").read_text(encoding="utf-8"))
        if any(saved.get(k) != v for k, v in identity.items()):
            raise ProjectError("Resume directory does not match C20.")
    directory = _output_directory(path, number, output_dir)
    runner = Campaign(directory, path, view.project.id, binding, config, 1, resume)
    metadata = {
        **identity,
        "git_commit": _git_revision(),
        "paper_number": number,
        "baseline_trial": "C19 verified proposal",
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
Audit all fourteen categories across the complete publication for actual
residual defects, even those shared by both paths. Distinguish necessary
conditions and consequential uncertainty from obvious qualifications.
Keep the full evidence boundary, original claims and substantive reasoning.
Evaluate independently without presuming either path is preferable.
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
        "# C20: zero residual defects\n\n"
        + _json(metadata)
        + "\n\n"
        + _json(case)
        + "\n\n## C19 baseline\n\n"
        + working
        + "\n\n## C20 candidate\n\n"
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
