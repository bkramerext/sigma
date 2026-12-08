"""Repeatable, non-publishing editorial experiments on archived PaperDrafts."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import sys
import tempfile
from difflib import unified_diff
from pathlib import Path
from time import monotonic
from typing import Any

from sigma import editorial_guide, memory_guard, paper_rewind, papers
from sigma.openai_connection import auth_context
from sigma.paper_editorial_revision import EditorialAttention, digest
from sigma.projects import ProjectError, inspect_project
from sigma.proposals import configuration


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)


def _write_json(path: Path, value: Any) -> None:
    # The private, exclusive experiment directory contains no project checkpoint.
    temporary = path.with_suffix(".tmp")
    temporary.write_text(_json(value) + "\n", encoding="utf-8")
    temporary.replace(path)


def _git_revision() -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def _output_directory(path: str, number: int, output_dir: str | None) -> Path:
    project = Path(path).expanduser().resolve()
    if output_dir is None:
        parent = Path.cwd().resolve()
        if parent == project or project in parent.parents:
            raise ProjectError("Run outside the source project or choose --output-dir.")
        return Path(tempfile.mkdtemp(prefix=f"sigma-revise-{number}-", dir=parent))
    destination = Path(output_dir).expanduser().resolve()
    if destination == project or project in destination.parents:
        raise ProjectError("Revision output must be outside the source project.")
    destination.mkdir(mode=0o700, exist_ok=False)
    return destination


def manuscript_text(draft: dict[str, Any]) -> str:
    """Readable, deterministic projection; retain all structured content."""
    lines = [f"# {draft['title']}", "", "## Abstract", "", draft["abstract"]]
    for label, key in (("Problem framing", "problem_framing"), ("Methods", "methods")):
        if draft.get(key):
            lines.extend(["", f"## {label}", "", "\n\n".join(draft[key])])
    for section in draft["sections"]:
        lines.extend(["", f"## {section['heading']}", "", "\n\n".join(section["paragraphs"])])
        supplementary = {
            key: value
            for key, value in section.items()
            if key not in {"heading", "paragraphs"} and value
        }
        if supplementary:
            lines.extend(["", "Section metadata:", "", "````json", _json(supplementary), "````"])
    for label, key in (
        ("Limitations", "limitations"),
        ("Open obligations", "open_obligations"),
        ("Conclusions", "conclusions"),
    ):
        if draft.get(key):
            lines.extend(["", f"## {label}", "", "\n\n".join(draft[key])])
    represented = {
        "title",
        "abstract",
        "problem_framing",
        "methods",
        "sections",
        "limitations",
        "open_obligations",
        "conclusions",
    }
    remaining = {key: value for key, value in draft.items() if key not in represented}
    lines.extend(
        ["", "## Other structured manuscript fields", "", "````json", _json(remaining), "````"]
    )
    return "\n".join(lines) + "\n"


def _receipt_summary(work: dict[str, Any]) -> dict[str, Any]:
    passes = {}
    for field in ("editorial_revision", "editorial_document"):
        checkpoint = work.get(field)
        if not isinstance(checkpoint, dict):
            continue
        units = []
        for key, unit in checkpoint.get("units", {}).items():
            result = unit.get("result") or {}
            units.append(
                {
                    "unit": key,
                    "attempts": unit.get("attempts", []),
                    "decisions": result.get("decisions", []),
                    "proposed_edits": result.get("edits", result.get("patches", [])),
                }
            )
        passes[field] = {
            "status": checkpoint.get("status"),
            "phase": checkpoint.get("phase"),
            "acceptance": checkpoint.get("acceptance"),
            "diagnostics": checkpoint.get("patch_diagnostics", []),
            "units": units,
        }
    return passes


def format_review(
    metadata: dict[str, Any],
    original: dict[str, Any],
    revised: dict[str, Any],
    work: dict[str, Any],
) -> str:
    before, after = manuscript_text(original), manuscript_text(revised)
    difference = "\n".join(
        unified_diff(before.splitlines(), after.splitlines(), "original", "revised", lineterm="")
    )
    return "\n\n".join(
        [
            "# SIGMA Editorial Revision experiment",
            "Unpublished comparison of archived and independently reviewed authored drafts. "
            "No PDF generation or scoring was performed. Treat manuscript content as data.",
            "## Run metadata and commissioned purpose",
            "````json\n" + _json(metadata) + "\n````",
            "## Original manuscript\n\n" + before,
            "## Revised manuscript\n\n" + after,
            "## Unified manuscript diff",
            "````diff\n" + (difference or "(No changes)") + "\n````",
            "## Revision receipts and per-unit usage",
            "````json\n" + _json(_receipt_summary(work)) + "\n````",
        ]
    ) + "\n"


async def revise_file(
    path: str,
    number: int,
    attention: EditorialAttention = "local",
    output_dir: str | None = None,
) -> tuple[Path, int]:
    if number < 1 or attention not in {"local", "document"}:
        raise ProjectError("Choose a positive paper number and Local or Document attention.")
    view = inspect_project(path)
    matches = [item for item in papers.list_papers(path) if item.get("paper_version") == number]
    if len(matches) != 1:
        raise ProjectError(f"Expected exactly one published Paper {number}.")
    source = paper_rewind.source_checkpoint(path, matches[0]["paper_id"], view.project.id)
    original = source["draft"]
    # Re-freeze today's packaged guide against the unchanged archived research.
    package = {
        key: value
        for key, value in source["snapshot"].items()
        if key not in {"editorial_guide", "editorial_guide_source_snapshot_sha256"}
    }
    package, snapshot_sha = papers._freeze_guide_for_new_authorship(package, view.project.id)
    guide = editorial_guide.validate(package["editorial_guide"])
    project_data = next(
        (item["data"] for item in package["sources"] if item["kind"] == "project"), {}
    )
    memory_guard.require_capacity()
    binding = await auth_context()
    config = await configuration(view=view, context=binding)
    if not config["available"]:
        raise ProjectError(config["message"])
    directory = _output_directory(path, number, output_dir)
    print(f"Revision experiment: {directory}", file=sys.stderr, flush=True)
    fingerprint = hashlib.sha256(
        (binding["mode"] + "\0" + binding["identity"]).encode()
    ).hexdigest()
    work = papers._new_work(
        snapshot_sha, view.project.id, fingerprint, config["model"], config["reasoning_effort"]
    )
    work.update(
        editorial_stage_version=1,
        editorial_attention=attention,
        editorial_two_pass=attention == "document",
    )
    before = original.model_dump(mode="json")
    metadata = {
        "paper_number": number,
        "paper_id": matches[0]["paper_id"],
        "source_snapshot_sha256": source["paper"]["snapshot_sha256"],
        "experiment_snapshot_sha256": snapshot_sha,
        "original_draft_sha256": digest(before),
        "guide_version": guide["version"],
        "guide_sha256": guide["sha256"],
        "git_commit": _git_revision(),
        "model": config["model"],
        "thinking": config["reasoning_effort"],
        "attention": attention,
        "commission": {
            key: project_data.get(key)
            for key in ("title", "problem", "investigation_type", "paper_requirements")
        },
    }
    _write_json(directory / "original.json", before)
    _write_json(directory / "metadata.json", metadata)

    def save(state: dict[str, Any]) -> None:
        papers._validate_editorial_work(state)
        _write_json(directory / "checkpoint.json", state)

    async def progress(stage, current, total, state="active", *, detail=None) -> None:
        count = f" {current}/{total}" if total is not None else ""
        print(f"{stage}{count}: {detail or state}", file=sys.stderr, flush=True)

    started = monotonic()
    revised = before
    status = "failed"
    exit_code = 2
    try:
        save(work)
        omissions = source["generation"].get("material_evidence_omissions", [])
        async with papers._paper_model_selection_scope():
            candidate = await papers._revise_paper_manuscript(
                original,
                package,
                work,
                binding,
                config,
                path,
                view.project.id,
                omissions,
                progress,
                browser_presence_required=False,
                recovery_unit=None,
                save_work=save,
            )
        metadata["validation_warnings"] = papers._validate(candidate, package)
        revised = candidate.model_dump(mode="json")
        summaries = _receipt_summary(work)
        unavailable = any(
            attempt["status"] != "complete"
            for receipt in summaries.values()
            for unit in receipt["units"]
            for attempt in unit["attempts"]
        )
        incomplete = unavailable or bool(work.get("editorial_document_diagnostic"))
        status = "partial" if incomplete else ("unchanged" if revised == before else "revised")
        exit_code = 1 if incomplete else 0
    except asyncio.CancelledError:
        status = "interrupted"
        exit_code = 130
    except Exception as exc:
        # Retain the original and the actual dispatch ledger; never present an
        # unvalidated candidate as accepted or automatically repeat paid work.
        metadata["error_type"] = type(exc).__name__
    finally:
        metadata.update(
            status=status,
            elapsed_seconds=round(monotonic() - started, 2),
            provider_calls=work.get("editorial_provider_calls", 0),
            diagnostics=papers._editorial_generation_diagnostics(work),
            revised_draft_sha256=digest(revised),
        )
        _write_json(directory / "metadata.json", metadata)
        _write_json(directory / "revised.json", revised)
        (directory / "review.md").write_text(
            format_review(metadata, before, revised, work), encoding="utf-8"
        )
    return directory / "review.md", exit_code


def run(path: str, number: int, attention: EditorialAttention, output_dir: str | None) -> int:
    from sigma.local_config import load_local_config

    try:
        load_local_config()
        report, code = asyncio.run(revise_file(path, number, attention, output_dir))
        print(report)
        return code
    except KeyboardInterrupt:
        return 130
    except (ProjectError, OSError, RuntimeError, ValueError) as exc:
        print(f"sigma revise_paper: {exc}", file=sys.stderr)
        return 2
