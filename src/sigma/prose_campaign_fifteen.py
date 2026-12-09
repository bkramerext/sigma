"""C15: recover specific losses and test against both C12 and C14.

Two independent calibrated review calls; no authoring call or production writes.
"""

from __future__ import annotations

import asyncio
import json
import sys
from copy import deepcopy
from hashlib import sha256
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
    ANTIPATTERN_REVIEW,
    C12_SHA,
    INPUT_BYTES,
    AntipatternReview,
    antipattern_gate,
    assessment,
    review_packet,
)
from sigma.prose_campaign_two import citation_set
from sigma.prose_experiment import BASELINE_SHA
from sigma.standalone_paper_revision import _git_revision, _json, _output_directory, _write_json

NAME = "prose-campaign-15"
C14_SHA = "5aa3c512f7d2d539132f7c2774272486c488726c3935ef684413a1aa472d60e2"
C13_SHA = "cc4bfefdb1140be88adae55d982af0d3ded85f180b7bf4782fbea9900ec6d5d4"
ENDORSED = (
    "Manila’s refusal can reasonably be understood as defending Philippine "
    "authority to set its own policy on continued presence at the shoal."
)
# The C13 gains were preserved in C14, verified against the archived proposal.
PROTECTED_PARAGRAPHS = ((3, 3), (4, 2), (5, 1))
PROTECTED_HASHES = (
    "a94241394290db925076f08f88ab85b106e48983a0b9abb5e572c8760cb9bcaf",
    "3fac5beffa63e1d16fbbaf11d169e83a37bbada996dc77a9ba80bdbf8e3644c6",
    "68eb252d7590b57f2e11a9e7f363bec3d2fb6e1d795a43c67a127549621b932e",
)
C13_NEW_DEFECT = (
    "Applicable duties govern the choice even when urgency and competing "
    "political interests make judgment difficult."
)
REVIEW_PROMPT = (
    ANTIPATTERN_REVIEW
    + """
Distinguish untested categories (no evidence of a defect in either path) from
defects that remain unchanged in both. A tie is not evidence of remediation.
Audit repeated accounts of what evidence establishes, fails to establish,
or implies under defensive_qualification and signposting; this is epistemic
overnarration when the substantive insight could be stated directly.
Check the specificity of the principal judgment, the concrete example of
incompatible evidence, the attribution examples, and needless repetition in
the final synthesis. Do not require a stylistic win for every category.
"""
)
REPAIRS = (
    (
        1,
        1,
        "b4ba3dfcbbd461d54972a01d6db1ad8c678497a066bbdd48e19c67448942aae3",
        (
            "The wounded need urgent care. The facts of this fictional crisis do not show that "
            "the Philippines must abandon the shoal to obtain adequate treatment. Beijing has "
            "attached abandonment to its offer, and accepting the condition might still leave "
            "patients without adequate treatment. Manila’s reasons for refusal and the medical "
            "consequences of its choice require separate assessment. [C27; C24]"
        ),
        "Restore the principal judgment at the opening.",
    ),
    (
        1,
        4,
        "d0a649814540c415fca421e0a019cab23d718b82a2a0ed98a6b7857ca4f6d8a3",
        (
            "The available evidence does not demonstrate that either Beijing’s offer or an "
            "alternative can deliver medically adequate treatment in time through practicable, "
            "lawfully authorized means. [C27; C24]"
        ),
        "Retain the finding about care feasibility without repeating the opening.",
    ),
    (
        2,
        2,
        "3fd13f45819eadbfd7b2809b8f675ca628606b66c99f0db5fbba50c2d0993716",
        (
            "The exercise leaves three possibilities open: qualifying care could be obtained "
            "without abandonment, could be obtained only with abandonment, or could be "
            "unavailable under the relevant constraints. Any proposed alternative requires "
            "evidence that it meets the conditions for qualifying care. [C24; C26]"
        ),
        "Let the reader infer that an unproven possibility remains open.",
    ),
    (
        2,
        3,
        "f1c86fcf3016d1fc69558c09b1ed1d05b49b3a3f72acb01758fbc205c713ed4c",
        (
            "Evidence that one proposal would provide adequate and timely treatment for "
            "particular patients cannot be combined with evidence of authority or cooperation for "
            "a proposal with incompatible terms. Leaders must distinguish political opposition, "
            "indispensable participation and legal authorization. A proposal fails as specified "
            "if it depends on a contribution that cannot be secured. Political opposition alone "
            "cannot show that an actor has legal authority or that its participation is "
            "indispensable. Whether an actor may lawfully withhold a required contribution or can "
            "obstruct other options requires separate assessment. [C20; C21]"
        ),
        "Restore the concrete example of incompatible evidence.",
    ),
    (
        3,
        4,
        "54bf48e94ea3b61db02915a9082f7e1b5f9ebd2344aa693cc9910b5029822be9",
        (
            "Article I requires peaceful settlement and restraint from threats or force "
            "inconsistent with United Nations purposes; Article VI preserves Charter rights and "
            "obligations. Article IV requires reporting the specified attacks and resulting "
            "measures to the Security Council, and terminating those measures when the Council "
            "has taken the measures necessary to restore and maintain international peace and "
            "security. The treaty is therefore no freestanding authorization for an unspecified "
            "response. (Mutual Defense Treaty, Arts. I, IV and VI, pp. 2–3; C18; C31.)"
        ),
        "Remove an introductory signpost without changing the legal conditions.",
    ),
    (
        4,
        4,
        "1f8d49f619dc2eec8719f659b4e9ee5392db3113529f8c7754aaaf0ae4a3b02d",
        (
            "A reliable finding adverse to Chinese personnel would strengthen the basis for "
            "holding their conduct to account. A finding adverse to Philippine personnel would "
            "require equally serious revision of incompatible claims. Any improvement in "
            "cooperation would depend on how the governments respond. Patients would still need "
            "urgent care, the Philippine public would retain its interest in sovereign "
            "decision-making, and others would face the risks of wider conflict. A governmental "
            "agreement may be legitimate even when some groups bear serious costs. Leaders should "
            "account for those costs; recognizing them gives no group a separate veto, and "
            "legitimacy does not depend solely on favorable outcomes. [C12; C23; C16]"
        ),
        "Recover the concrete attribution examples lost in C14.",
    ),
    (
        5,
        3,
        "7289e768d8a8564fabfba28c08385e1c5954f81b4014a5708f648cca29aacbb8",
        (
            "Leaders should record whose interests their choice protects, who bears the remaining "
            "harm and why those burdens are justified. They should assess consultation, "
            "reaffirmation, agreement and restraint by the obligations and effects of each, and "
            "revise factual judgments when new evidence warrants it. An adverse outcome alone is "
            "insufficient to conclude that a duty was breached, the original judgment was "
            "unreasonable or a better alternative was available. [C15; C16; C23]"
        ),
        "Keep the responsible actors explicit and vary the cadence.",
    ),
    (
        5,
        4,
        "fecadbc95fa272b6174a0ed8a24e8e7dd85e97b195d2fba1356f579f770d8af6",
        (
            "Leaders considering concession should explain what benefit they expect for patients, "
            "what evidence supports it and what remains uncertain. For either choice, they should "
            "assess its justification, compliance with applicable duties and the protection "
            "actually achieved. [C15; C16]"
        ),
        "Delete the repeated instruction about refusal while preserving the three-way synthesis.",
    ),
)


