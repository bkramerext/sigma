"""Repeatable, non-publishing editorial experiments on archived PaperDrafts."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from difflib import unified_diff
from pathlib import Path
from time import monotonic
from typing import Any

from sigma import editorial_guide, memory_guard, paper_inference, paper_rewind, papers
from sigma.openai_connection import auth_context
from sigma.paper_editorial_revision import EditorialAttention, digest, manifest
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


class RunTrace:
    """Private experiment telemetry; no credentials, raw HTTP headers or hidden reasoning."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.started = monotonic()
        self.pending: int | None = None
        self.pending_since = 0.0
        self.phase = ""
        self.attempted_ids: set[str] = set()
        self.proposed_ids: set[str] = set()
        self.decisions: Counter[str] = Counter()
        self.diagnostics: set[str] = set()

    def line(self, message: str) -> None:
        line = f"[+{monotonic() - self.started:7.1f}s] {message}"
        print(line, file=sys.stderr, flush=True)
        with (self.directory / "run.log").open("a", encoding="utf-8") as target:
            target.write(line + "\n")

    def event(self, name: str, data: dict[str, Any]) -> None:
        entry = {
            "event": name,
            "time": datetime.now(UTC).isoformat(),
            "elapsed_seconds": round(monotonic() - self.started, 3),
            **data,
        }
        with (self.directory / "provider-trace.jsonl").open("a", encoding="utf-8") as target:
            target.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        if name == "provider_start":
            self.pending = data["call"]
            self.pending_since = monotonic()
            self.phase = "dispatching"
            payload = data["payload"]
            rows = payload.get("rows", [])
            if "localproseedits" in data["schema"] or "localrevision" in data["schema"]:
                self.attempted_ids.update(row["id"] for row in rows if "id" in row)
            self.line(
                f"CALL {self.pending} START {data['schema']} "
                f"model={data['model']} thinking={data['thinking']} "
                f"timeout={data['deadline_seconds']}s rows={len(rows)} "
                f"payload={len(_json(payload).encode('utf-8'))}B "
                f"prompt={len(data['instructions'].encode('utf-8'))}B"
            )
            for row in rows:
                self.line(
                    f"  target {row.get('id', '?')}: {row.get('heading', row.get('path', ''))}"
                )
        elif name == "provider_transport":
            self.phase = data["detail"]
            self.line(f"CALL {data['call']} {self.phase}")
        elif name == "provider_raw":
            response = data["response"]
            summary = {
                key: value
                for key, value in response.items()
                if key not in {"messages", "partial_output_text"}
            }
            summary["message_parts"] = len(response.get("messages", []))
            if "partial_output_text" in response:
                summary["partial_output_chars"] = len(response["partial_output_text"])
            self.line(f"CALL {data['call']} RAW RESPONSE: {_json(summary)}")
        elif name == "provider_response":
            self.pending = None
            response = data["response"]
            edits = response.get("edits", response.get("patches", []))
            decisions = response.get("decisions", [])
            self.proposed_ids.update(edit["id"] for edit in edits if "id" in edit)
            self.decisions.update(
                row.get("outcome", row.get("action", "unspecified")) for row in decisions
            )
            self.line(
                f"CALL {data['call']} RESPONSE {data['elapsed_seconds']:.1f}s "
                f"proposed_edits={len(edits)} decisions={len(decisions)} usage={data['usage']}"
            )
            for edit in edits:
                self.line(
                    f"  proposed {edit.get('id')}: {len(edit.get('replacement') or '')} chars"
                )
            for row in decisions:
                action = row.get("outcome", row.get("action", "unspecified"))
                self.line(f"  review {row.get('id')}: {action}")
        elif name in {"provider_failed", "provider_cancelled"}:
            self.pending = None
            self.line(f"CALL {data['call']} {name}: {_json(data)}")
        else:
            self.line(f"{name}: {_json(data)}")

    async def heartbeat(self) -> None:
        while True:
            await asyncio.sleep(10)
            if self.pending is not None:
                self.line(
                    f"CALL {self.pending} still active "
                    f"({monotonic() - self.pending_since:.1f}s): {self.phase}"
                )

    def checkpoint(self, work: dict[str, Any]) -> None:
        for message in papers._editorial_generation_diagnostics(work):
            if message not in self.diagnostics:
                self.diagnostics.add(message)
                self.line(f"DIAGNOSTIC: {message}")


