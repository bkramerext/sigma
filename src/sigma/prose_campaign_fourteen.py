"""C14: salvage C13's demonstrated gains with exact, locally applied repairs.

One calibrated review call, no authoring call. C12 remains the acceptance
baseline; C13 is only the source of the proposed edits.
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

NAME = "prose-campaign-14"
C13_SHA = "cc4bfefdb1140be88adae55d982af0d3ded85f180b7bf4782fbea9900ec6d5d4"
ENDORSED = (
    "Manila’s refusal can reasonably be understood as defending Philippine "
    "authority to set its own policy on continued presence at the shoal."
)
# C13's specifically demonstrated gains and the user's approved sentence.
PROTECTED_PARAGRAPHS = ((3, 3), (4, 2), (5, 1))
REQUIRED_WINS = frozenset(
    {
        "abstract_accumulation",
        "personification",
        "defensive_qualification",
        "signposting",
    }
)
C13_NEW_DEFECT = (
    "Applicable duties govern the choice even when urgency and competing "
    "political interests make judgment difficult."
)
# Fingerprints of exact C13 paragraphs bind every hand-authored replacement.
REPAIRS = (
    (
        1,
        1,
        "5e629ee03e03b53595cf18b8a98c5917ea6dccb205d40ef8d22fafcac56c8bdf",
        (
            "In this fictional crisis, the wounded need urgent care. Beijing has made abandonment a "
            "condition of its offer. The exercise leaves open whether adequate care requires that "
            "concession and whether accepting it would secure treatment. Manila may refuse out of "
            "concern for Philippine sovereignty and remain concerned about the wounded. Leaders "
            "must assess the political grounds for each choice and its likely consequences for "
            "patients. [C27; C24]"
        ),
        "State the urgent need, unresolved care and political judgment directly.",
    ),
    (
        1,
        2,
        "543c6bc957930fa71321de86ec8c3583b036c9478ac7f707f3d338607de2a79d",
        (
            "Wounded personnel on both sides warrant urgent attention according to need, regardless "
            "of unresolved responsibility for the confrontation. The parties may bear different "
            "responsibility for the clash and different duties toward the wounded. Leaders must "
            "also determine who has authority to take any proposed action. Deterioration of the BRP "
            "Sierra Madre raises legitimate safety concerns. The exercise supplies no fixed "
            "deadline and does not show that the outpost is already unsafe or certain to collapse. "
            "An unsupported deadline could turn legitimate urgency into a false claim that only one "
            "political choice remains. [Exercise stipulations; C28; C29]"
        ),
        "Replace nominal abstractions and defensive stacks; preserve the limits of the scenario.",
    ),
    (
        1,
        3,
        "cc33d7bc399f3c8037ea647151e3bf3c3453c02788f918e18284ac8fce9b317f",
        (
            "Beijing’s condition, Manila’s rejection and request for alliance assistance, and "
            "Washington’s reaffirmation while reserving incident judgment are stipulated "
            "independently of disputed responsibility. Reliable attribution could materially change "
            "accountability, but the injuries and the condition Beijing has attached to its offer "
            "would remain. The legality of the condition requires its own assessment. [C19]"
        ),
        "Delete introductory signposting and avoid proof narration.",
    ),
    (
        2,
        1,
        "aec0f18a0cc84960567809f799326590d9a10fc566679284e7be9b5be5b99381",
        (
            "Refusing abandonment conflicts with obtaining care only if qualifying care is possible "
            "and every qualifying option requires abandonment. Qualifying care means medically "
            "adequate treatment delivered in time through practicable, lawfully authorized means. "
            "The necessary capabilities, decisions and cooperation must be available together. An "
            "announced offer or an isolated capability is insufficient evidence that patients can "
            "receive such treatment. [C21; C25]"
        ),
        "Express the conditional conflict in ordinary language; keep its necessary conditions.",
    ),
    (
        2,
        2,
        "62f8bfb0f15eac84509aa96619b3b1a433404825e67c1fd5861176c4315074c6",
        (
            "The exercise leaves three possibilities open: qualifying care could be obtained "
            "without abandonment, could be obtained only with abandonment, or could not be obtained "
            "under the relevant constraints. Failure to identify a feasible option leaves open "
            "whether one exists. Leaders need evidence that a proposed alternative meets the "
            "requirements for qualifying care. [C24; C26]"
        ),
        "Retain the three material alternatives and evidentiary limit without defensive narration.",
    ),
    (
        2,
        3,
        "b1bce9f9844d31c4d3833e04945625ecbc0d8f27a9d9bba915c1ea279f78817f",
        (
            "Evidence of adequate and timely treatment must concern the same patients and "
            "circumstances as the evidence of authority and cooperation. Leaders must distinguish "
            "political opposition, indispensable participation and legal authorization. A proposal "
            "fails as specified if it depends on a contribution that cannot be secured. Political "
            "opposition alone cannot show that an actor has legal authority or that its "
            "participation is indispensable. Whether an actor may lawfully withhold a required "
            "contribution or can obstruct other options requires separate assessment. [C20; C21]"
        ),
        "Make the compatibility and actor-specific constraints concrete.",
    ),
    (
        2,
        4,
        "e9aba1394fbe11110f24ff5c7592b3837bb875b243a02a49d809e8d29d8cad7b",
        (
            "A workable proposal involving abandonment would demonstrate a potential benefit, while "
            "the feasibility of alternatives would remain unresolved. Even if abandonment were "
            "necessary, Philippine acceptance would leave other required decisions, capabilities "
            "and contributions to be secured. To judge whether the political cost achieved its "
            "humanitarian purpose, leaders would need evidence that patients actually received "
            "adequate treatment in time, while recognizing that even adequate care could not "
            "guarantee survival. [C24–C26]"
        ),
        "Keep C13’s concrete treatment test; simplify its introduction.",
    ),
    (
        3,
        1,
        "75f819afc6dd025f2aa9b0e1b9dd7225daa1611ade6f6fe1873a66ebc5bae0b7",
        (
            "Article III of the US–Philippines Mutual Defense Treaty provides that the parties "
            "“will consult” concerning treaty implementation and whenever, in either party’s "
            "opinion, territorial integrity, political independence or security is threatened by "
            "external armed attack in the Pacific. Consultation on either ground does not require "
            "mutually agreed attribution of a completed attack. Manila’s request concerns treaty "
            "implementation. The exercise leaves open whether Manila has expressed the threat "
            "opinion specified in Article III and whether consultation has occurred. The provision "
            "sets no immediate deadline for every request. (Mutual Defense Treaty, Art. III, p. 3; "
            "C30.)"
        ),
        "Lead with the provision; preserve its separate grounds and temporal limitations.",
    ),
    (
        3,
        2,
        "c56b5cfa5af5492d5ecf872e560456dd1c197d0997eeebce107b30456b90f2f0",
        (
            "The response commitment has its own conditions. Article IV provides that each party "
            "“would act to meet the common dangers in accordance with its constitutional "
            "processes”; Article V includes attacks on armed forces, public vessels or aircraft in "
            "the Pacific, separately from territorial categories. If the commitment applies, each "
            "party is bound to act through its constitutional processes. The treaty does not "
            "prescribe automatic military action. Consultation alone may be insufficient to fulfill "
            "that commitment. Determining whether it applies here requires evidence of an armed "
            "attack, a covered target and location; casualties alone are insufficient. (Mutual "
            "Defense Treaty, Arts. IV–V, p. 3; C31.)"
        ),
        "Retain binding commitment and constitutional process without manufactured symmetry.",
    ),
    (
        3,
        5,
        "aa669579f4e2b20c64623e0e09b6556333a17b0da3ad9d2833f2b9d21ae9e8ec",
        (
            "UNCLOS Article 98(1) requires states to impose specified duties on shipmasters, so far "
            "as assistance can be given without serious danger to ship, crew or passengers. Its "
            "provisions distinguish assistance to persons found at sea in danger of being lost, "
            "rescue when informed of distress insofar as reasonably expected, and assistance after "
            "collision. The stipulated injuries are insufficient to identify which duties apply or "
            "the extent of medical assistance required; the exercise specifies no collision. Where "
            "applicable, assistance need not await settled blame. Paragraph 2 separately requires "
            "coastal states to promote adequate, effective search-and-rescue services and, where "
            "circumstances require, regional cooperation. These institutional duties differ from "
            "those of individual shipmasters and do not guarantee treatment. (UNCLOS, Art. 98, p. "
            "4; C10.)"
        ),
        "Keep every legal distinction; reduce redundant introduction and abstract phrasing.",
    ),
    (
        3,
        6,
        "0015e6e343c9f8793cf6f32acbcf6dee1c2905c4c3a0e5089a041db8336c97aa",
        (
            "Article 98’s application to this incident depends in part on maritime status and "
            "geographic connection because it appears in Part VII. The supplied excerpts omit the "
            "operative Article 58(2) text. Determining which actors, if any, have treaty or "
            "customary-law duties here, and whether they have complied, requires further legal and "
            "factual support. Responsibility for the confrontation, territorial entitlement and the "
            "legality of Beijing’s condition or any particular response also remain unresolved. "
            "Humanitarian concern need not await those findings. (UNCLOS, Part VII and Art. 98; "
            "C11; C18.)"
        ),
        "Explain the source limitation and unresolved legal questions directly.",
    ),
    (
        4,
        3,
        "a0367c34de49ce59d607093b684a1b3f20a639eb0b4eec1f8e7a3ccc4aa61223",
        (
            "Reliable US support may protect an ally and sustain confidence in commitments; "
            "evidentiary discipline and limits on involvement may protect people exposed to wider "
            "conflict. Manila might regard caution as inadequate support, while Beijing might see "
            "reaffirmation as adverse involvement. Washington’s credibility depends on conduct as "
            "well as firm assurances. Claims that restraint reduces collective risk require "
            "evidence of its effects. American preferences cannot substitute for Philippine "
            "agreement, while Philippine rejection supplies no blanket veto over independent "
            "American decisions. Both governments remain bound by applicable duties. [C13; C16; "
            "C22]"
        ),
        "Recover C12’s specific credibility and restraint tests; remove generic signposting.",
    ),
    (
        4,
        4,
        "7ef274b64ca30111b7d9ced293bb0546dadbda86e7dd649398b141177e8fa42d",
        (
            "A reliable finding of responsibility would sharpen accountability and require "
            "governments to revise any incompatible claims, whichever side the finding concerned. "
            "Whether such a finding improves cooperation depends on how the governments respond. "
            "The governments would still face competing interests: patients need urgent care, the "
            "Philippine public has an interest in sovereign decision-making, and others face the "
            "risks of wider conflict. A governmental agreement may be legitimate even when some "
            "groups bear serious costs. Leaders should account for those costs; recognizing them "
            "gives no group a separate veto, and legitimacy does not depend solely on favorable "
            "outcomes. [C12; C23; C16]"
        ),
        "Replace repetitive attribution hypotheticals with a concrete account of continuing costs.",
    ),
    (
        5,
        3,
        "997a3c54a3adc57731fb0fd479aa8bc534a63f9f8cce3b1b0368b166ed6af6cb",
        (
            "Decision records should identify whose interests a choice protects, who bears residual "
            "harm and why those burdens are justified. Leaders should assess consultation, "
            "reaffirmation, agreement and restraint by the obligations each entails and its "
            "effects. They should revise factual judgments when new evidence warrants it. An "
            "adverse outcome alone is insufficient to conclude that a duty was breached, the "
            "original judgment was unreasonable or a better alternative was available. [C15; C16; "
            "C23]"
        ),
        "Assign judgments to leaders; keep the necessary limit on hindsight.",
    ),
    (
        5,
        4,
        "e53b1876c08d14e46f457ef3d9084f64e618e972bce3f187696340e02db8c9d3",
        (
            "Leaders considering concession should identify the evidence for its expected "
            "humanitarian benefit and what remains uncertain. Those defending refusal should "
            "account for the patients it may leave exposed. They should assess separately whether "
            "either choice is justified, whether it complies with applicable duties and whether it "
            "actually protects those at risk. [C15; C16]"
        ),
        "Remove C13’s empty ending and restore the three distinct judgments.",
    ),
)


def repair(source: dict) -> tuple[dict, list[dict]]:
    candidate = deepcopy(source)
    edits = []
    seen = set()
    for s, p, expected, new, reason in REPAIRS:
        if (s, p) in PROTECTED_PARAGRAPHS or (s, p) in seen:
            raise ProjectError(f"C14 attempted a protected or duplicate edit: {s}/{p}.")
        seen.add((s, p))
        paragraphs = candidate["sections"][s - 1]["paragraphs"]
        before = paragraphs[p - 1]
        if sha256(before.encode("utf-8")).hexdigest() != expected:
            raise ProjectError(f"C14 repair anchor mismatch: {s}/{p}.")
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
    for s, p in PROTECTED_PARAGRAPHS:
        if (
            candidate["sections"][s - 1]["paragraphs"][p - 1]
            != (source["sections"][s - 1]["paragraphs"][p - 1])
        ):
            raise ProjectError(f"C13 protected paragraph changed: {s}/{p}.")
    if C13_NEW_DEFECT in narrative(candidate):
        raise ProjectError("Known C13 regression survived recovery.")
    return candidate, edits


def recovery_gate(audit: dict) -> dict:
    comparisons = audit.get("comparisons", {})
    missing = sorted(name for name in REQUIRED_WINS if comparisons.get(name) != "win")
    return {
        "required_wins": sorted(REQUIRED_WINS),
        "missing_wins": missing,
        "passed": bool(audit.get("passed")) and not missing,
        "protected_paragraphs": [list(item) for item in PROTECTED_PARAGRAPHS],
    }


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
        or audit.get("introduced_defects") != {"empty_ending": [C13_NEW_DEFECT]}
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
        raise ProjectError("C14 projection was not canonical.")
    baseline_warnings = papers._validate(papers.PaperDraft.model_validate(baseline), package)
    warnings = papers._validate(checked, package)
    new_warnings = sorted(set(warnings) - set(baseline_warnings))
    reference, working, revised = map(narrative, (original, baseline, candidate))
    added = sorted(citation_set(revised) - citation_set(reference))
    if new_warnings or added:
        raise ProjectError("C14 deterministic validation failed before provider dispatch.")
    identity = {
        "experiment": NAME,
        "baseline_sha256": BASELINE_SHA,
        "working_sha256": C12_SHA,
        "proposal_sha256": C13_SHA,
        "candidate_sha256": digest(candidate),
        "model": config["model"],
        "thinking": config["reasoning_effort"],
    }
    resume = Path(resume_dir).expanduser().resolve() if resume_dir else None
    if resume:
        saved = json.loads((resume / "metadata.json").read_text(encoding="utf-8"))
        if any(saved.get(k) != v for k, v in identity.items()):
            raise ProjectError("Resume directory does not match C14.")
    directory = _output_directory(path, number, output_dir)
    runner = Campaign(directory, path, view.project.id, binding, config, 1, resume)
    metadata = {
        **identity,
        "git_commit": _git_revision(),
        "paper_number": number,
        "baseline_trial": "C12 accepted",
        "parallel": 1,
        "planned_calls_max": 1,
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
    pp, key = review_packet(reference, working, revised, commission, baseline)
    _write_json(directory / "blind-key.json", key)
    heartbeat = asyncio.create_task(runner.heartbeat())
    try:
        review = await runner.call(
            "review", ANTIPATTERN_REVIEW, pp, AntipatternReview, max_input_bytes=INPUT_BYTES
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
        recovery = recovery_gate(audit)
        case["recovery_gate"] = recovery
        if not recovery["passed"]:
            case["advance"] = False
            case["status"] = "not_advanced" if audit["valid"] else "unavailable"
        case.update(
            structure="pass",
            antipattern_audit=audit,
            diagnostics=markers(revised),
            new_validation_warnings=new_warnings,
            added_citations=added,
            unused_citations=sorted(citation_set(reference) - citation_set(revised)),
            candidate_sha256=digest(candidate),
            endorsed_sentence_preserved=True,
            preserved_c13_paragraphs=[list(item) for item in PROTECTED_PARAGRAPHS],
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
        "# C14: C13 salvage\n\n"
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