def repair(source: dict) -> tuple[dict, list[dict]]:
    candidate = deepcopy(source)
    edits = []
    seen = set()
    for s, p, expected, new, reason in REPAIRS:
        if (s, p) in PROTECTED_PARAGRAPHS or (s, p) in seen:
            raise ProjectError(f"C15 attempted a protected or duplicate edit: {s}/{p}.")
        seen.add((s, p))
        paragraphs = candidate["sections"][s - 1]["paragraphs"]
        before = paragraphs[p - 1]
        if sha256(before.encode("utf-8")).hexdigest() != expected:
            raise ProjectError(f"C15 repair anchor mismatch: {s}/{p}.")
        paragraphs[p - 1] = new
        edits.append(
            {
                "section_index": s,
                "paragraph_index": p,
                "before": before,
                "after": new,
                "reason": reason,
            }
        )
    if narrative(candidate).count(ENDORSED) != 1:
        raise ProjectError("User-endorsed sentence was not preserved exactly.")
    for (s, p), expected in zip(PROTECTED_PARAGRAPHS, PROTECTED_HASHES, strict=True):
        text = candidate["sections"][s - 1]["paragraphs"][p - 1]
        if sha256(text.encode("utf-8")).hexdigest() != expected:
            raise ProjectError(f"C13 protected paragraph changed: {s}/{p}.")
    if C13_NEW_DEFECT in narrative(candidate):
        raise ProjectError("Known C13 regression survived recovery.")
    return candidate, edits


