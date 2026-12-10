"""Provider-free publication styling. Accepted manuscript and source remain immutable."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import re
import time
from copy import deepcopy
from typing import Any

import pypdfium2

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


def _safe_layout_categories(
    pages: int, box_warnings: list[str], pdf_warnings: list[str], missing: list[str]
) -> list[str]:
    """Return only controlled categories, bounded counts and numeric locations.

    Compiler messages can contain TeX excerpts and PDFium overlap warnings
    include actual glyph pairs. Never copy either into logs or error metadata.
    """
    groups: dict[str, list[str]] = {}

    def add(category: str, location: str = "") -> None:
        groups.setdefault(category, []).append(location)

    if pages < 1:
        add("no PDF pages")
    for line in box_warnings:
        box = re.search(r"\b(Overfull|Underfull)\s+\\([hv])box\b", line, re.IGNORECASE)
        if box is None:
            add("unclassified TeX layout warning")
            continue
        kind = box.group(1).lower()
        axis = "horizontal" if box.group(2).lower() == "h" else "vertical"
        location = ""
        if kind == "overfull":
            amount = re.search(r"\(([0-9]{1,7}(?:\.[0-9]{1,6})?)pt too (?:wide|high)\)", line)
            if amount:
                location = f"{amount.group(1)} pt"
        else:
            badness = re.search(r"\bbadness\s+([0-9]{1,5})\b", line, re.IGNORECASE)
            if badness:
                location = f"badness {badness.group(1)}"
        add(f"{kind} {axis} box", location)

    geometry_categories = (
        ("Potential obscured text", "overlapping glyphs"),
        ("extends beyond horizontal page bounds", "horizontal page overflow"),
        ("extends beyond vertical page bounds", "vertical page overflow"),
        ("has no inspectable glyph bounds", "uninspectable glyph bounds"),
        ("Potential unrendered mathematical TeX", "possible printed math commands"),
        ("Rendered math inspection reached", "math inspection limit"),
        ("PDF geometry inspection reached", "geometry inspection limit"),
        ("Text overlap inspection reached", "overlap inspection limit"),
    )
    for line in pdf_warnings:
        category = next(
            (label for fragment, label in geometry_categories if fragment in line),
            "unclassified PDF inspection warning",
        )
        page = re.search(r"\bPDF page ([0-9]{1,7})\b", line)
        add(category, f"page {int(page.group(1))}" if page else "")
    for _ in missing:
        add("missing glyph")

    # Counts describe the warnings actually returned by the bounded inspections.
    # Only the first three distinct numeric locations per category are exposed.
    result: list[str] = []
    for category, locations in groups.items():
        examples = list(dict.fromkeys(value for value in locations if value))[:3]
        detail = f"; {', '.join(examples)}" if examples else ""
        result.append(f"{category} ({len(locations)}{detail})")
    return result


def _inspect_math_candidates(pdf: bytes, label: str) -> None:
    """Explicit local diagnostic only: no extracted prose or formula operands."""
    doc = pypdfium2.PdfDocument(pdf)
    count = 0
    inspected = 0
    try:
        for page_number in range(len(doc)):
            page = doc[page_number]
            try:
                textpage = page.get_textpage()
                try:
                    inspected += textpage.count_chars()
                    if inspected > papers.MAX_PDF_TEXT_BOXES:
                        print(f"{label}: text inspection limit reached")
                        return
                    text = textpage.get_text_range(errors="replace")
                    for match in papers._PDF_PRINTED_MATH.finditer(text):
                        if count >= 30:
                            print(f"{label}: candidate diagnostic limit reached")
                            return
                        count += 1
                        span = match.group()
                        if span.startswith("\\"):
                            command = re.match(r"\\([A-Za-z]+|[\[\]()])", span)
                            kind = f"backslash {command.group(1)}" if command else "backslash"
                        else:
                            kind = (
                                "dollar factorial"
                                if span.rstrip("$ ").endswith("!")
                                else "dollar operator"
                            )
                        offset = len(text[: match.start()].encode("utf-16-le")) // 2
                        fonts: list[str] = []
                        mapped_anchor = False
                        for i, char in enumerate(span):
                            index = pypdfium2.raw.FPDFText_GetCharIndexFromTextIndex(
                                textpage, offset
                            )
                            offset += len(char.encode("utf-16-le")) // 2
                            if index < 0:
                                fonts.append("unmapped")
                                continue
                            if i == 0:
                                mapped_anchor = textpage.get_text_range(index, 1) == char
                            obj = textpage.get_textobj(index)
                            font = "unknown"
                            if obj is not None:
                                try:
                                    name = obj.get_font().get_base_name()
                                except (RuntimeError, ValueError):
                                    name = ""
                                if re.fullmatch(r"[A-Za-z0-9+._-]{1,100}", name):
                                    font = name
                            fonts.append(font)
                        anchor = fonts[0] if fonts else "unknown"
                        exempt = bool(
                            re.search(
                                r"mono|courier|cmtt|lmtt|typewriter|math|cmsy|cmex|cmmi",
                                anchor,
                                re.IGNORECASE,
                            )
                        )
                        price_shape = span.startswith("$") and len(span) > 1 and span[1].isdigit()
                        closing_price_shape = (
                            span.startswith("$") and text[match.end() : match.end() + 1].isdigit()
                        )
                        print(
                            f"{label} page {page_number + 1}: {kind}; anchor={anchor}; "
                            f"mapped={mapped_anchor}; exempt={exempt}; "
                            f"span_fonts={','.join(dict.fromkeys(fonts))}; "
                            f"opening_dollar_before_digit={price_shape}; "
                            f"closing_dollar_before_digit={closing_price_shape}"
                        )
                finally:
                    textpage.close()
            finally:
                page.close()
    finally:
        doc.close()
    if not count:
        print(f"{label}: no printed-math candidates")


async def compile_style(
    canonical: str, style: PublicationStyle, *, inspect_math: bool = False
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
    if inspect_math:
        await asyncio.to_thread(_inspect_math_candidates, pdf, style.title())
    pages, pdf_warnings = await asyncio.to_thread(papers._pdf_text_bounds_diagnostics, pdf)
    box_warnings = papers._publication_layout_warnings(diagnostics)
    # Missing glyphs are content loss even if the engine exits successfully.
    missing = [line for line in diagnostics if "missing character" in line.casefold()]
    if pages < 1 or pdf_warnings or missing:
        categories = _safe_layout_categories(pages, box_warnings, pdf_warnings, missing)
        logging.getLogger("sigma.lifecycle").warning(
            "paper.publication_style_validation_failed style=%s pages=%d categories=%s",
            style,
            pages,
            "; ".join(categories),
        )
        detail = "; ".join(categories[:3])
        if len(categories) > 3:
            detail += f"; {len(categories) - 3} more categories"
        raise ProjectError(
            "Publication style has unresolved PDF layout or glyph warnings: "
            f"{detail}. The accepted source remains unchanged."
        )
    # Box warnings alone are reviewable, provided actual PDF geometry and glyph
    # checks passed. Preserve the complete styled TeX and explicit review state.
    return (
        tex,
        pdf,
        {
            "page_count": pages,
            "compiler_diagnostics": diagnostics[:100],
            "layout_warnings": _safe_layout_categories(pages, box_warnings, [], []),
        },
    )


def record_styled_layout(generation: dict[str, Any], diagnostics: dict[str, Any]) -> None:
    """Separate final styled-PDF checks from canonical authoring history."""
    previous = {
        key: generation.pop(key)
        for key in ("layout_status", "layout_warnings", "pdf_check_passes", "pdf_check_final_pass")
        if key in generation
    }
    generation.setdefault("canonical_layout", previous)
    warnings = diagnostics.get("layout_warnings", [])
    generation["layout_status"] = "needs_review" if warnings else "no_severe_box_warnings_reported"
    generation["layout_warnings"] = warnings
    if warnings:
        generation["publication_status"] = "needs_review"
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
                "publication_template_revision",
                paper_publication_template.REPORT_TEMPLATE_REVISION if style == "report" else 0,
            )
            if style == "report" and revision not in (
                1,
                2,
                3,
                paper_publication_template.REPORT_TEMPLATE_REVISION,
            ):
                raise ProjectError("Restyle request has an unknown publication template revision.")
            if style == "academic" and revision not in (
                0,
                paper_publication_template.ACADEMIC_REPAIR_REVISION,
            ):
                raise ProjectError("Restyle request has an unknown Academic repair revision.")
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
            publication_template_revision=paper_publication_template.template_revision(
                canonical, style
            ),
            publication_render_key=key,
            canonical_tex_sha256=canonical_digest,
            publication_style_diagnostics=diagnostics,
            restyle_origin=origin,
            progress_run_id=papers._paper_run_id.get() or request_id,
            automatically_score_paper=False,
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


async def diagnose_checkpoint(
    path: str, run_id: str, *, inspect_math: bool = False
) -> dict[str, Any]:
    """Compile a verified ready canonical checkpoint without publishing or AI."""
    with papers.paper_run_scope(run_id):
        work = papers._load_work(path)
        checkpoint = (work or {}).get("pdf_checkpoint")
        if not isinstance(checkpoint, dict) or checkpoint.get("ready") is not True:
            raise ProjectError("No ready canonical PDF checkpoint; do not restart earlier stages.")
        # Check the existing canonical PDF identity before using its saved TeX.
        canonical_pdf = papers._load_pdf_pass(path, checkpoint)
        if inspect_math:
            await asyncio.to_thread(_inspect_math_candidates, canonical_pdf, "Academic")
        _, _, receipt = await compile_style(checkpoint["tex"], "report", inspect_math=inspect_math)
        return {"page_count": receipt["page_count"]}


def _main() -> int:
    parser = argparse.ArgumentParser(
        description="Provider-free Report diagnostic from a stopped canonical PDF checkpoint."
    )
    parser.add_argument("project", help="Local project path")
    parser.add_argument("run_id", help="Exact stopped Paper run ID (32 lowercase hex digits)")
    parser.add_argument(
        "--inspect-math", action="store_true", help="Compare safe math candidate metadata locally"
    )
    args = parser.parse_args()
    try:
        receipt = asyncio.run(
            diagnose_checkpoint(args.project, args.run_id, inspect_math=args.inspect_math)
        )
    except ProjectError as exc:
        print(str(exc))
        return 1
    except ValueError:
        print("Checkpoint or run identity is invalid; no publication was created.")
        return 1
    print(f"Report validation passed: {receipt['page_count']} pages. No publication was created.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
