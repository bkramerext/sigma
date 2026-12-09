"""C17: recover C16's prose gains and exercise every catalog category.

One ONP review plus one complementary-corpus author and one corpus reviewer.
ONP acceptance and synthetic transfer evidence are reported independently.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from time import monotonic

from sigma import memory_guard, paper_rewind, papers
from sigma import prose_campaign_corpus as corpus
from sigma.openai_connection import auth_context
from sigma.paper_editorial_revision import digest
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
    INPUT_BYTES,
    AntipatternReview,
    antipattern_gate,
    assessment,
    review_packet,
)
from sigma.prose_campaign_two import citation_set
from sigma.prose_experiment import BASELINE_SHA
from sigma.standalone_paper_revision import _git_revision, _json, _output_directory, _write_json

NAME = "prose-campaign-17"
C16_SHA = "7627f1f492331a727e9227f16503254d4347742724f65ef775b0374ed17649ad"
NEW_DEFECT = (
    "Even a reliable responsibility finding accepted by all governments would leave "
    "the injuries and Beijing’s abandonment condition unchanged."
)
RESIDUAL = "Both governments remain bound by applicable duties."
REPAIRS = {
    "abstract": (
        (
            "In this fictional crisis at Second Thomas Shoal, Beijing offers assistance "
            "on condition that the Philippines abandons the shoal. Manila refuses, and "
            "wounded personnel on both sides need urgent care. It remains unclear whether "
            "adequate treatment requires abandonment or whether accepting the condition "
            "would secure treatment. Leaders should assess the medical consequences of "
            "Manila’s refusal alongside its defense of Philippine decision-making authority. "
            "Under the US–Philippines treaty, consultation need not await agreed attribution "
            "of a completed armed attack; the response commitment has separate conditions "
            "and prescribes no automatic military action. The available material leaves "
            "maritime-assistance duties unresolved. Leaders should explain the duties and "
            "evidence supporting their choices and identify who remains exposed to harm "
            "despite a justified decision or political agreement."
        ),
        ["defensive_qualification", "abstract_accumulation", "choppy_rhythm"],
        "Preserve the actor-led opening while removing stacked negatives.",
    ),
    "methods.1": (
        (
            "The analysis treats the fictional incident and government reactions as "
            "stipulations and the supplied documents as attributed sources for legal and "
            "institutional claims. It compares whether patients could receive qualifying "
            "care with or without abandonment, including the possibility that such care "
            "is unavailable. It examines how a reliable responsibility finding accepted "
            "by all governments would affect accountability while the injuries and Beijing’s "
            "condition remain fixed. It reads the treaty’s consultation and response "
            "provisions separately and identifies gaps that prevent applying the maritime "
            "assistance provisions to this incident."
        ),
        ["abstract_accumulation", "choppy_rhythm"],
        "Describe the actual analytical procedure in ordinary language.",
    ),
    "limitations.1": (
        (
            "The supplied facts do not show whether qualifying care is attainable, or "
            "whether obtaining it would require abandonment."
        ),
        ["defensive_qualification", "abstract_accumulation"],
        "State the evidentiary limit once.",
    ),
    "limitations.4": (
        (
            "The analysis relies on supplied excerpts without fresh retrieval or independent "
            "authentication. The institutional examples do not demonstrate a feasible "
            "remedy for this crisis."
        ),
        ["abstract_accumulation"],
        "Explain the source boundary directly.",
    ),
    "s2.p3": (
        (
            "Evidence that one proposal would provide adequate and timely treatment for "
            "particular patients cannot be combined with evidence of authority or cooperation "
            "for a proposal with incompatible terms. Leaders need evidence of practical "
            "availability for that same proposal and must identify whose participation or "
            "authorization is indispensable. A proposal that depends on an unavailable "
            "contribution is unworkable. Political opposition alone cannot determine whether "
            "an actor’s consent is legally required or its participation indispensable. "
            "Whether an actor may lawfully withhold a required contribution or can obstruct "
            "other options requires separate assessment. [C20; C21]"
        ),
        ["defensive_qualification", "abstract_accumulation"],
        "Recover C15's concrete incompatible-evidence example and retain practical availability.",
    ),
    "s2.p4": (
        (
            "A workable proposal involving abandonment would demonstrate a potential "
            "benefit, while the feasibility of alternatives would remain unresolved. "
            "Even if abandonment were necessary, Philippine acceptance would leave other "
            "required decisions, capabilities and contributions to be secured. Leaders "
            "could judge whether the political cost achieved its humanitarian purpose "
            "by determining whether patients received adequate treatment in time. "
            "Even adequate care could not guarantee survival. [C24–C26]"
        ),
        ["abstract_accumulation", "choppy_rhythm"],
        "Make the test for actual benefit easier to read without promising survival.",
    ),
}


def load_prior(root: Path, original: dict, config: dict):
    def read(name):
        return json.loads((root / name).read_text(encoding="utf-8"))

    meta, result = read("metadata.json"), read("metrics.json")
    baseline, proposal = read("baseline.json"), read("revised.json")
    if (
        meta.get("experiment") != "prose-campaign-16"
        or meta.get("model") != config["model"]
        or meta.get("thinking") != config["reasoning_effort"]
        or read("original.json") != original
        or digest(baseline) != C15_SHA
        or digest(proposal) != C16_SHA
        or result.get("candidate_sha256") != C16_SHA
        or result.get("status") != "not_advanced"
        or result.get("structure") != "pass"
        or result.get("new_validation_warnings")
        or not result.get("candidate_purpose", {}).get("accepted")
        or not result.get("calibrated")
        or "loss" in result.get("comparisons", {}).values()
        or not result.get("antipattern_audit", {}).get("valid")
        or result["antipattern_audit"]["introduced_defects"]
        != {"defensive_qualification": [NEW_DEFECT]}
        or "loss" in result["antipattern_audit"]["comparisons"].values()
    ):
        raise ProjectError("C17 requires the verified C16 recovery archive.")
    old, new = units(baseline), units(proposal)
    if any(old[identifier] != new[identifier] for identifier in PROTECTED_IDS):
        raise ProjectError("Protected C15 passage differs in C16.")
    return baseline, proposal


def repair(proposal: dict):
    source = units(proposal)
    repairs = dict(REPAIRS)
    for identifier, defect, reason in (
        ("s4.p3", " " + RESIDUAL, "Remove the residual generic legal reminder."),
        ("s4.p4", NEW_DEFECT + " ", "Remove the newly introduced attribution repetition."),
    ):
        if source[identifier].count(defect) != 1:
            raise ProjectError(f"Repair anchor mismatch: {identifier}.")
        repairs[identifier] = (
            source[identifier].replace(defect, "", 1),
            ["defensive_qualification", "empty_ending"],
            reason,
        )
    if set(repairs) - set(source) or set(repairs) & PROTECTED_IDS:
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
                    reason="Retain the C16 wording; no safe further improvement identified.",
                )
            )
    candidate, coverage = project(proposal, PublicationEdits(decisions=rows))
    if NEW_DEFECT in full_text(candidate) or RESIDUAL in full_text(candidate):
        raise ProjectError("Known repetition survived C17 repair.")
    return candidate, coverage, PublicationEdits(decisions=rows)


async def campaign(path, number, output_dir, prior_dir, resume_dir):
    if number != 17 or not prior_dir:
        raise ProjectError("C17 requires Paper 17 and --prior-dir pointing to C16 recovered.")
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
        raise ProjectError("C17 projection was not canonical.")
    warnings = papers._validate(checked, package)
    baseline_warnings = papers._validate(papers.PaperDraft.model_validate(baseline), package)
    new_warnings = sorted(set(warnings) - set(baseline_warnings))
    reference, working, revised = map(full_text, (original, baseline, candidate))
    added = sorted(citation_set(revised) - citation_set(reference))
    if new_warnings or added:
        raise ProjectError("C17 deterministic validation failed before review.")
    identity = {
        "experiment": NAME,
        "baseline_sha256": BASELINE_SHA,
        "working_sha256": C15_SHA,
        "proposal_sha256": C16_SHA,
        "candidate_sha256": digest(candidate),
        "model": config["model"],
        "thinking": config["reasoning_effort"],
    }
    resume = Path(resume_dir).expanduser().resolve() if resume_dir else None
    if resume:
        saved = json.loads((resume / "metadata.json").read_text(encoding="utf-8"))
        if any(saved.get(k) != v for k, v in identity.items()):
            raise ProjectError("Resume directory does not match C17.")
    directory = _output_directory(path, number, output_dir)
    runner = Campaign(directory, path, view.project.id, binding, config, 1, resume)
    metadata = {
        **identity,
        "git_commit": _git_revision(),
        "paper_number": number,
        "baseline_trial": "C15 accepted",
        "parallel": 1,
        "planned_calls_max": 3,
        "status": "started",
        "commission": commission,
        "input_bytes": INPUT_BYTES,
        "original_diagnostics": markers(reference),
        "baseline_diagnostics": markers(working),
        "proposal_diagnostics": markers(full_text(proposal)),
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
    pp, key = review_packet(reference, working, revised, commission, baseline)
    protected_context = context(baseline)
    protected_context.pop("surrounding_fields", None)
    pp["protected_context"] = protected_context
    _write_json(directory / "blind-key.json", key)
    case = {"status": "unavailable", "advance": False}
    transfer = {"status": "unavailable", "passed": False}
    heartbeat = asyncio.create_task(runner.heartbeat())
    try:
        review = await runner.call(
            "review",
            REVIEW_PROMPT
            + """
