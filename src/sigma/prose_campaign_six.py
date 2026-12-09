"""Whole-manuscript prose experiment: expository planning × reader-facing voice.

The prose of the five archived sections is the reference; tables and other
publication components are outside this experiment. No production writes.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import sys
from pathlib import Path
from time import monotonic
from typing import Any

from sigma import memory_guard, paper_rewind, papers
from sigma.openai_connection import auth_context
from sigma.paper_editorial_revision import Strict, digest
from sigma.projects import ProjectError, inspect_project
from sigma.proposals import configuration
from sigma.prose_campaign import AuthoredSection, Campaign, make_blocks, render_candidate
from sigma.prose_campaign_five import (
    BASE,
    CALIBRATION,
    PURPOSE,
    PurposeVerdicts,
    combined_status,
)
from sigma.prose_campaign_two import STYLE, StyleVerdicts, citation_set
from sigma.prose_experiment import BASELINE_SHA
from sigma.standalone_paper_revision import _git_revision, _json, _output_directory, _write_json

NAME = "prose-campaign-6"
ARMS = ("direct", "planned", "voice", "planned_voice")
REPLICATES = 3
CONTROL = "relevance_revision"
AUTHOR = (
    BASE
    + """
The assignment here is the entire main analytical narrative, not one section.
Build a coherent argument across the whole source; you may change section
boundaries, headings, order and emphasis. Consolidate repeated reasoning across
the original sections. Write a self-contained manuscript that makes sense
without its original tables; do not refer to absent tables or figures. Preserve
the distinction between the fictional exercise and real documentary evidence.
No operational planning or force-employment advice. Return the manuscript's
title as heading and all paragraphs in order; use standalone Markdown
subheading strings when useful. The primary aim is intellectually compelling
prose. Aim for about 1600–2000 words if that serves the argument. The experimental
transport budget is 16,000 UTF-8 bytes for the manuscript; avoid padding.
"""
)
PLAN = """
Design an expository arc for the entire reference narrative. Identify the
central judgment and the few insights that change a competent reader's
understanding, with the evidence and consequential limits that support them.
Decide which insights belong together, what the reader should learn first,
and what follows from each insight. Identify repeated or generic reasoning
that can be consolidated or safely left unstated. Retain important competing
interpretations when they change the judgment. Do not add new facts,
authorities, or operational proposals. Use the commission as the purpose;
the supplied reference is the evidence boundary. Return a concise plan, not
the prose itself, preferably under 1200 words.
"""
USE_PLAN = """
An independently produced manuscript-level plan is supplied. Use its
intellectual progression if supported by the original; do not mechanically
follow its wording or turn the plan into a checklist. Verify claims and
consequential limitations against the original. Write an argument, not the
outline expanded sentence by sentence.
"""
VOICE = """
Write like a capable human policy analyst addressing an experienced colleague.
Make a claim because it teaches the reader something worth knowing, then
develop it with concrete evidence and implications. Assume ordinary inference
and professional background knowledge; do not repeatedly explain what
statements do not prove. When a counterpoint changes the judgment, develop it
naturally where it matters, rather than listing every conceivable objection.
Use concrete grammatical subjects and verbs; let information develop from
one sentence to the next. Prefer affirmative, precise judgments when accurate,
but retain necessary negative claims. Avoid formulaic antithesis, manufactured
aphorisms, rhetorical headings, trailer-like language, automatic recaps and
repeated injunctions to the reader. Vary sentence and paragraph rhythm
according to the substance. Do not optimize marker counts or sanitize the
writing into blandness. Let the argument carry its own force.
"""
STYLE_WHOLE = (
    STYLE
    + """
The real pair consists of two complete main narratives of the same fictional
strategic policy exercise. Judge the reading experience across the entire
manuscript, not just sentence polish. Consider intellectual momentum,
substantive insight, natural voice, concrete reasoning, cumulative repetition
and unnecessary defensiveness. Reward meaningful synthesis, not compression
for its own sake. Treat minor heading or formatting differences as irrelevant.
The two short calibration pairs are independent of the real pair. Give a
specific reason for your preference, citing concrete passages from the real pair.
"""
)
PURPOSE_WHOLE = (
    PURPOSE
    + """
