"""C14: salvage C13's demonstrated gains with exact, locally applied repairs.

One calibrated review call, no authoring call. C12 remains the acceptance
baseline; C13 is only the source of the proposed edits.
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
from sigma.prose_campaign_nine import narrative
from sigma.prose_campaign_six import markers
from sigma.prose_campaign_ten import (
    ANTIPATTERN_REVIEW, C12_SHA, INPUT_BYTES, AntipatternReview,
    antipattern_gate, assessment, review_packet,
)
from sigma.prose_campaign_two import citation_set
from sigma.prose_experiment import BASELINE_SHA
from sigma.standalone_paper_revision import _git_revision, _json, _output_directory, _write_json

NAME = "prose-campaign-14"
C13_SHA = "cc4bfefdb1140be88adae55d982af0d3ded85f180b7bf4782fbea9900ec6d5d4"
ENDORSED = (
    "Manila’s refusal can reasonably be understood as defending Philippine "
    "authority to set its own policy on continued presence at the shoal."
)
# Exact source-bound changes. All other C13 text is left byte-for-byte intact.
REPAIRS = (
    (
        5, 4,
        " Applicable duties govern the choice even when urgency and competing "
        "political interests make judgment difficult.",
        "",
        "Delete the sole new defect reported by C13's anti-pattern evaluator.",
    ),
    (
        4, 3,
        "Judging the merits of these hypothetical readings requires evidence of "
        "Washington’s conduct and its effects on credibility and collective risk.",
        "Firm statements alone are insufficient evidence of credibility. Claims that "
        "restraint reduces collective risk require evidence of its effects.",
        "Recover the pointed evidentiary distinctions the C13 reviewer missed in the revision.",
    ),
    (
        1, 3,
        "Uncertainty about the clash should not obscure what is established about "
        "subsequent decisions. ",
        "",
        "Remove an introductory announcement of the distinction the paragraph explains.",
    ),
    (
        1, 2,
        "The exercise establishes no fixed countdown, current unsafety or inevitable collapse.",
        "The exercise supplies no fixed deadline and does not show that the outpost "
        "is already unsafe or certain to collapse.",
        "Replace awkward nominalizations with ordinary language; keep all three limits.",
    ),
)


def repair(source: dict) -> tuple[dict, list[dict]]:
    candidate = deepcopy(source)
    edits = []
    for s, p, old, new, reason in REPAIRS:
        paragraphs = candidate["sections"][s - 1]["paragraphs"]
        before = paragraphs[p - 1]
        if before.count(old) != 1:
            raise ProjectError(f"C14 repair anchor mismatch: {s}/{p}.")
        after = before.replace(old, new, 1)
        paragraphs[p - 1] = after
        edits.append({
            "section_index": s, "paragraph_index": p, "before": before,
            "after": after, "reason": reason,
        })
    if narrative(candidate).count(ENDORSED) != 1:
        raise ProjectError("User-endorsed sentence was not preserved exactly.")
    return candidate, edits


def load_prior(root: Path, original: dict, config: dict) -> tuple[dict, dict]:
    def read(name):
        return json.loads((root / name).read_text(encoding="utf-8"))

    meta = read("metadata.json")
    result = read("metrics.json")
    baseline = read("baseline.json")
    proposal = read("revised.json")
    if (
        meta.get("experiment") != "prose-campaign-13"
        or meta.get("working_sha256") != C12_SHA
        or meta.get("model") != config["model"]
        or meta.get("thinking") != config["reasoning_effort"]
        or read("original.json") != original
        or digest(baseline) != C12_SHA
        or digest(proposal) != C13_SHA
        or result.get("candidate_sha256") != C13_SHA
        or result.get("status") != "not_advanced"
        or result.get("structure") != "pass"
        or not result.get("candidate_purpose", {}).get("accepted")
        or result.get("new_validation_warnings")
    ):
        raise ProjectError("Prior C13 archive does not match the verified experiment.")
    audit = result.get("antipattern_audit", {})
    if (
        not audit.get("valid")
        or audit.get("introduced_defects") != {"empty_ending": [REPAIRS[0][2].strip()]}
        or "loss" in audit.get("comparisons", {}).values()
        or "loss" in result.get("comparisons", {}).values()
    ):
        raise ProjectError("C13 rejection evidence differs from the reviewed archive.")
    return baseline, proposal


async def campaign(path, number, output_dir, prior_dir, resume_dir):
    if number != 17 or not prior_dir:
        raise ProjectError("C14 requires Paper 17 and --prior-dir pointing to the C13 run.")
    view = inspect_project(path)
    matches = [row for row in papers.list_papers(path) if row.get("paper_version") == number]
    if len(matches) != 1:
        raise ProjectError("Expected exactly one published Paper 17.")
    source = paper_rewind.source_checkpoint(path, matches[0]["paper_id"], view.project.id)
    original = source["draft"].model_dump(mode="json")
    if digest(original) != BASELINE_SHA:
        raise ProjectError("Original Paper 17 has changed.")
    package = source["snapshot"]
    project = next((s["data"] for s in package["sources"] if s["kind"] == "project"), {})
    commission = {k: project.get(k) for k in (
        "title", "problem", "investigation_type", "paper_requirements"
    )}
    memory_guard.require_capacity()
    binding = await auth_context()
    config = await configuration(view=view, context=binding)
    if not config["available"]:
        raise ProjectError(config["message"])
    baseline, proposal = load_prior(Path(prior_dir).expanduser(), original, config)
    candidate, repairs = repair(proposal)
    checked = papers.PaperDraft.model_validate(candidate)
    if checked.model_dump(mode="json") != candidate:
        raise ProjectError("C14 projection was not canonical.")
    baseline_warnings = papers._validate(papers.PaperDraft.model_validate(baseline), package)
    warnings = papers._validate(checked, package)
    new_warnings = sorted(set(warnings) - set(baseline_warnings))
    reference, working, revised = map(narrative, (original, baseline, candidate))
    added = sorted(citation_set(revised) - citation_set(reference))
    if new_warnings or added:
        raise ProjectError("C14 deterministic validation failed before provider dispatch.")
    identity = {
        "experiment": NAME, "baseline_sha256": BASELINE_SHA, "working_sha256": C12_SHA,
        "proposal_sha256": C13_SHA, "candidate_sha256": digest(candidate),
        "model": config["model"], "thinking": config["reasoning_effort"],
    }
    resume = Path(resume_dir).expanduser().resolve() if resume_dir else None
    if resume:
        saved = json.loads((resume / "metadata.json").read_text(encoding="utf-8"))
        if any(saved.get(k) != v for k, v in identity.items()):
            raise ProjectError("Resume directory does not match C14.")
    directory = _output_directory(path, number, output_dir)
    runner = Campaign(directory, path, view.project.id, binding, config, 1, resume)
    metadata = {
        **identity, "git_commit": _git_revision(), "paper_number": number,
        "baseline_trial": "C12 accepted", "parallel": 1, "planned_calls_max": 1,
        "status": "started", "commission": commission, "input_bytes": INPUT_BYTES,
        "original_diagnostics": markers(reference), "baseline_diagnostics": markers(working),
        "proposal_diagnostics": markers(narrative(proposal)),
    }
    _write_json(directory / "metadata.json", metadata)
    for name, value in (
        ("original", original), ("baseline", baseline), ("proposal", proposal),
        ("revised", candidate), ("repairs", repairs),
    ):
        _write_json(directory / f"{name}.json", value)
    (directory / "baseline.md").write_text(working + "\n", encoding="utf-8")
    (directory / "revised.md").write_text(revised + "\n", encoding="utf-8")
    pp, key = review_packet(reference, working, revised, commission, baseline)
    _write_json(directory / "blind-key.json", key)
    heartbeat = asyncio.create_task(runner.heartbeat())
    try:
        review = await runner.call(
            "review", ANTIPATTERN_REVIEW, pp, AntipatternReview, max_input_bytes=INPUT_BYTES
        )
        case = assessment(
            review if isinstance(review, AntipatternReview) else None,
            key, added, new_warnings, targeted=True,
        )
        audit = (
            antipattern_gate(review, key, pp)
            if isinstance(review, AntipatternReview) else {"valid": False, "passed": False}
        )
        if not audit["passed"]:
            case["advance"] = False
            case["status"] = "not_advanced" if audit["valid"] else "unavailable"
        case.update(
            structure="pass", antipattern_audit=audit, diagnostics=markers(revised),
            new_validation_warnings=new_warnings, added_citations=added,
            unused_citations=sorted(citation_set(reference) - citation_set(revised)),
            candidate_sha256=digest(candidate), endorsed_sentence_preserved=True,
        )
        if case["advance"]:
            _write_json(directory / "accepted.json", candidate)
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
    usage = {
        field: sum(r.get("usage", {}).get(field, 0) or 0 for r in runner.receipts.values())
        for field in ("input_tokens", "output_tokens", "estimated_cost_usd")
    }
    metadata.update(
        status=case["status"], elapsed_seconds=round(monotonic() - runner.started, 2),
        usage=usage, new_calls=sum(r["status"] != "reused" for r in runner.receipts.values()),
        reused_calls=sum(r["status"] == "reused" for r in runner.receipts.values()),
        baseline_advanced=case["advance"],
    )
    _write_json(directory / "metadata.json", metadata)
    _write_json(directory / "metrics.json", case)
    report = directory / "review.md"
    report.write_text(
        "# C14: C13 salvage\n\n" + _json(metadata) + "\n\n" + _json(case)
        + "\n\n## Repairs\n\n" + _json(repairs)
        + "\n\n## C12 baseline\n\n" + working + "\n\n## Candidate\n\n" + revised + "\n",
        encoding="utf-8",
    )
    runner.log(f"FINAL {case['status']} advance={case['advance']} {usage}")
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