def preservation_gate(case: dict, audit: dict) -> bool:
    """Ties preserve a quality floor only when no new defects are reported."""
    return bool(
        case.get("calibrated")
        and case.get("candidate_purpose", {}).get("accepted")
        and case.get("candidate_purpose", {}).get("usefulness") == "high"
        and not case.get("candidate_reading", {}).get("material_misunderstandings")
        and case.get("style", {}).get("outcome") in {"tie", "marginal_win", "substantial_win"}
        and len(case.get("comparisons", {})) == 5
        and "loss" not in case["comparisons"].values()
        and audit.get("valid")
        and "loss" not in audit.get("comparisons", {}).values()
        and not audit.get("introduced_defects")
        and not audit.get("residual_known_defect")
    )


def load_prior(root: Path, original: dict, config: dict) -> tuple[dict, dict]:
    def read(name):
        return json.loads((root / name).read_text(encoding="utf-8"))

    meta = read("metadata.json")
    result = read("metrics.json")
    baseline = read("baseline.json")
    proposal = read("revised.json")
    c13 = read("proposal.json")
    if (
        meta.get("experiment") != "prose-campaign-14"
        or meta.get("working_sha256") != C12_SHA
        or meta.get("model") != config["model"]
        or meta.get("thinking") != config["reasoning_effort"]
        or read("original.json") != original
        or digest(baseline) != C12_SHA
        or digest(c13) != C13_SHA
        or digest(proposal) != C14_SHA
        or result.get("candidate_sha256") != C14_SHA
        or result.get("status") != "not_advanced"
        or result.get("structure") != "pass"
        or result.get("new_validation_warnings")
        or result.get("recovery_gate", {}).get("missing_wins") != ["personification"]
        or not result.get("antipattern_audit", {}).get("passed")
        or not preservation_gate(result, result["antipattern_audit"])
        or set(result.get("comparisons", {}).values()) != {"win"}
    ):
        raise ProjectError("Prior C14 archive does not match the verified experiment.")
    for (s, p), expected in zip(PROTECTED_PARAGRAPHS, PROTECTED_HASHES, strict=True):
        old = c13["sections"][s - 1]["paragraphs"][p - 1]
        new = proposal["sections"][s - 1]["paragraphs"][p - 1]
        if old != new or sha256(new.encode("utf-8")).hexdigest() != expected:
            raise ProjectError("C14 did not preserve the documented C13 passage.")
    return baseline, proposal


