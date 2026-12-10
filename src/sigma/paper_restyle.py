"""Provider-free publication styling. Accepted manuscript and source remain immutable."""

from __future__ import annotations

import asyncio
import hashlib
import time
from copy import deepcopy
from typing import Any

from sigma import paper_publication_template, paper_rewind, papers, project_collaboration
from sigma.projects import ProjectError, project_path, project_write_lock
from sigma.publication_styles import PublicationStyle


def _fence_reservation(path: str, request_id: str, *, published: bool = False) -> None:
    """Validate and finalize under the enclosing project's SQLite write transaction."""
    number = papers._paper_run_number.get()
    if number is None:
        return
    if papers._paper_run_id.get() != request_id:
        raise ProjectError("Restyle publication identity changed.")
    canonical_path = str(project_path(path))
    with project_collaboration.write_guard(canonical_path, advance_revision=False) as db:
        if db is None:
            raise ProjectError("Restyle reservation is unavailable.")
        row = db.execute(
            """SELECT number, creator_email, model, status, artifact_id
               FROM shared_run_reservations WHERE path=? AND kind='paper' AND run_id=?""",
            (canonical_path, request_id),
        ).fetchone()
        if (
            row is None
            or row["number"] != number
            or row["model"] != "deterministic-render"
            or row["status"] == "discarded"
            or row["artifact_id"] not in (None, request_id)
        ):
            raise ProjectError("Restyle reservation changed or was discarded.")
        if published:
            db.execute(
                """INSERT OR IGNORE INTO shared_artifact_authors
                   (path,kind,artifact_id,email,updated_at) VALUES (?,'paper',?,?,?)""",
                (canonical_path, request_id, row["creator_email"], time.time()),
            )
            db.execute(
                """UPDATE shared_run_reservations SET artifact_id=?,status='complete'
                   WHERE path=? AND kind='paper' AND run_id=?""",
                (request_id, canonical_path, request_id),
            )


async def compile_style(
    canonical: str, style: PublicationStyle
) -> tuple[str, bytes, dict[str, Any]]:
    """Compile the exact styled source; do not retry by removing manuscript content."""
    try:
        tex = paper_publication_template.render_tex(canonical, style)
    except ValueError as exc:
        raise ProjectError(str(exc)) from exc
    diagnostics: list[str] = []
    try:
        pdf = await asyncio.to_thread(
            papers._compile_pdf,
            tex,
            max_source_bytes=50_000_000,
            timeout_seconds=300,
            max_pdf_bytes=80_000_000,
            diagnostics=diagnostics,
        )
    except RuntimeError as exc:
        hint = papers._paper_pdf_compiler_hint(diagnostics, exc)
        if hint and hint.startswith("missing TeX font"):
            hint += (
                "; run ./sigma setup on macOS or install fonts-noto-core and fonts-lato on Linux"
            )
        detail = f" ({hint})" if hint else ""
        raise ProjectError(
            f"Publication style could not be compiled{detail}. "
            "The accepted source remains unchanged."
        ) from exc
    if not pdf.startswith(b"%PDF-"):
        raise ProjectError("Publication style produced an invalid PDF.")
    pages, pdf_warnings = await asyncio.to_thread(papers._pdf_text_bounds_diagnostics, pdf)
    warnings = list(
        dict.fromkeys([*papers._publication_layout_warnings(diagnostics), *pdf_warnings])
    )
    # Missing glyphs are content loss even if the engine exits successfully.
    missing = [line for line in diagnostics if "missing character" in line.casefold()]
    if pages < 1 or warnings or missing:
        raise ProjectError(
            "Publication style has unresolved PDF layout or glyph warnings. "
            "The accepted source remains unchanged."
        )
    return tex, pdf, {"page_count": pages, "compiler_diagnostics": diagnostics[:100]}


def record_styled_layout(generation: dict[str, Any], diagnostics: dict[str, Any]) -> None:
    """Separate final styled-PDF checks from canonical authoring history."""
    previous = {
        key: generation.pop(key)
        for key in ("layout_status", "layout_warnings", "pdf_check_passes", "pdf_check_final_pass")
        if key in generation
    }
    generation.setdefault("canonical_layout", previous)
    generation["layout_status"] = "no_severe_box_warnings_reported"
    generation["layout_warnings"] = []
    generation["publication_style_diagnostics"] = diagnostics


