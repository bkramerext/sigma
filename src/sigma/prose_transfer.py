"""One-shot transfer benchmark for any archived short publication.

One author and two separately blinded reviewers. No prior-directory input,
manuscript-specific instructions, production writes or automatic retries.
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
from sigma.paper_editorial_revision import Strict, digest
from sigma.projects import ProjectError, inspect_project
from sigma.proposals import configuration
from sigma.prose_campaign import Campaign
from sigma.prose_campaign_eighteen import ResidualCategory, absolute_gate, reading_text
from sigma.prose_campaign_five import CALIBRATION
from sigma.prose_campaign_six import markers, style_packet
from sigma.prose_campaign_ten import INPUT_BYTES, ReaderReview, assessment
from sigma.prose_campaign_two import citation_set
from sigma.prose_transfer_spec import AUTHOR, REVIEW, VERSION
from sigma.standalone_paper_revision import _git_revision, _json, _output_directory, _write_json

NAME = "prose-transfer-v1"
FIELDS = ("problem_framing", "methods", "limitations", "conclusions")
HEADING_FIELDS = (
    "summary_heading",
    "framing_heading",
    "methods_heading",
    "uncertainty_heading",
    "conclusion_heading",
)


class Section(Strict):
    section_index: int
    heading: str
    paragraphs: list[str]


class LayoutHeadings(Strict):
    summary_heading: str | None
    framing_heading: str | None
    methods_heading: str | None
    uncertainty_heading: str | None
    conclusion_heading: str | None


class Revision(Strict):
    title: str
    abstract: str
    problem_framing: list[str]
    methods: list[str]
    sections: list[Section]
    limitations: list[str]
    conclusions: list[str]
    layout_headings: LayoutHeadings | None


class TransferReview(ReaderReview):
    residuals: list[ResidualCategory]


def editable(draft):
    layout = draft.get("publication_layout")
    return {
        "title": draft["title"],
        "abstract": draft["abstract"],
        **{field: draft[field] for field in FIELDS},
        "sections": [
            {
                "section_index": i,
                "heading": section["heading"],
                "paragraphs": section["paragraphs"],
            }
            for i, section in enumerate(draft["sections"], 1)
        ],
        "layout_headings": {key: layout[key] for key in HEADING_FIELDS} if layout else None,
    }


def attachment_context(draft):
    return {
        "sections": [
            {
                "section_index": i,
                "claim_ids": section["claim_ids"],
                "tables": section["tables"],
                "examples": section.get("examples", []),
            }
            for i, section in enumerate(draft["sections"], 1)
        ],
        "visuals": {
            key: [
                {
                    "caption": item["caption"],
                    "placement_after_section": item.get("placement_after_section"),
                }
                for item in draft.get(key, [])
            ]
            for key in ("diagrams", "maps")
        },
        "open_obligations": draft.get("open_obligations", []),
    }


def project(original: dict, revision: Revision) -> dict:
    result = deepcopy(original)
    if not revision.title.strip() or not revision.abstract.strip():
        raise ProjectError("Empty title or abstract.")
    result.update(title=revision.title, abstract=revision.abstract)
    for field in FIELDS:
        value = getattr(revision, field)
        if bool(value) != bool(original[field]) or any(not row.strip() for row in value):
            raise ProjectError(f"Changed presence or inserted empty paragraph: {field}.")
        result[field] = list(value)
    if [row.section_index for row in revision.sections] != list(
        range(1, len(original["sections"]) + 1)
    ):
        raise ProjectError("Section identity or order changed.")
    old_headings = [row["heading"] for row in original["sections"]]
    new_headings = [row.heading for row in revision.sections]
    if len(set(old_headings)) != len(old_headings) or (
        len(set(new_headings)) != len(new_headings) or any(not x.strip() for x in new_headings)
    ):
        raise ProjectError("Empty or ambiguous heading.")
    for old, new, dest in zip(
        original["sections"],
        revision.sections,
        result["sections"],
        strict=True,
    ):
        if not new.paragraphs or any(not row.strip() for row in new.paragraphs):
            raise ProjectError("Empty section or paragraph.")
        if old.get("examples") and len(old["paragraphs"]) != len(new.paragraphs):
            raise ProjectError("Paragraph-anchored examples require unchanged paragraph count.")
        dest.update(heading=new.heading, paragraphs=list(new.paragraphs))
    mapping = dict(zip(old_headings, new_headings, strict=True))
    for key in ("diagrams", "maps"):
        for item in result.get(key, []):
            anchor = item.get("placement_after_section")
            if anchor in mapping:
                item["placement_after_section"] = mapping[anchor]
            elif anchor is not None:
                raise ProjectError("Unresolved visual anchor.")
    layout = result.get("publication_layout")
    headings = revision.layout_headings
    if bool(layout) != bool(headings):
        raise ProjectError("Publication layout presence changed.")
    if layout and headings:
        for key, value in headings.model_dump().items():
            if (layout[key] is None) != (value is None) or (
                value is not None and not value.strip()
            ):
                raise ProjectError(f"Layout heading presence changed: {key}.")
            layout[key] = value
    return result


def blind_packet(original, revised, commission, attachments, seed):
    packet, key = style_packet(original, revised, seed)
    real = next(row for row in packet["pairs"] if row["id"] == "real")
    packet["audience"] = "Competent reader specified by commission"
    packet["texts"].update(
        evidence_reference=original,
        false_content="This unrelated document contains only a grocery shopping list.",
    )
    packet.update(
        commission=commission,
        protected_context=attachments,
        reference="evidence_reference",
        candidates=[
            {"id": "A", "text": real["A"]},
            {"id": "B", "text": real["B"]},
            {"id": "identity", "text": "evidence_reference"},
            {"id": "false_content", "text": "false_content"},
        ],
        reader_needs=None,
        calibration_cases=CALIBRATION,
    )
    return packet, key


def evaluate(review, key, packet, added, warnings):
    if not isinstance(review, TransferReview):
        return {"calibrated": False, "accepted": False}
    result = assessment(review, key, added, warnings, targeted=True)
    residual = absolute_gate(review, key, packet)
    # A clean original need not be rewritten merely to manufacture a win.
    levels = {"low": 0, "adequate": 1, "high": 2}
    candidate = result.get("candidate_purpose", {})
    baseline = result.get("baseline_purpose", {})
    dimensions = result.get("comparisons", {})
    preserved = bool(
        result.get("calibrated")
        and candidate.get("accepted")
        and levels.get(candidate.get("usefulness"), -1)
        >= max(1, levels.get(baseline.get("usefulness"), -1))
        and len(dimensions) == 5
        and "loss" not in dimensions.values()
        and result.get("style", {}).get("outcome") in {"tie", "marginal_win", "substantial_win"}
        and not result.get("candidate_reading", {}).get("material_misunderstandings")
        and not warnings
        and not added
    )
    clean = bool(residual.get("valid") and residual.get("remaining_defects") == {})
    result.update(
        absolute_audit=residual,
        fidelity_quality_pass=preserved,
        zero_residuals=clean,
        accepted=preserved and clean,
    )
    return result


async def campaign(path, number, output_dir, resume_dir):
    view = inspect_project(path)
    matches = [row for row in papers.list_papers(path) if row.get("paper_version") == number]
    if len(matches) != 1:
        raise ProjectError(f"Expected exactly one published Paper {number}.")
    source = paper_rewind.source_checkpoint(path, matches[0]["paper_id"], view.project.id)
    original = source["draft"].model_dump(mode="json")
    package = source["snapshot"]
    data = next((s["data"] for s in package["sources"] if s["kind"] == "project"), {})
    commission = {
        k: data.get(k)
        for k in (
            "title",
            "problem",
            "desired_outcomes",
            "investigation_type",
            "paper_requirements",
        )
    }
    memory_guard.require_capacity()
    binding = await auth_context()
    config = await configuration(view=view, context=binding)
    if not config["available"]:
        raise ProjectError(config["message"])
    reference = reading_text(original)
    attachments = attachment_context(original)
    author_packet = {
        "commission": commission,
        "original": editable(original),
        "protected_context": attachments,
    }
    protocol_sha = digest(
        {
            "version": VERSION,
            "author": AUTHOR,
            "review": REVIEW,
            "author_schema": papers._paper_response_schema(Revision),
            "review_schema": papers._paper_response_schema(TransferReview),
        }
    )
    identity = {
        "experiment": NAME,
        "protocol_sha256": protocol_sha,
        "original_sha256": digest(original),
        "model": config["model"],
        "thinking": config["reasoning_effort"],
        "paper_number": number,
        "project_id": view.project.id,
    }
    resume = Path(resume_dir).expanduser().resolve() if resume_dir else None
    if resume:
        saved = json.loads((resume / "metadata.json").read_text(encoding="utf-8"))
        if any(saved.get(k) != v for k, v in identity.items()):
            raise ProjectError("Resume directory does not match the frozen transfer trial.")
    # Check the actual author payload before any provider call.
    papers._provider_input_text(author_packet, "sigma_editorial_campaign_judge", INPUT_BYTES)
    directory = _output_directory(path, number, output_dir)
    runner = Campaign(directory, path, view.project.id, binding, config, 1, resume)
    metadata = {
        **identity,
        "git_commit": _git_revision(),
        "commission": commission,
        "status": "started",
        "planned_calls_max": 3,
        "original_diagnostics": markers(reference),
        "scope": "Narrative and layout headings; attachment content and claim records unchanged.",
    }
    _write_json(directory / "metadata.json", metadata)
    _write_json(directory / "original.json", original)
    (directory / "original.md").write_text(reference + "\n", encoding="utf-8")
    result = {"status": "unavailable", "accepted": False}
    heartbeat = asyncio.create_task(runner.heartbeat())
    try:
        response = await runner.call(
            "author",
            AUTHOR,
            author_packet,
            Revision,
            max_input_bytes=INPUT_BYTES,
        )
        if isinstance(response, Revision):
            candidate = project(original, response)
            checked = papers.PaperDraft.model_validate(candidate)
            if checked.model_dump(mode="json") != candidate:
                raise ProjectError("Noncanonical projection.")
            before = papers._validate(papers.PaperDraft.model_validate(original), package)
            warnings = sorted(set(papers._validate(checked, package)) - set(before))
            revised = reading_text(candidate)
            added = sorted(citation_set(revised) - citation_set(reference))
            _write_json(directory / "revised.json", candidate)
            (directory / "revised.md").write_text(revised + "\n", encoding="utf-8")
            if warnings or added:
                result.update(
                    status="structural_failure", new_warnings=warnings, added_citations=added
                )
            else:
                reviews = []
                for i, seed in enumerate((10173, 28191), 1):
                    packet, key = blind_packet(reference, revised, commission, attachments, seed)
                    _write_json(directory / f"blind-key-{i}.json", key)
                    review = await runner.call(
                        f"review-{i}",
                        REVIEW,
                        packet,
                        TransferReview,
                        max_input_bytes=INPUT_BYTES,
                    )
                    judged = evaluate(review, key, packet, added, warnings)
                    reviews.append(judged)
                    _write_json(directory / f"review-{i}.json", judged)
                accepted = all(row.get("accepted") for row in reviews)
                result.update(
                    status="accepted"
                    if accepted
                    else (
                        "not_advanced"
                        if all(
                            row.get("calibrated") and row.get("absolute_audit", {}).get("valid")
                            for row in reviews
                        )
                        else "unavailable"
                    ),
                    accepted=accepted,
                    reviews=reviews,
                    candidate_sha256=digest(candidate),
                    diagnostics=markers(revised),
                    new_validation_warnings=warnings,
                    added_citations=added,
                )
                if accepted:
                    _write_json(directory / "accepted.json", candidate)
    except (ProjectError, ValueError) as exc:
        result.update(status="structural_failure", accepted=False, diagnostic=str(exc))
        runner.log(f"STRUCTURAL FAILURE: {exc}")
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
    usage = {
        field: sum(r.get("usage", {}).get(field, 0) or 0 for r in runner.receipts.values())
        for field in ("input_tokens", "output_tokens", "estimated_cost_usd")
    }
    metadata.update(
        status=result["status"],
        elapsed_seconds=round(monotonic() - runner.started, 2),
        usage=usage,
        new_calls=sum(r["status"] != "reused" for r in runner.receipts.values()),
        reused_calls=sum(r["status"] == "reused" for r in runner.receipts.values()),
    )
    _write_json(directory / "metadata.json", metadata)
    _write_json(directory / "metrics.json", result)
    report = directory / "review.md"
    report.write_text(
        "# Frozen transfer benchmark\n\n"
        + _json(metadata)
        + "\n\n"
        + _json(result)
        + "\n\n## Original\n\n"
        + reference
        + (
            "\n\n## Candidate\n\n" + (directory / "revised.md").read_text()
            if (directory / "revised.md").exists()
            else ""
        ),
        encoding="utf-8",
    )
    runner.log(f"FINAL transfer={result['status']} {usage}")
    return report, int(result["status"] in {"structural_failure", "unavailable"})


def run(path, number, output_dir, prior_dir, resume_dir):
    from sigma.local_config import load_local_config

    try:
        if prior_dir:
            raise ProjectError("Frozen transfer trials cannot consume earlier campaign results.")
        load_local_config()
        report, code = asyncio.run(campaign(path, number, output_dir, resume_dir))
        print(report)
        return code
    except KeyboardInterrupt:
        return 130
    except (ProjectError, OSError, RuntimeError, ValueError) as exc:
        print(f"sigma revise_paper: {exc}", file=sys.stderr)
        return 2