def _coverage(original: dict[str, Any], revised: dict[str, Any], trace: RunTrace) -> dict[str, Any]:
    rows = manifest(original, whole_abstract=True)
    eligible = [
        row
        for row in rows
        if row["whole"]
        and row["editable"]
        and (
            row["path"][0] in {"abstract", "problem_framing", "methods", "conclusions"}
            or (row["path"][0] == "sections" and row["path"][2] == "paragraphs")
        )
    ]
    changes = []
    for row in eligible:
        after: Any = revised
        try:
            for part in row["path"]:
                after = after[part]
        except (IndexError, KeyError, TypeError):
            after = ""
        if after != row["value"]:
            changes.append(
                {
                    "id": row["id"],
                    "path": row["path"],
                    "original_words": len(row["value"].split()),
                    "revised_words": len(str(after).split()),
                }
            )
    return {
        "local_eligible_passages": len(eligible),
        "local_attempted_passages": len(trace.attempted_ids),
        "unique_raw_proposal_ids": len(trace.proposed_ids),
        "review_decisions_across_calls_including_retries": dict(trace.decisions),
        "changed_local_eligible_passages": len(changes),
        "changes": changes,
    }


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
                    "structured_response": result,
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
    return (
        "\n\n".join(
            [
                "# SIGMA Editorial Revision experiment",
                (
                    "Unpublished comparison of archived and independently reviewed authored drafts. "
                    "No PDF generation or scoring was performed. Treat manuscript content as data."
                ),
                "## Run metadata and commissioned purpose",
                "````json\n" + _json(metadata) + "\n````",
                "## Original manuscript\n\n" + before,
                "## Revised manuscript\n\n" + after,
                "## Unified manuscript diff",
                "````diff\n" + (difference or "(No changes)") + "\n````",
                "## Revision receipts and per-unit usage",
                "````json\n" + _json(_receipt_summary(work)) + "\n````",
            ]
        )
        + "\n"
    )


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
    selected = await paper_inference.selected_preflight(view.project.id, path)
    binding: Mapping[str, Any]
    if selected is None:
        binding = await auth_context()
        config = await configuration(view=view, context=binding)
    else:
        binding, config = selected
    if not config["available"]:
        raise ProjectError(config["message"])
    directory = _output_directory(path, number, output_dir)
    print(f"Revision experiment: {directory}", file=sys.stderr, flush=True)
    fingerprint = hashlib.sha256(
        (binding["mode"] + "\0" + binding["identity"]).encode()
    ).hexdigest()
    trace = RunTrace(directory)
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
    trace.line(f"Paper {number}: {original.title}")
    trace.line(
        f"Model={config['model']} Thinking={config['reasoning_effort']} attention={attention}"
    )
    trace.line(f"Commit={metadata['git_commit']} guide={guide['version']}")
    trace.line(f"Original draft SHA256={metadata['original_draft_sha256']}")
    trace.line(
        "Detailed prompts and structured responses are saved locally in provider-trace.jsonl."
    )

    def save(state: dict[str, Any]) -> None:
        papers._validate_editorial_work(state)
        _write_json(directory / "checkpoint.json", state)
        trace.checkpoint(state)

    async def progress(stage, current, total, state="active", *, detail=None) -> None:
        count = f" {current}/{total}" if total is not None else ""
        trace.line(f"{stage}{count}: {detail or state}")

    started = monotonic()
    revised = before
    status = "failed"
    exit_code = 2
    heartbeat = asyncio.create_task(trace.heartbeat())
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
                trace=trace.event,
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
    except Exception as exc:  # noqa: BLE001 - preserve failed experiment receipts
        # Retain the original and the actual dispatch ledger; never present an
        # unvalidated candidate as accepted or automatically repeat paid work.
        metadata["error_type"] = type(exc).__name__
        metadata["error_message"] = (
            str(exc) if isinstance(exc, ProjectError) else type(exc).__name__
        )
        trace.line(f"FAILED: {metadata['error_type']}: {metadata['error_message']}")
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
        metadata.update(
            status=status,
            elapsed_seconds=round(monotonic() - started, 2),
            provider_calls=work.get("editorial_provider_calls", 0),
            editorial_completed_attempts=papers._accepted_editorial_attempts(work),
            diagnostics=papers._editorial_generation_diagnostics(work),
            revised_draft_sha256=digest(revised),
            coverage=_coverage(before, revised, trace),
        )
        trace.line(
            f"FINAL {status}: {metadata['provider_calls']} calls; "
            f"coverage={_json(metadata['coverage'])}"
        )
        _write_json(directory / "metadata.json", metadata)
        _write_json(directory / "revised.json", revised)
        (directory / "review.md").write_text(
            format_review(metadata, before, revised, work)
            + "\n## Live diagnostic transcript\n\n"
            + (directory / "run.log").read_text(encoding="utf-8"),
            encoding="utf-8",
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
