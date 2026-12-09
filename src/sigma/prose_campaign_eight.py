"""C8: whole-narrative preservation pressure crossed with length targeting.

Papers 16 and 17 are fixed. All arms share the same transport ceiling,
whole-manuscript scope, style judge, and consequential-coverage evaluator.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from time import monotonic
from typing import Any

from sigma import memory_guard, paper_rewind, papers
from sigma.openai_connection import auth_context
from sigma.paper_editorial_revision import digest
from sigma.projects import ProjectError, inspect_project
from sigma.proposals import configuration
from sigma.prose_campaign import AuthoredSection, Campaign, render_candidate, section_text
from sigma.prose_campaign_five import PurposeVerdicts
from sigma.prose_campaign_six import (
    AUTHOR,
    PURPOSE_WHOLE,
    STYLE_WHOLE,
    markers,
    purpose_packet,
    purpose_result,
    style_packet,
    style_result,
)
from sigma.prose_campaign_two import StyleVerdicts, citation_set
from sigma.prose_experiment import BASELINE_SHA
from sigma.standalone_paper_revision import _git_revision, _json, _output_directory, _write_json

NAME = "prose-campaign-8"
ARMS = ("relevant_target", "relevant_open", "complete_target", "complete_open")
REPLICATES = 2
PAPER_COUNT = 2
PAPER_NUMBERS = (16, 17)
TRANSPORT_BYTES = 18000
# C8-only allowance for complete reference + candidate + commissioning context.
PURPOSE_INPUT_BYTES = 52000

RELEVANCE = """The reader is competent and can infer ordinary logical distinctions.
Say what is worth learning; do not narrate the investigation's entire reasoning
process. Include evidence and qualifications when they alter understanding,
confidence, priorities or choices. Discuss counterpoints when they matter,
not merely because they can be stated. You need not retain every proposition,
citation label, caveat, technical detail or quotation from the reference."""
COMPLETENESS = """Retain every distinct substantive proposition, finding, qualification,
evidentiary limitation, counterpoint, legal condition and source citation from the
reference, even when a competent reader could reasonably infer it. Consolidate true
repetition, but do not omit a distinct point merely because it has little decision
relevance. Preserve exact quotations when necessary to retain their meaning."""
LENGTH = """Aim for about 1600–2000 words if that serves the argument. The experimental
transport budget is 16,000 UTF-8 bytes for the manuscript; avoid padding."""


def author_prompt(arm: str) -> str:
    if arm not in ARMS:
        raise ProjectError(f"Unknown C8 arm: {arm}")
    if RELEVANCE not in AUTHOR or LENGTH not in AUTHOR:
        raise ProjectError("Frozen C6 prompt no longer matches C8's factorial substitutions.")
    target = (
        "Aim for about 1600–2000 words if that serves the argument."
        if arm.endswith("_target")
        else "Choose the length warranted by the argument; no word-count target."
    )
    ceiling = (
        f"All drafts share an experimental transport ceiling of {TRANSPORT_BYTES:,} "
        "UTF-8 bytes. Do not pad or truncate an unfinished argument."
    )
    text = AUTHOR.replace(LENGTH, target + " " + ceiling)
    text = text.replace("without an arbitrary length target, notes", "without notes")
    if arm.startswith("complete_"):
        text = text.replace(RELEVANCE, COMPLETENESS)
    return text


def preflight(original: str, commission: dict[str, Any]) -> None:
    # Both length conditions have the same wire ceiling, not an unlimited budget.
    dummy = "x " * (TRANSPORT_BYTES // 2)
    style, _ = style_packet(original, dummy, 1)
    for packet in (style, purpose_packet(original, dummy, commission)):
        papers._provider_input_text(
            packet, "sigma_editorial_campaign_judge", papers.MAX_PROVIDER_INPUT_BYTES
        )


def sources(
    path: str,
    upper: int,
    project_id: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    eligible = sorted(
        (
            row
            for row in papers.list_papers(path)
            if row.get("paper_version") in PAPER_NUMBERS and row["paper_version"] <= upper
        ),
        key=lambda row: row["paper_version"],
        reverse=True,
    )
    selected = []
    excluded = []
    seen = set()
    for row in eligible:
        version = row["paper_version"]
        try:
            source = paper_rewind.source_checkpoint(path, row["paper_id"], project_id)
            draft = source["draft"].model_dump(mode="json")
            fingerprint = digest(draft)
            if version == 17 and fingerprint != BASELINE_SHA:
                raise ProjectError("Development baseline mismatch.")
            original = "\n\n".join(
                section_text(section["heading"], section["paragraphs"])
                for section in draft["sections"]
            )
            if not original.strip() or digest(original) in seen:
                raise ProjectError("Empty or duplicate narrative.")
            project_data = next(
                (
                    item["data"]
                    for item in source["snapshot"]["sources"]
                    if item["kind"] == "project"
                ),
                {},
            )
            commission = {
                key: project_data.get(key)
                for key in ("title", "problem", "investigation_type", "paper_requirements")
            }
            preflight(original, commission)
        except (ProjectError, OSError, KeyError, TypeError, ValueError) as exc:
            excluded.append(
                {
                    "paper_number": version,
                    "reason": str(exc) if isinstance(exc, ProjectError) else type(exc).__name__,
                }
            )
            continue
        seen.add(digest(original))
        selected.append(
            {
                "paper_number": version,
                "draft_sha256": fingerprint,
                "narrative_sha256": digest(original),
                "original": original,
                "commission": commission,
            }
        )
        if len(selected) == PAPER_COUNT:
            break
    return selected, excluded


def case_for(number: int, arm: str, replicate: int) -> dict[str, Any]:
    return {
        "paper_number": number,
        "arm": arm,
        "replicate": replicate,
        "trial": f"paper-{number}-{arm}-{replicate}",
        "style": {"outcome": "unavailable", "calibration": False},
        "purpose": {"accepted": False, "calibration": False},
        "accepted_substantial_win": False,
    }


def summarize(cases: list[dict[str, Any]]) -> dict[str, Any]:
    def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "trials": len(rows),
            "accepted": sum(row["purpose"]["accepted"] for row in rows),
            "substantial_wins": sum(row["style"]["outcome"] == "substantial_win" for row in rows),
            "accepted_substantial_wins": sum(row["accepted_substantial_win"] for row in rows),
            "unavailable": sum(
                not (row["style"]["calibration"] and row["purpose"]["calibration"]) for row in rows
            ),
            "candidate_words": [
                row["diagnostics"]["words"] for row in rows if "diagnostics" in row
            ],
            "transport_ceiling_exceeded": sum(
                row.get("transport_ceiling_exceeded", False) for row in rows
            ),
        }

    return {
        "by_arm": {arm: aggregate([row for row in cases if row["arm"] == arm]) for arm in ARMS},
        "by_paper": {
            str(number): {
                arm: aggregate(
                    [row for row in cases if row["paper_number"] == number and row["arm"] == arm]
                )
                for arm in ARMS
            }
            for number in sorted({row["paper_number"] for row in cases})
        },
        "overall": aggregate(cases),
    }


class TransferCampaign(Campaign):
    async def trial(
        self,
        paper: dict[str, Any],
        arm: str,
        replicate: int,
    ) -> dict[str, Any]:
        case = case_for(paper["paper_number"], arm, replicate)
        label = case["trial"]
        folder = self.directory / label
        folder.mkdir()
        original, commission = paper["original"], paper["commission"]
        packet = {"reference_narrative": original, "commission": commission}
        response = await self.call(f"{label}-author", author_prompt(arm), packet, AuthoredSection)
        if not isinstance(response, AuthoredSection):
            _write_json(folder / "result.json", case)
            return case
        try:
            candidate = render_candidate(response)
        except ProjectError as exc:
            case["diagnostic"] = str(exc)
            _write_json(folder / "result.json", case)
            return case
        (folder / "manuscript.md").write_text(candidate + "\n", encoding="utf-8")
        case["diagnostics"] = markers(candidate)
        case["original_words"] = len(original.split())
        case["transport_ceiling_exceeded"] = case["diagnostics"]["utf8_bytes"] > TRANSPORT_BYTES
        added = sorted(citation_set(candidate) - citation_set(original))
        case["added_citations"] = added
        case["unused_citations"] = sorted(citation_set(original) - citation_set(candidate))
        sp, key = style_packet(original, candidate, 3100 + replicate + paper["paper_number"])
        pp = purpose_packet(original, candidate, commission)
        _write_json(folder / "blind-key.json", key)
        style, purpose = await asyncio.gather(
            self.call(f"{label}-style", STYLE_WHOLE, sp, StyleVerdicts),
            self.call(
                f"{label}-purpose",
                PURPOSE_WHOLE,
                pp,
                PurposeVerdicts,
                max_input_bytes=PURPOSE_INPUT_BYTES,
            ),
        )
        case["style"] = style_result(style if isinstance(style, StyleVerdicts) else None, key)
        case["purpose"] = purpose_result(
            purpose if isinstance(purpose, PurposeVerdicts) else None, added
        )
        case["accepted_substantial_win"] = (
            case["purpose"]["accepted"] and case["style"]["outcome"] == "substantial_win"
        )
        _write_json(folder / "result.json", case)
        self.log(f"{label}: {case['style']['outcome']} accepted={case['purpose']['accepted']}")
        return case

    async def manuscript(self, paper: dict[str, Any]) -> list[dict[str, Any]]:
        number = paper["paper_number"]
        folder = self.directory / f"paper-{number}"
        folder.mkdir()
        (folder / "original.md").write_text(paper["original"] + "\n", encoding="utf-8")
        _write_json(folder / "source.json", {k: v for k, v in paper.items() if k != "original"})

        specs = [(arm, rep) for arm in ARMS for rep in range(1, REPLICATES + 1)]
        results = await asyncio.gather(
            *(self.trial(paper, arm, rep) for arm, rep in specs), return_exceptions=True
        )
        cases = []
        for (arm, rep), result in zip(specs, results, strict=True):
            if isinstance(result, BaseException):
                case = case_for(number, arm, rep)
                case["diagnostic"] = type(result).__name__
                cases.append(case)
            else:
                cases.append(result)
        return cases


async def campaign(
    path: str,
    number: int,
    output_dir: str | None,
    parallel: int,
    resume_dir: str | None,
) -> tuple[Path, int]:
    if not 1 <= parallel <= 8 or number != 17:
        raise ProjectError("Choose --parallel 1–8 and paper number 17 for the fixed 16/17 pair.")
    view = inspect_project(path)
    selected, excluded = sources(path, number, view.project.id)
    if not selected:
        raise ProjectError("No eligible archived narrative: " + _json(excluded))
    memory_guard.require_capacity()
    binding = await auth_context()
    config = await configuration(view=view, context=binding)
    if not config["available"]:
        raise ProjectError(config["message"])
    manifests = [{k: v for k, v in paper.items() if k != "original"} for paper in selected]
    fingerprint = digest(manifests)
    resume = Path(resume_dir).expanduser().resolve() if resume_dir else None
    if resume:
        previous = json.loads((resume / "metadata.json").read_text(encoding="utf-8"))
        if (
            previous.get("experiment") != NAME
            or previous.get("sources_sha256") != fingerprint
            or previous.get("model") != config["model"]
            or previous.get("thinking") != config["reasoning_effort"]
        ):
            raise ProjectError("Resume directory does not match selected sources or model.")
    directory = _output_directory(path, number, output_dir)
    runner = TransferCampaign(directory, path, view.project.id, binding, config, parallel, resume)
    count = len(selected) * len(ARMS) * REPLICATES
    metadata = {
        "experiment": NAME,
        "git_commit": _git_revision(),
        "status": "started",
        "model": config["model"],
        "thinking": config["reasoning_effort"],
        "parallel": parallel,
        "sources": manifests,
        "sources_sha256": fingerprint,
        "excluded": excluded,
        "maximum_paper_number": number,
        "requested_papers": PAPER_COUNT,
        "arms": ARMS,
        "replicates": REPLICATES,
        "planned_trials": count,
        "planned_calls_max": 3 * count,
        "transport_bytes": TRANSPORT_BYTES,
        "purpose_input_bytes": PURPOSE_INPUT_BYTES,
        "scope": "fixed ONP 16/17 pair, whole narrative, shared wire ceiling",
        "metric": "C6 frozen calibrated style and purpose; accepted substantial wins vs original",
    }
    _write_json(directory / "metadata.json", metadata)
    runner.log(f"{NAME}: {count} trials across {len(selected)} fixed manuscripts")
    heartbeat = asyncio.create_task(runner.heartbeat())
    try:
        results = await asyncio.gather(
            *(runner.manuscript(paper) for paper in selected), return_exceptions=True
        )
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
    cases = []
    for paper, result in zip(selected, results, strict=True):
        if isinstance(result, BaseException):
            for arm in ARMS:
                for rep in range(1, REPLICATES + 1):
                    case = case_for(paper["paper_number"], arm, rep)
                    case["diagnostic"] = type(result).__name__
                    cases.append(case)
        else:
            cases.extend(result)
    summary = summarize(cases)
    unavailable = summary["overall"]["unavailable"]
    usage = {
        field: sum(
            receipt.get("usage", {}).get(field, 0) or 0 for receipt in runner.receipts.values()
        )
        for field in ("input_tokens", "output_tokens", "estimated_cost_usd")
    }
    partial = bool(unavailable or len(selected) != PAPER_COUNT)
    metadata.update(
        status="partial" if partial else "complete",
        elapsed_seconds=round(monotonic() - runner.started, 2),
        new_calls=sum(r["status"] != "reused" for r in runner.receipts.values()),
        reused_calls=sum(r["status"] == "reused" for r in runner.receipts.values()),
        usage=usage,
        unjudged_trials=unavailable,
    )
    _write_json(directory / "metadata.json", metadata)
    _write_json(directory / "metrics.json", {"summary": summary, "trials": cases})
    lines = [
        "# C8: preservation pressure × length targeting",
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
    ]
    for case in cases:
        candidate = directory / case["trial"] / "manuscript.md"
        if candidate.is_file():
            lines.extend(["", f"## {case['trial']}", "", candidate.read_text(encoding="utf-8")])
    report = directory / "review.md"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    runner.log(f"FINAL {metadata['status']} {usage}; report={report}")
    return report, int(partial)


def run(
    path: str,
    number: int,
    output_dir: str | None,
    parallel: int,
    resume_dir: str | None,
) -> int:
    from sigma.local_config import load_local_config

    try:
        load_local_config()
        report, code = asyncio.run(campaign(path, number, output_dir, parallel, resume_dir))
        print(report)
        return code
    except KeyboardInterrupt:
        return 130
    except (ProjectError, OSError, RuntimeError, ValueError) as exc:
        print(f"sigma revise_paper: {exc}", file=sys.stderr)
        return 2