Review the complete publication, including front matter and limitations.
Check whether the concrete incompatible-evidence example is present and
whether attribution and applicable duties are needlessly repeated. Preserve
substantive legal conditions and specific conclusions. Inspect every catalog
category, including previously unchanged passages. Standalone abstract
summary is legitimate. Do not reward changes just for reducing word counts.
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
                "not_advanced" if audit.get("valid") and case.get("calibrated") else "unavailable"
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
        _write_json(directory / "metrics.json", case)
        # Independent complementary corpus, not a source for ONP claims.
        _write_json(directory / "corpus-source.json", corpus.CASES)
        try:
            response = await runner.call(
                "corpus-author",
                corpus.AUTHOR,
                corpus.author_packet(),
                corpus.SampleEdits,
                max_input_bytes=INPUT_BYTES,
            )
            if isinstance(response, corpus.SampleEdits):
                _write_json(directory / "corpus-edits.json", response.model_dump(mode="json"))
                packet, corpus_key = corpus.judge_packet(response)
                _write_json(directory / "corpus-blind-key.json", corpus_key)
                judged = await runner.call(
                    "corpus-review",
                    corpus.JUDGE,
                    packet,
                    corpus.SampleReviews,
                    max_input_bytes=INPUT_BYTES,
                )
                if isinstance(judged, corpus.SampleReviews):
                    transfer = corpus.evaluate(judged, packet, corpus_key)
                    transfer["status"] = "passed" if transfer["passed"] else "not_passed"
        except (ProjectError, ValueError) as exc:
            transfer.update(status="structural_failure", diagnostic=str(exc))
            runner.log(f"CORPUS VALIDATION: {exc}")
        _write_json(directory / "corpus-metrics.json", transfer)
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
        corpus_status=transfer["status"],
    )
    _write_json(directory / "metadata.json", metadata)
    report = directory / "review.md"
    report.write_text(
        "# C17: recovery and complementary corpus\n\n"
        + _json(metadata)
        + "\n\n"
        + _json(case)
        + "\n\n## Complementary corpus\n\n"
        + _json(transfer)
        + "\n\n## C15 baseline\n\n"
        + working
        + "\n\n## Candidate\n\n"
        + revised,
        encoding="utf-8",
    )
    runner.log(f"FINAL ONP={case['status']} corpus={transfer['status']} {usage}")
    return report, int(case["status"] == "unavailable" or transfer["status"] == "unavailable")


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
