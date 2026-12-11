"""Read-only Markdown conversion for the saved paper preview.

Uses the selected user Model/Thinking and the shared formatting instructions.
Does not change the paper, PDF, TeX, or checkpoint accounting.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from sigma import paper_inference, papers
from sigma.openai_connection import auth_context
from sigma.projects import ProjectError, _stage, inspect_project
from sigma.proposals import configuration
from sigma.text_conversion import INSTRUCTIONS


def _body_without_front_matter(source: str, title: str, abstract: str) -> str:
    """The saved title and abstract render verbatim outside AI Markdown.

    Excluding them from model conversion prevents a flaky formatter from
    silently omitting or rewriting either piece of paper front matter.
    """
    prefix = f"{title}\n\nAbstract\n{abstract}\n"
    if not source.startswith(prefix):
        raise ProjectError("Saved paper front matter is inconsistent with the paper text.")
    body = source[len(prefix) :].lstrip("\n")
    if not body.strip():
        raise ProjectError("Saved paper body is empty.")
    return body


class PaperPreviewMarkdown(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: str


def _source(path: str, paper_id: str, project_id: str) -> tuple[dict[str, Any], str]:
    view = inspect_project(path)
    if view.project.id != project_id:
        raise ProjectError("Project identity changed; reopen and retry.")
    record = papers.get_paper(path, paper_id, include_tex=False)
    draft = record["draft"]
    text = _body_without_front_matter(
        papers.paper_text(path, paper_id), draft["title"], draft["abstract"]
    )
    if len(text.encode("utf-8")) > 24000:
        raise ProjectError("Paper preview is too long for one Markdown conversion.")
    return record, text


def _intent_path(identity: paper_inference.PaperAuxiliaryIdentity) -> Path:
    return (
        papers._paper_dir(identity.path) / f".{papers._paper_id(identity.paper_id)}.preview-attempt"
    )


def _intent_value(
    identity: paper_inference.PaperAuxiliaryIdentity, record: Mapping[str, Any]
) -> dict[str, Any]:
    # These are exactly the immutable inputs to papers.paper_text. Hash
    # without reentering project authorization while the claim fence is held.
    content = json.dumps(
        [record["draft"], record.get("generation", {}).get("writing_sources", [])],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode()
    return {
        "version": 1,
        "project_id": identity.project_id,
        "paper_id": identity.paper_id,
        "pdf_sha256": identity.pdf_sha256,
        "source_sha256": hashlib.sha256(content).hexdigest(),
        "operation_id": identity.operation_id,
        "status": "started",
    }


@contextmanager
def _lease(path: str, paper_id: str) -> Iterator[None]:
    file = papers._paper_dir(path) / f".{papers._paper_id(paper_id)}.preview.lock"
    descriptor = os.open(file, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ProjectError("Paper preview lock is unsafe.")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ProjectError("Another paper preview is active.") from None
        try:
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def require_auxiliary_intent(identity: paper_inference.PaperAuxiliaryIdentity) -> None:
    if identity.kind != "preview":
        raise ProjectError("Paper preview operation changed.")
    record = papers._read_one(identity.path, identity.paper_id)
    if (
        record.get("project_id") != identity.project_id
        or record.get("pdf_sha256") != identity.pdf_sha256
        or not papers._valid_pdf_file(identity.path, record)
    ):
        raise ProjectError("Paper preview source changed.")
    file = _intent_path(identity)
    try:
        descriptor = os.open(file, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
                or info.st_size > 2048
            ):
                raise ValueError("unsafe preview intent")
            value = json.loads(os.read(descriptor, 2049))
        finally:
            os.close(descriptor)
    except (OSError, ValueError) as exc:
        raise ProjectError("Paper preview intent is unavailable.") from exc
    if value != _intent_value(identity, record):
        raise ProjectError("Paper preview intent changed.")


def _sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_intent(
    identity: paper_inference.PaperAuxiliaryIdentity, record: Mapping[str, Any]
) -> None:
    file = _intent_path(identity)
    if file.exists() or file.is_symlink():
        raise ProjectError("A previous preview may have been billed; retry is not automatic.")
    staged = _stage(file.parent, json.dumps(_intent_value(identity, record)).encode())
    try:
        os.link(staged, file, follow_symlinks=False)
        _sync_directory(file.parent)
    finally:
        staged.unlink(missing_ok=True)


def _clear_intent(identity: paper_inference.PaperAuxiliaryIdentity) -> None:
    require_auxiliary_intent(identity)
    file = _intent_path(identity)
    file.unlink()
    _sync_directory(file.parent)


async def _format(
    path: str, project_id: str, text: str, auth: Mapping[str, Any], config: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    if not config["available"]:
        raise ProjectError(config["message"])
    usage: dict[str, Any] = {}
    result, _ = await papers._provider_structured(
        {"source_format": "plain", "target_format": "markdown", "text": text},
        auth,
        config,
        instructions=INSTRUCTIONS
        + " Convert only the provided paper body into readable Markdown, including all "
        "headings and paragraphs. The UI renders the exact saved title and abstract "
        "separately. Preserve all supplied content and mathematics without summarizing.",
        schema_name="sigma_paper_preview_markdown",
        response_model=PaperPreviewMarkdown,
        max_input_bytes=32000,
        max_output_tokens=14000,
        project_id=project_id,
        project_path_value=path,
        usage_sink=usage,
    )
    markdown = cast(PaperPreviewMarkdown, result).body
    if not markdown.strip() or len(markdown) < max(1, len(text.strip()) // 5):
        raise ProjectError(
            "Paper formatting appears incomplete; the original preview is unchanged."
        )
    return markdown, usage


async def format_paper_preview(
    path: str,
    paper_id: str,
    expected_project_id: str,
    *,
    expected_binding: str | None = None,
    auxiliary: paper_inference.PaperAuxiliaryAdmission | None = None,
) -> str:
    record, text = _source(path, paper_id, expected_project_id)
    if auxiliary is None:
        if paper_inference.has_admitted_route():
            raise ProjectError("Paper preview requires its own funded auxiliary authority.")
        auth = await auth_context()
        config = await configuration(view=inspect_project(path), context=auth)
        markdown, _ = await _format(path, expected_project_id, text, auth, config)
        return markdown
    if expected_binding is None:
        raise ProjectError("Registered paper preview binding unavailable.")
    admitted_auth, config = await auxiliary.preflight(expected_project_id, path, expected_binding)
    sha = record.get("pdf_sha256")
    if not isinstance(sha, str) or not record.get("pdf_available"):
        raise ProjectError("A valid saved paper PDF is required.")
    with _lease(path, paper_id):
        latest, current_text = _source(path, paper_id, expected_project_id)
        if latest["pdf_sha256"] != sha or current_text != text:
            raise ProjectError("Paper preview source changed.")
        identity = paper_inference.PaperAuxiliaryIdentity(
            "preview", expected_project_id, path, paper_id, sha, uuid4().hex
        )
        _write_intent(identity, latest)
        with paper_inference.observe_dispatch_boundary() as boundary:
            try:
                async with auxiliary.scope(identity, expected_binding):
                    markdown, usage = await _format(
                        path, expected_project_id, text, admitted_auth, config
                    )
                    # The adapter's successful result is not proof of settled
                    # liability. Require an independently verified durable
                    # receipt before permitting another conversion.
                    paper_inference.require_settled_preview(identity, usage)
            except BaseException:
                if not boundary.entered:
                    _clear_intent(identity)
                raise
        _clear_intent(identity)
        return markdown