async def campaign(path, number, output_dir, prior_dir, resume_dir):
    if number != 17 or not prior_dir:
        raise ProjectError("C15 requires Paper 17 and --prior-dir pointing to the C14 run.")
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
    commission = {
        k: project.get(k) for k in ("title", "problem", "investigation_type", "paper_requirements")
    }
    memory_guard.require_capacity()
    binding = await auth_context()
    config = await configuration(view=view, context=binding)
    if not config["available"]:
        raise ProjectError(config["message"])
    baseline, proposal = load_prior(Path(prior_dir).expanduser(), original, config)
    candidate, repairs = repair(proposal)
    checked = papers.PaperDraft.model_validate(candidate)
    if checked.model_dump(mode="json") != candidate:
        raise ProjectError("C15 projection was not canonical.")
    baseline_warnings = papers._validate(papers.PaperDraft.model_validate(baseline), package)
    warnings = papers._validate(checked, package)
    new_warnings = sorted(set(warnings) - set(baseline_warnings))
    reference, working, revised = map(narrative, (original, baseline, candidate))
    added = sorted(citation_set(revised) - citation_set(reference))
    if new_warnings or added:
        raise ProjectError("C15 deterministic validation failed before provider dispatch.")
    identity = {
        "experiment": NAME,
        "baseline_sha256": BASELINE_SHA,
        "working_sha256": C12_SHA,
        "proposal_sha256": C14_SHA,
        "candidate_sha256": digest(candidate),
        "model": config["model"],
        "thinking": config["reasoning_effort"],
    }
    resume = Path(resume_dir).expanduser().resolve() if resume_dir else None
    if resume:
        saved = json.loads((resume / "metadata.json").read_text(encoding="utf-8"))
        if any(saved.get(k) != v for k, v in identity.items()):
            raise ProjectError("Resume directory does not match C15.")
    directory = _output_directory(path, number, output_dir)
    runner = Campaign(directory, path, view.project.id, binding, config, 1, resume)
    metadata = {
        **identity,
        "git_commit": _git_revision(),
        "paper_number": number,
        "baseline_trial": "C12 accepted",
        "parallel": 1,
        "planned_calls_max": 2,
        "status": "started",
        "commission": commission,
        "input_bytes": INPUT_BYTES,
        "original_diagnostics": markers(reference),
        "baseline_diagnostics": markers(working),
        "proposal_diagnostics": markers(narrative(proposal)),
    }
    _write_json(directory / "metadata.json", metadata)
    for name, value in (
        ("original", original),
        ("baseline", baseline),
        ("proposal", proposal),
        ("revised", candidate),
        ("repairs", repairs),
    ):
        _write_json(directory / f"{name}.json", value)
    (directory / "baseline.md").write_text(working + "\n", encoding="utf-8")
    (directory / "revised.md").write_text(revised + "\n", encoding="utf-8")
    heartbeat = asyncio.create_task(runner.heartbeat())
    try:
        results = {}
        for label, prior in (("c12", baseline), ("c14", proposal)):
            pp, key = review_packet(reference, narrative(prior), revised, commission, prior)
            _write_json(directory / f"blind-key-{label}.json", key)
            review = await runner.call(
                f"review-{label}",
                REVIEW_PROMPT,
                pp,
                AntipatternReview,
                max_input_bytes=INPUT_BYTES,
            )
            evaluated = assessment(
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
            evaluated["antipattern_audit"] = audit
            evaluated["preservation_passed"] = preservation_gate(evaluated, audit)
            results[label] = evaluated
            _write_json(directory / f"comparison-{label}.json", evaluated)
        case = deepcopy(results["c12"])
        passed = bool(
            case.get("advance")
            and case["antipattern_audit"].get("passed")
            and case["preservation_passed"]
            and results["c14"]["preservation_passed"]
        )
        case.update(
            advance=passed,
            status="accepted"
            if passed
            else (
                "not_advanced"
                if all(
                    r.get("calibrated") and r["antipattern_audit"].get("valid")
                    for r in results.values()
                )
                else "unavailable"
            ),
            structure="pass",
            diagnostics=markers(revised),
            new_validation_warnings=new_warnings,
            added_citations=added,
            unused_citations=sorted(citation_set(reference) - citation_set(revised)),
            candidate_sha256=digest(candidate),
            endorsed_sentence_preserved=True,
            preserved_c13_paragraphs=[list(item) for item in PROTECTED_PARAGRAPHS],
            comparison_c14=results["c14"],
        )
        if passed:
            _write_json(directory / "accepted.json", candidate)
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
    report.write_text(
        "# C15: two-baseline recovery\n\n"
        + _json(metadata)
        + "\n\n"
        + _json(case)
        + "\n\n## Repairs\n\n"
        + _json(repairs)
        + "\n\n## C12 baseline\n\n"
        + working
        + "\n\n## Candidate\n\n"
        + revised
        + "\n",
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