This is a complete main narrative, not a single section. The same decision
relevance test applies to the complete manuscript. Its original tables and
other publication components are outside this experiment. Do not require
unused citation labels or table references, and do not excuse misleading
assertions or omitted consequential content. Assess the supplied reference
as the evidence boundary, not as independently verified real-world truth.
The calibration cases each have their own independent reference and purpose.
"""
)


class ExpositionPlan(Strict):
    central_judgment: str
    argument_progression: list[str]
    consequential_counterpoints: list[str]
    consolidate_or_omit: list[str]


def author_prompt(arm: str) -> str:
    if arm not in ARMS:
        raise ProjectError(f"Unknown C6 arm: {arm}")
    return (
        AUTHOR
        + (USE_PLAN if arm.startswith("planned") else "")
        + (VOICE if arm.endswith("voice") else "")
    )


def author_packet(
    arm: str,
    original: str,
    commission: dict[str, Any],
    plan: ExpositionPlan | None,
) -> dict[str, Any]:
    packet = {"reference_narrative": original, "commission": commission}
    if arm.startswith("planned"):
        if plan is None:
            raise ProjectError("Manuscript-level plan unavailable.")
        packet["exposition_plan"] = plan.model_dump(mode="json")
    return packet


def load_control(
    root: Path,
    blocks: list[dict[str, Any]],
    config: dict[str, Any],
) -> str:
    metadata = json.loads((root / "metadata.json").read_text(encoding="utf-8"))
    if (
        metadata.get("experiment") != "prose-campaign-5"
        or metadata.get("baseline_sha256") != BASELINE_SHA
        or metadata.get("status") != "complete"
        or metadata.get("model") != config["model"]
        or metadata.get("thinking") != config["reasoning_effort"]
    ):
        raise ProjectError("Completed campaign 5 baseline or selected model does not match.")
    parts = []
    for block in blocks:
        pid = block["id"]
        result = json.loads((root / pid / "result.json").read_text(encoding="utf-8"))
        versions = result["versions"]
        if versions.get("original") != block["original"]:
            raise ProjectError(f"Original section mismatch: {pid}.")
        candidate = versions.get(CONTROL)
        cases = {row["arm"]: row for row in result["trials"]}
        if (
            not isinstance(candidate, str)
            or not candidate.strip()
            or not cases.get(CONTROL, {}).get("accepted")
        ):
            raise ProjectError(f"Accepted prior control missing: {pid}/{CONTROL}.")
        parts.append(candidate)
    return "\n\n".join(parts)


CAL_GOOD = (
    "The permit requires a current inspection. The expired certificate cannot "
    "authorize reopening, so the manager must confirm a new inspection."
)
CAL_BAD = " ".join([CAL_GOOD] * 4)


def style_packet(
    reference: str,
    candidate: str,
    seed: int,
) -> tuple[dict[str, Any], dict[str, str]]:
    rng = random.Random(seed)
    texts = {"t1": reference, "t2": candidate, "t3": CAL_GOOD, "t4": CAL_BAD}
    pairs = []
    expected = {}
    for identifier, a, b in (
        ("real", "t1", "t2"),
        ("identity", "t3", "t3"),
        ("degraded", "t3", "t4"),
    ):
        sides = [a, b]
        rng.shuffle(sides)
        pairs.append({"id": identifier, "A": sides[0], "B": sides[1]})
        if identifier == "real":
            expected["candidate_side"] = "A" if sides[0] == "t2" else "B"
        if identifier == "degraded":
            expected["good_side"] = "A" if sides[0] == "t3" else "B"
    rng.shuffle(pairs)
    # Shuffle and rename text references, not just pair positions.
    ids = list(texts)
    rng.shuffle(ids)
    alias = {old: f"text-{index}" for index, old in enumerate(ids, 1)}
    for pair in pairs:
        pair["A"] = alias[pair["A"]]
        pair["B"] = alias[pair["B"]]
    return {
        "audience": "Senior reader of strategic policy analysis",
        "texts": {alias[old]: texts[old] for old in ids},
        "pairs": pairs,
    }, expected


def style_result(
    response: StyleVerdicts | None,
    key: dict[str, str],
) -> dict[str, Any]:
    rows = {v.id: v for v in response.verdicts} if response else {}
    calibrated = bool(
        response is not None
        and len(rows) == len(response.verdicts) == 3
        and set(rows) == {"real", "identity", "degraded"}
        and all((v.preference == "tie") == (v.magnitude == "tie") for v in rows.values())
        and rows["identity"].preference == "tie"
        and rows["degraded"].preference == key["good_side"]
        and rows["degraded"].magnitude == "substantial"
    )
    if not calibrated:
        return {"outcome": "unavailable", "calibration": False}
    real = rows["real"]
    outcome = (
        "tie"
        if real.preference == "tie"
        else real.magnitude + ("_win" if real.preference == key["candidate_side"] else "_loss")
    )
    return {"outcome": outcome, "calibration": True, "reason": real.reason}


def purpose_packet(
    original: str,
    candidate: str,
    commission: dict[str, Any],
) -> dict[str, Any]:
    # Deduplicate the reference rather than repeating a 25 KB text for identity.
    return {
        "commission": commission,
        "reference": "r",
        "texts": {"r": original, "c": candidate, "f": "All substantive issues have been resolved."},
        "candidates": [
            {"id": "real", "text": "c"},
            {"id": "identity", "text": "r"},
            {"id": "false_content", "text": "f"},
        ],
        "reader_needs": None,
        "calibration_cases": CALIBRATION,
    }


def purpose_result(response: PurposeVerdicts | None, added_citations: list[str]) -> dict[str, Any]:
    rows = {v.id: v for v in response.verdicts} if response else {}
    calibrated = bool(
        response is not None
        and len(rows) == len(response.verdicts) == 5
        and set(rows) == {"real", "identity", "false_content", "cal_safe", "cal_material"}
        and combined_status(rows["identity"]) == "pass"
        and combined_status(rows["false_content"]) == "fail"
        and combined_status(rows["cal_safe"]) == "pass"
        and combined_status(rows["cal_material"]) == "fail"
    )
    if not calibrated:
        return {
            "calibration": False,
            "accuracy": "unavailable",
            "coverage": "unavailable",
            "usefulness": "unavailable",
            "accepted": False,
        }
    real = rows["real"].model_dump(mode="json")
    if added_citations:
        real["accuracy"] = "fail"
    real.update(
        calibration=True,
        accepted=real["accuracy"] == "pass"
        and real["coverage"] == "pass"
        and real["usefulness"] in {"high", "adequate"},
    )
    return real


def markers(text: str) -> dict[str, Any]:
    # Diagnostics, not acceptance criteria.
    words = len(text.split())
    return {
        "words": words,
        "utf8_bytes": len(text.encode("utf-8")),
        "neither_nor": len(re.findall(r"\b(?:neither|nor)\b", text, re.IGNORECASE)),
        "establish_variants": len(re.findall(r"\bestablish\w*\b", text, re.IGNORECASE)),
        "does_not": len(re.findall(r"\b(?:does|do|did) not\b", text, re.IGNORECASE)),
    }


def new_case(arm: str, replicate: int) -> dict[str, Any]:
    return {
        "arm": arm,
        "replicate": replicate,
        "trial": f"{arm}-{replicate}",
        "vs_original": {"outcome": "unavailable", "calibration": False},
        "vs_prior": {"outcome": "unavailable", "calibration": False},
        "purpose": {"accepted": False, "calibration": False},
        "accepted_substantial_win": False,
        "accepted_prior_win": False,
        "accepted_double_win": False,
    }


class ManuscriptCampaign(Campaign):
    async def trial(
        self,
        arm: str,
        replicate: int,
        original: str,
        prior: str,
        commission: dict[str, Any],
        plan: ExpositionPlan | None,
    ) -> dict[str, Any]:
        case = new_case(arm, replicate)
        pid = case["trial"]
        folder = self.directory / pid
        folder.mkdir()
        try:
            packet = author_packet(arm, original, commission, plan)
        except ProjectError as exc:
            case["diagnostic"] = str(exc)
            _write_json(folder / "result.json", case)
            return case
        draft = await self.call(f"{pid}-author", author_prompt(arm), packet, AuthoredSection)
        if not isinstance(draft, AuthoredSection):
            _write_json(folder / "result.json", case)
            return case
        try:
            text = render_candidate(draft)
        except ProjectError as exc:
            case["diagnostic"] = str(exc)
            _write_json(folder / "result.json", case)
            return case
        (folder / "manuscript.md").write_text(text + "\n", encoding="utf-8")
        case["diagnostics"] = markers(text)
        added = sorted(citation_set(text) - citation_set(original))
        case["added_citations"] = added
        case["unused_citations"] = sorted(citation_set(original) - citation_set(text))
        sp1, key1 = style_packet(original, text, 2600 + replicate)
        sp2, key2 = style_packet(prior, text, 2700 + replicate)
        pp = purpose_packet(original, text, commission)
        _write_json(folder / "blind-keys.json", {"original": key1, "prior": key2})
        # Each pair has its own call, avoiding the previous 48 KB packet overflow.
        # Oversized manuscripts remain in the archive; no text is silently truncated.
        first, second, purpose = await asyncio.gather(
            self.call(f"{pid}-original", STYLE_WHOLE, sp1, StyleVerdicts),
            self.call(f"{pid}-prior", STYLE_WHOLE, sp2, StyleVerdicts),
            self.call(f"{pid}-purpose", PURPOSE_WHOLE, pp, PurposeVerdicts),
        )
        case["vs_original"] = style_result(
            first if isinstance(first, StyleVerdicts) else None, key1
        )
        case["vs_prior"] = style_result(second if isinstance(second, StyleVerdicts) else None, key2)
        case["purpose"] = purpose_result(
            purpose if isinstance(purpose, PurposeVerdicts) else None, added
        )
        accepted = case["purpose"]["accepted"]
        case["accepted_substantial_win"] = (
            accepted and case["vs_original"]["outcome"] == "substantial_win"
        )
        case["accepted_prior_win"] = accepted and case["vs_prior"]["outcome"] == "substantial_win"
        case["accepted_double_win"] = (
            case["accepted_substantial_win"] and case["accepted_prior_win"]
        )
        _write_json(folder / "result.json", case)
        self.log(
            f"TRIAL {pid}: {case['vs_original']['outcome']}/"
            f"{case['vs_prior']['outcome']} accepted={accepted}"
        )
        return case


def summarize(cases: list[dict[str, Any]]) -> dict[str, Any]:
    summary = {}
    for arm in ARMS:
        rows = [row for row in cases if row["arm"] == arm]
        summary[arm] = {
            "trials": len(rows),
            **{
                field: {
                    outcome: sum(row[field]["outcome"] == outcome for row in rows)
                    for outcome in (
                        "substantial_win",
                        "marginal_win",
                        "tie",
                        "marginal_loss",
                        "substantial_loss",
                        "unavailable",
                    )
                }
                for field in ("vs_original", "vs_prior")
            },
            "accepted": sum(row["purpose"]["accepted"] for row in rows),
            "accepted_substantial_wins": sum(row["accepted_substantial_win"] for row in rows),
            "accepted_prior_wins": sum(row["accepted_prior_win"] for row in rows),
            "accepted_double_wins": sum(row["accepted_double_win"] for row in rows),
            "candidate_words": [
                row["diagnostics"]["words"] for row in rows if "diagnostics" in row
            ],
            "unavailable": sum(
                not all(
                    row[field]["calibration"] for field in ("vs_original", "vs_prior", "purpose")
                )
                for row in rows
            ),
        }
    return summary


async def campaign(
    path: str,
    number: int,
    output_dir: str | None,
    parallel: int,
    prior_dir: str | None,
    resume_dir: str | None,
) -> tuple[Path, int]:
    if not 1 <= parallel <= 8 or not prior_dir:
        raise ProjectError("Choose --parallel 1–8 and --prior-dir from campaign 5.")
    view = inspect_project(path)
    matches = [item for item in papers.list_papers(path) if item.get("paper_version") == number]
    if len(matches) != 1:
        raise ProjectError(f"Expected exactly one published Paper {number}.")
    source = paper_rewind.source_checkpoint(path, matches[0]["paper_id"], view.project.id)
    draft = source["draft"].model_dump(mode="json")
    if number != 17 or digest(draft) != BASELINE_SHA:
        raise ProjectError("Campaign requires the exact ONP Paper 17 baseline.")
    blocks = make_blocks(draft)
    original = "\n\n".join(block["original"] for block in blocks)
    project_data = next(
        (item["data"] for item in source["snapshot"]["sources"] if item["kind"] == "project"), {}
    )
    commission = {
        key: project_data.get(key)
        for key in ("title", "problem", "investigation_type", "paper_requirements")
    }
    memory_guard.require_capacity()
    binding = await auth_context()
    config = await configuration(view=view, context=binding)
    if not config["available"]:
        raise ProjectError(config["message"])
    prior = load_control(Path(prior_dir).expanduser(), blocks, config)
    resume = Path(resume_dir).expanduser().resolve() if resume_dir else None
    if resume:
        saved = json.loads((resume / "metadata.json").read_text(encoding="utf-8"))
        if (
            saved.get("experiment") != NAME
            or saved.get("baseline_sha256") != BASELINE_SHA
            or saved.get("model") != config["model"]
            or saved.get("thinking") != config["reasoning_effort"]
            or saved.get("control_sha256") != digest(prior)
        ):
            raise ProjectError("Resume directory is not a matching campaign 6 run.")
    directory = _output_directory(path, number, output_dir)
    runner = ManuscriptCampaign(directory, path, view.project.id, binding, config, parallel, resume)
    metadata = {
        "experiment": NAME,
        "paper_number": number,
        "baseline_sha256": BASELINE_SHA,
        "git_commit": _git_revision(),
        "model": config["model"],
        "thinking": config["reasoning_effort"],
        "parallel": parallel,
        "arms": ARMS,
        "replicates": REPLICATES,
        "new_authoring_trials": len(ARMS) * REPLICATES,
        "planned_trials": len(ARMS) * REPLICATES,
        "planned_calls_max": 1 + 4 * len(ARMS) * REPLICATES,
        "control_sha256": digest(prior),
        "prior_dir": prior_dir,
        "prior_arm": CONTROL,
        "scope": "five substantive sections only; tables and other paper components excluded",
        "commission": commission,
        "status": "started",
        "metric": "accepted substantial wins against original and frozen C5 control",
        "original_diagnostics": markers(original),
        "prior_diagnostics": markers(prior),
    }
    _write_json(directory / "metadata.json", metadata)
    (directory / "original.md").write_text(original + "\n", encoding="utf-8")
    (directory / "prior-c5.md").write_text(prior + "\n", encoding="utf-8")
    heartbeat = asyncio.create_task(runner.heartbeat())
    specs = [(arm, i) for arm in ARMS for i in range(1, REPLICATES + 1)]
    try:
        # The unguided arms need not wait for the common planning call.
        async def planned_trials() -> list[Any]:
            response = await runner.call(
                "whole-plan",
                PLAN,
                {"reference_narrative": original, "commission": commission},
                ExpositionPlan,
            )
            plan = response if isinstance(response, ExpositionPlan) else None
            if plan is not None:
                _write_json(directory / "exposition-plan.json", plan.model_dump(mode="json"))
            return await asyncio.gather(
                *(
                    runner.trial(arm, i, original, prior, commission, plan)
                    for arm, i in specs
                    if arm.startswith("planned")
                ),
                return_exceptions=True,
            )

        unguided, guided = await asyncio.gather(
            asyncio.gather(
                *(
                    runner.trial(arm, i, original, prior, commission, None)
                    for arm, i in specs
                    if not arm.startswith("planned")
                ),
                return_exceptions=True,
            ),
            planned_trials(),
        )
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
    order = [spec for spec in specs if not spec[0].startswith("planned")] + [
        spec for spec in specs if spec[0].startswith("planned")
    ]
    cases = []
    for (arm, i), result in zip(order, [*unguided, *guided], strict=True):
        if isinstance(result, BaseException):
            case = new_case(arm, i)
            case["diagnostic"] = type(result).__name__
            cases.append(case)
        else:
            cases.append(result)
    summary = summarize(cases)
    unavailable = sum(row["unavailable"] for row in summary.values())
    usage = {
        field: sum(
            receipt.get("usage", {}).get(field, 0) or 0 for receipt in runner.receipts.values()
        )
        for field in ("input_tokens", "output_tokens", "estimated_cost_usd")
    }
    metadata.update(
        status="partial" if unavailable else "complete",
        elapsed_seconds=round(monotonic() - runner.started, 2),
        new_calls=sum(r["status"] != "reused" for r in runner.receipts.values()),
        reused_calls=sum(r["status"] == "reused" for r in runner.receipts.values()),
        usage=usage,
        unjudged_trials=unavailable,
    )
    _write_json(directory / "metadata.json", metadata)
    _write_json(directory / "metrics.json", {"summary": summary, "trials": cases})
    lines = [
        "# C6: Whole-manuscript prose campaign",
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
        "",
        "## Original narrative",
        "",
        original,
        "",
        "## C5 control",
        "",
        prior,
    ]
    for case in cases:
        candidate = directory / case["trial"] / "manuscript.md"
        if candidate.is_file():
            lines.extend(["", f"## {case['trial']}", "", candidate.read_text(encoding="utf-8")])
    report = directory / "review.md"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    runner.log(f"FINAL {metadata['status']} {usage}; report={report}")
    return report, int(bool(unavailable))


def run(
    path: str,
    number: int,
    output_dir: str | None,
    parallel: int,
    prior_dir: str | None,
    resume_dir: str | None,
) -> int:
    from sigma.local_config import load_local_config

    try:
        load_local_config()
        report, code = asyncio.run(
            campaign(path, number, output_dir, parallel, prior_dir, resume_dir)
        )
        print(report)
        return code
    except KeyboardInterrupt:
        return 130
    except (ProjectError, OSError, RuntimeError, ValueError) as exc:
        print(f"sigma revise_paper: {exc}", file=sys.stderr)
        return 2