async def create(
    path: str,
    paper_id: str,
    project_id: str,
    source_pdf_sha256: str,
    snapshot_sha256: str,
    style: PublicationStyle,
    request_id: str,
) -> dict[str, Any]:
    """Create a distinct PDF from verified archived TeX without any inference."""
    papers._paper_id(request_id)
    if request_id == paper_id:
        raise ProjectError("A restyle must have a new publication identity.")
    async with papers._paper_operation(path, generating=False):
        if papers._load_work(path) is not None or papers._read_queue_status(path) is not None:
            raise ProjectError("Resolve unfinished work before restyling this publication.")
        source = paper_rewind.source_checkpoint(path, paper_id, project_id)
        original = papers.get_paper(path, paper_id)
        if (
            original["pdf_sha256"] != source_pdf_sha256
            or original["snapshot_sha256"] != snapshot_sha256
            or original["draft"] != source["paper"]["draft"]
        ):
            raise ProjectError("Published Paper changed; reopen before restyling.")
        previous_style = source["generation"].get("publication_style", "academic")
        if previous_style == style:
            raise ProjectError("This Paper already uses the selected publication style.")
        archived_tex = original.get("tex_source")
        if not isinstance(archived_tex, str):
            raise ProjectError("This Paper has no archived TeX source to restyle.")
        if hashlib.sha256(archived_tex.encode()).hexdigest() != original.get("tex_sha256"):
            raise ProjectError("Archived TeX does not match its published checksum.")
        try:
            canonical = paper_publication_template.canonical_tex(archived_tex, previous_style)
        except ValueError as exc:
            raise ProjectError(str(exc)) from exc
        canonical_digest = hashlib.sha256(canonical.encode()).hexdigest()
        saved_canonical = source["generation"].get("canonical_tex_sha256", canonical_digest)
        if saved_canonical != canonical_digest:
            raise ProjectError("Archived canonical TeX does not match its publication receipt.")
        key = paper_publication_template.render_key(canonical, style)
        origin = {
            "paper_id": paper_id,
            "pdf_sha256": source_pdf_sha256,
            "source_style": previous_style,
            "canonical_tex_sha256": canonical_digest,
            "manuscript_sha256": hashlib.sha256(papers._json(original["draft"])).hexdigest(),
            "provider_calls_attempted": 0,
        }
        # Idempotent request replay never retypesets or creates another paper.
        if any(item["paper_id"] == request_id for item in papers.list_papers(path)):
            prior = papers.get_paper(path, request_id)
            revision = prior["generation"].get(
                "publication_template_revision", paper_publication_template.REPORT_TEMPLATE_REVISION
            )
            if style == "report" and revision not in (
                1,
                paper_publication_template.REPORT_TEMPLATE_REVISION,
            ):
                raise ProjectError("Restyle request has an unknown publication template revision.")
            prior_key = paper_publication_template.render_key(canonical, style, revision=revision)
            if (
                prior["generation"].get("restyle_origin") != origin
                or prior["generation"].get("publication_render_key") != prior_key
                or prior["draft"] != original["draft"]
                or prior["generation"].get("publication_style") != style
                or prior.get("tex_source")
                != paper_publication_template.render_tex(canonical, style, revision=revision)
            ):
                raise ProjectError("Restyle request identity was reused for different work.")
            if hashlib.sha256(papers.get_pdf(path, request_id)).hexdigest() != prior["pdf_sha256"]:
                raise ProjectError("Restyled PDF checksum changed.")
            with project_write_lock(path):
                _fence_reservation(path, request_id, published=True)
            return {"paper_id": request_id, "created": False, "generation": prior["generation"]}

        tex, pdf, diagnostics = await compile_style(canonical, style)
        # Copy immutable research/editorial provenance, not PDF-specific score
        # or interpretation caches. The prior assessment remains in its source.
        record = deepcopy(original)
        for field in (
            "score",
            "score_status",
            "eli5",
            "pdf_available",
            "pdf_sha256",
            "pdf_size_bytes",
        ):
            record.pop(field, None)
        record.update(
            paper_id=request_id,
            paper_version=None,
            created_at=papers._now(),
            created_by=papers._paper_original_creator(path),
            tex_source=tex,
        )
        generation = record["generation"]
        record_styled_layout(generation, diagnostics)
        generation.update(
            publication_style=style,
            publication_template_revision=(
                paper_publication_template.REPORT_TEMPLATE_REVISION if style == "report" else 0
            ),
            publication_render_key=key,
            canonical_tex_sha256=canonical_digest,
            publication_style_diagnostics=diagnostics,
            restyle_origin=origin,
            progress_run_id=papers._paper_run_id.get() or request_id,
            automatically_score_paper=False,
            layout_status="no_severe_box_warnings_reported",
            layout_warnings=[],
            generation_elapsed_seconds=0,
        )
        generation["optional_stages"] = {
            **generation.get("optional_stages", {}),
            "scoring": "skipped",
        }
        # Historical proofread and generation counters describe authorship,
        # not this local render. Never replace their original source hashes.
        with project_write_lock(path):
            _fence_reservation(path, request_id)
            current = paper_rewind.source_checkpoint(path, paper_id, project_id)
            if (
                current["paper"]["pdf_sha256"] != source_pdf_sha256
                or current["paper"]["snapshot_sha256"] != snapshot_sha256
                or current["paper"]["draft"] != original["draft"]
                or papers.get_paper(path, paper_id).get("tex_source") != archived_tex
            ):
                raise ProjectError("Published Paper changed during restyling.")
            papers._save(path, record, pdf)
            _fence_reservation(path, request_id, published=True)
        return {"paper_id": request_id, "created": True, "generation": generation}
