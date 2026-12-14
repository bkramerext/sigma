"""Versioned, research-aware editorial scoring of saved paper PDFs.

Scores are provisional evaluations of the rendered PDF, not peer review.
The overall score is always normalized to 100.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import logging
import os
import stat
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from time import monotonic
from typing import Any, TypedDict
from uuid import uuid4

import pypdfium2
from pydantic import BaseModel, ConfigDict, Field

from sigma import (
    login_activity,
    memory_guard,
    paper_acceptance,
    paper_inference,
    paper_writing_sources,
    publication_reference_compiler,
)
from sigma.projects import ProjectError, _stage, inspect_project, project_path

RUBRIC_ID = "sigma-paper-quality"
RUBRIC_VERSION = 4
LEGACY_RUBRIC_VERSION = 3
# Integer percentage weights avoid floating-point rounding of weighted totals.
# Displayed weights are WEIGHTS[key] / 100 and sum to exactly 1.00.
WEIGHTS = {
    "tex_correctness": 10,
    "readability": 20,
    "sustained_answer": 15,
    "research_rigor": 30,
    "evidence": 15,
    "visuals": 10,
}
CATEGORY_MAX = 100
CATEGORY_MIN = 1
assert sum(WEIGHTS.values()) == 100
assert all(weight >= 10 for weight in WEIGHTS.values())


def normalize_total(earned: int, possible: int) -> int:
    """Round half up onto a 0–100 scale; reject invalid or fractional raw scores."""
    if (
        type(earned) is not int
        or type(possible) is not int
        or possible <= 0
        or not 0 <= earned <= possible
    ):
        raise ValueError("Invalid paper-score numerator or denominator")
    return (200 * earned + possible) // (2 * possible)


DESCRIPTION = {
    "tex_correctness": "TeX correctness",
    "readability": "Human readability, including layout",
    "sustained_answer": "Clear question and sustained answer",
    "research_rigor": "Research rigor and correctness",
    "evidence": "Evidence and verification",
    "visuals": "Useful visuals",
}


class CategoryJudgment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    earned: int = Field(ge=CATEGORY_MIN, le=CATEGORY_MAX, strict=True)
    explanation: str = Field(min_length=8, max_length=1500)


class PaperJudgment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tex_correctness: CategoryJudgment
    readability: CategoryJudgment
    sustained_answer: CategoryJudgment
    research_rigor: CategoryJudgment
    evidence: CategoryJudgment
    visuals: CategoryJudgment


class ProjectPaperJudgment(PaperJudgment):
    reader_assessment: paper_acceptance.ReaderAssessment


def validate_score(
    score: Any, pdf_sha: str, record: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """Reject stale or malformed stored scores, including incorrect totals."""
    if not isinstance(score, dict):
        return None
    version = score.get("rubric_version")
    if (
        score.get("rubric_id") != RUBRIC_ID
        or version not in (LEGACY_RUBRIC_VERSION, RUBRIC_VERSION)
        or score.get("pdf_sha256") != pdf_sha
    ):
        return None
    if version == RUBRIC_VERSION:
        if not paper_acceptance.validate_receipt(
            score.get("evaluation_receipt"), score.get("editorial_assessment"), pdf_sha, record
        ):
            return None
    elif "editorial_assessment" in score:
        return None
    rows = score.get("categories")
    if not isinstance(rows, dict) or set(rows) != set(WEIGHTS):
        return None
    weighted_sum = 0
    for key, weight in WEIGHTS.items():
        row = rows[key]
        if not isinstance(row, dict) or set(row) != {"earned", "max", "weight", "explanation"}:
            return None
        earned = row["earned"]
        if type(earned) is not int or not CATEGORY_MIN <= earned <= CATEGORY_MAX:
            return None
        if type(row["max"]) is not int or row["max"] != CATEGORY_MAX:
            return None
        if type(row["weight"]) is not float or row["weight"] != weight / 100:
            return None
        if not isinstance(row["explanation"], str) or not row["explanation"].strip():
            return None
        weighted_sum += earned * weight
    expected_total = normalize_total(weighted_sum, CATEGORY_MAX * sum(WEIGHTS.values()))
    if version == RUBRIC_VERSION:
        if (
            type(score.get("weighted_total")) is not int
            or score["weighted_total"] != expected_total
        ):
            return None
        if score["editorial_assessment"]["disposition"] == "material_failure":
            expected_total = min(expected_total, 69)
    if type(score.get("total")) is not int or score["total"] != expected_total:
        return None
    if "provider_attempt" in score and not paper_inference.valid_attempt_metadata(
        score["provider_attempt"]
    ):
        # Optional history must not discard an otherwise valid paid score.
        return {key: value for key, value in score.items() if key != "provider_attempt"}
    return score


def cached_score(record: dict[str, Any]) -> dict[str, Any] | None:
    sha = record.get("pdf_sha256")
    if not isinstance(sha, str) or len(sha) != 64:
        return None
    return validate_score(record.get("score"), sha, record)


def score_projection(record: dict[str, Any], *, listing: bool = False) -> dict[str, Any] | None:
    """Project validated server-side score; never expose the full receipt."""
    score = cached_score(record)
    if score is None or score["rubric_version"] != RUBRIC_VERSION:
        return score
    result = {key: value for key, value in score.items() if key != "evaluation_receipt"}
    if listing:
        assessment = score["editorial_assessment"]
        result["editorial_assessment"] = {
            key: assessment[key] for key in ("disposition", "coverage_status")
        }
    return result


def quality_eligible(score: Mapping[str, Any]) -> bool:
    if score.get("rubric_version") == LEGACY_RUBRIC_VERSION:
        return True
    assessment = score.get("editorial_assessment")
    return (
        score.get("rubric_version") == RUBRIC_VERSION
        and isinstance(assessment, dict)
        and assessment.get("disposition") in ("useful", "useful_partial")
        and assessment.get("coverage_status") == "bounded_review"
    )


def best_score(summaries: list[dict[str, Any]]) -> int | None:
    """Aggregate server-validated listing projections, never untrusted client records."""
    scores = [
        item["score"]["total"]
        for item in summaries
        if item.get("pdf_available")
        and isinstance(item.get("score"), dict)
        and item["score"].get("pdf_sha256") == item.get("pdf_sha256")
        and (
            item["score"].get("rubric_version") == RUBRIC_VERSION
            or validate_score(item["score"], item.get("pdf_sha256", ""))
        )
        and quality_eligible(item["score"])
    ]
    return max(scores, default=None)


class ProjectPaperMetadata(TypedDict):
    paper_count: int
    best_paper_score: int | None


@lru_cache(maxsize=256)
def _project_metadata_cached(
    path: str, signature: tuple[tuple[str, int, int, int, int], ...]
) -> ProjectPaperMetadata:
    """Cache the aggregate from paper JSON records, without touching PDFs."""
    from sigma import papers

    available = [item for item in papers.list_papers(path) if item.get("pdf_available")]
    return {"paper_count": len(available), "best_paper_score": best_score(available)}


def project_metadata(path: str) -> ProjectPaperMetadata:
    """Home summary from paper JSON records, never PDF contents.

    Existing stat-signature caching tracks saved records, including publishing,
    scoring and deletion. PDFs are verified on demand by paper operations.
    """
    from sigma import papers

    target = project_path(path)
    if target.suffix == ".json":
        available = [item for item in papers.list_papers(path) if item.get("pdf_available")]
        return {"paper_count": len(available), "best_paper_score": best_score(available)}
    directory = papers._paper_dir(path, create=False)
    state = target / "project.json"
    try:
        candidates = [state]
        if directory.exists():
            candidates.extend(entry for entry in directory.iterdir() if entry.suffix == ".json")
        signature = tuple(
            sorted(
                (
                    str(entry),
                    stat.st_ino,
                    stat.st_size,
                    stat.st_mtime_ns,
                    stat.st_ctime_ns,
                )
                for entry in candidates
                if not entry.is_symlink()
                for stat in [entry.stat()]
            )
        )
    except OSError:
        # Do not serve an old result if the filesystem cannot be inspected.
        available = [item for item in papers.list_papers(path) if item.get("pdf_available")]
        return {"paper_count": len(available), "best_paper_score": best_score(available)}
    return _project_metadata_cached(str(target), signature)


def _pdf_excerpts(pdf: bytes) -> dict[str, Any]:
    """Inspect actual compiled PDF text and page geometry, not TeX source."""
    from sigma import papers

    page_count, warnings = papers._pdf_text_bounds_diagnostics(pdf)
    pages: list[dict[str, Any]] = []
    document = pypdfium2.PdfDocument(pdf)
    # For long papers, sample the beginning, middle and conclusion rather than
    # scoring only an introduction while silently overlooking the final pages.
    if page_count <= 24:
        indices = list(range(page_count))
    else:
        indices = sorted(
            set(range(8))
            | set(range(max(8, page_count // 2 - 4), min(page_count, page_count // 2 + 4)))
            | set(range(page_count - 8, page_count))
        )
    try:
        for number in indices:
            page = document[number]
            try:
                textpage = page.get_textpage()
                try:
                    text = textpage.get_text_range()
                finally:
                    textpage.close()
                pages.append(
                    {
                        "page": number + 1,
                        "text": text[:2400],
                        "truncated": len(text) > 2400,
                        "width": round(page.get_width()),
                        "height": round(page.get_height()),
                    }
                )
            finally:
                page.close()
    finally:
        document.close()
    return {
        "page_count": page_count,
        "geometry_warnings": warnings[:20],
        "geometry_warnings_omitted": max(0, len(warnings) - 20),
        "pages": pages,
        "additional_pages_omitted": max(0, page_count - len(pages)),
    }


def _context(record: dict[str, Any], pdf: bytes) -> dict[str, Any]:
    draft = record.get("draft") or {}
    snapshot = record.get("snapshot") or {}
    sources = snapshot.get("sources") if isinstance(snapshot, dict) else None
    claim_list = draft.get("claims") if isinstance(draft, dict) else None
    # Prefer actual saved source evidence over mere citation inventories.
    # Large research archives are sampled deterministically and the omissions
    # are disclosed to the evaluator, never confused with a full independent audit.
    research_samples: list[dict[str, str]] = []
    source_rows = [item for item in (sources or []) if isinstance(item, dict)]
    referenced = {
        str(ref)
        for item in (claim_list or [])
        if isinstance(item, dict)
        for ref in (item.get("evidence_refs") or [])
        if isinstance(ref, str)
    }
    ordered = sorted(
        source_rows,
        key=lambda item: (
            str(item.get("id", "")) not in referenced,
            str(item.get("kind", "")) not in {"artifact", "session"},
        ),
    )
    budget = 28000
    for source in ordered:
        if budget <= 0:
            break
        data = source.get("data")
        scope = source.get("source_material_scope")
        if isinstance(scope, dict):
            # Put the disposition before potentially long descriptor/extract
            # text so the bounded score sample cannot confuse read versions.
            data = {"source_material_disposition": scope.get("disposition"), "data": data}
        text = json.dumps(data, ensure_ascii=False, default=str)
        excerpt = text[: min(1600, budget)]
        if excerpt:
            research_samples.append(
                {
                    "id": str(source.get("id", ""))[:120],
                    "source_kind": str(source.get("kind", ""))[:80],
                    "data_excerpt": excerpt,
                    "truncated": str(len(text) > len(excerpt)),
                }
            )
            budget -= len(excerpt)
    claim_rows = [item for item in (claim_list or []) if isinstance(item, dict)]
    warnings = record.get("validation_warnings") or []
    review_warnings = record.get("author_review_warnings") or []
    return {
        "saved_research_evidence_sampled": paper_acceptance.has_scientific_samples(
            research_samples
        ),
        "initial_sampling_limits": {
            "research_sources_omitted": max(0, len(source_rows) - len(research_samples)),
            "research_excerpts_truncated": sum(
                item["truncated"] == "True" for item in research_samples
            ),
            "source_inventory_omitted": max(0, len(source_rows) - 100),
            "claims_omitted": max(0, len(claim_rows) - 40),
            "claims_truncated": sum(
                len(str(item.get("statement", ""))) > 400
                or len(str(item.get("reasoning", ""))) > 350
                or len(str(item.get("status", ""))) > 80
                or len(item.get("evidence_refs", [])) > 15
                for item in claim_rows[:40]
            ),
            "validation_warnings_omitted": max(0, len(warnings) - 20),
            "author_review_warnings_omitted": max(0, len(review_warnings) - 20),
        },
        "pdf": _pdf_excerpts(pdf),
        "saved_research_excerpts": research_samples,
        "saved_sources_total": len(source_rows),
        "saved_sources_sampled": len(research_samples),
        "recorded_validation_warnings": (record.get("validation_warnings") or [])[:20],
        "recorded_author_review_warnings": (record.get("author_review_warnings") or [])[:20],
        "claim_register": [
            {
                "statement": str(item.get("statement", ""))[:400],
                "status": str(item.get("status", ""))[:80],
                "evidence_refs": item.get("evidence_refs", [])[:15],
                "reasoning": str(item.get("reasoning", ""))[:350],
            }
            for item in (claim_list or [])[:40]
            if isinstance(item, dict)
        ],
        "saved_research_source_inventory": [
            {
                "id": str(item.get("id", ""))[
                    : 120 if isinstance(item.get("source_material_scope"), dict) else 100
                ],
                "kind": str(item.get("kind", ""))[:80],
                **(
                    {
                        "source_material_disposition": item["source_material_scope"].get(
                            "disposition"
                        )
                    }
                    if isinstance(item.get("source_material_scope"), dict)
                    else {}
                ),
            }
            for item in (sources or [])[:100]
            if isinstance(item, dict)
        ],
        "evidence_limit": "Saved source excerpts may be truncated or omitted and external references were not independently verified. "
        "Do not claim that the full original research archive or external references were independently audited.",
    }


INSTRUCTIONS = """Score a publication as a provisional, critical research AND editorial reviewer.
Evaluate the compiled PDF page text and geometry observations, not TeX source alone.
Judge intellectual rigor and reader usefulness against the commissioned purpose. For standalone
documents without a frozen commission, use the evident purpose and audience, and acknowledge
uncertainty about unstated requirements. Do not reward polished unsupported claims.
Examine the actual reasoning, assumptions, alternative interpretations or explanations, citations,
limits and relevant checks; evaluate derivations, counterexamples, experiments and reproducibility
where appropriate to the subject and purpose, not as universal requirements. Do not infer validity
from author confidence or agreement of AI agents.
Evidence inventories and citations are pointers, not proof their underlying content was verified.
Give conservative credit when PDF excerpts are truncated or external material is unavailable,
and explicitly mention such limitations. Never claim a human cold read happened; reserve
full readability credit for validated cold reading.
Score each of the six categories independently on the same integer 1–100 scale (not
weighted points). These category weights apply only when SIGMA computes the overall score:
tex_correctness 0.10; readability 0.20; sustained_answer 0.15;
research_rigor 0.30; evidence 0.15; visuals 0.10. Weights sum to 1.00.
Judge sustained_answer by whether the work fulfills its purpose coherently; research_rigor by
the quality of its actual reasoning and appropriate domain methods; evidence by support for its
material claims; visuals by their reader value and accuracy when useful. Neither the presence
of a conventional journal section nor the absence of an unnecessary experiment or illustration
is a substitute for evaluating the work itself.
Do not pre-apply weights to category earned scores. Return integer 1–100 scores,
concrete explanations identifying weaknesses and strengths, and no invented observations.
Scores reflect what is substantiated, not the ambition of the topic."""


def _project_context(record: dict[str, Any], pdf: bytes) -> dict[str, Any]:
    packet = _context(record, pdf)
    packet["commissioned_intent"] = paper_acceptance.commissioned_intent(record)
    packet["snapshot_sha256"] = record.get("snapshot_sha256")
    draft = record.get("draft")
    if isinstance(draft, dict):
        # Author mappings are not independent acceptance evidence.
        packet["author_intent_mapping_present"] = bool(draft.get("intent_coverage"))
    # Predecessor integration must supply the canonical frozen guide through
    # its validated instruction contract, never a second resource/loader.
    snapshot = record.get("snapshot")
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    generation = record.get("generation")
    generation = generation if isinstance(generation, dict) else {}
    packet["guidance_status"] = "not_recorded"
    packet["canonical_guide_compliance"] = "unverified"
    if "editorial_guide" in snapshot:
        guide = _validated_guide(snapshot)
        packet["guidance_status"] = "delivered"
        packet["editorial_guide_lineage"] = {
            "version": guide["version"],
            "sha256": guide["sha256"],
        }
    packet["domain_guidance_delivery"] = {
        "publication": paper_writing_sources.publication_delivery(generation),
        "research_methodology": paper_writing_sources.frozen_research_guidance(snapshot),
    }
    compilation = generation.get("publication_compilation", {})
    sources = generation.get("writing_sources", [])
    packet["paper_writing_methodology"] = publication_reference_compiler.guidance(
        compilation if isinstance(compilation, dict) else {},
        sources if isinstance(sources, list) else [],
    )
    limits = packet.setdefault("initial_sampling_limits", {})
    pdf_context = packet.get("pdf")
    if isinstance(pdf_context, dict):
        limits["geometry_warnings_omitted"] = pdf_context.get("geometry_warnings_omitted", 0)
    for key in ("publication_requirement_reconciliation", "editorial_overlap_warnings"):
        rows = record.get(key)
        if isinstance(rows, list):
            packet[key] = rows[:20]
            limits[key + "_omitted"] = max(0, len(rows) - 20)
    return paper_acceptance.fit_packet(packet)


def _validated_guide(snapshot: dict[str, Any]) -> dict[str, str]:
    # Canonical contract belongs to Orange; legacy snapshots have no guide.
    from importlib import import_module

    try:
        guide_module = import_module("sigma.editorial_guide")
    except ModuleNotFoundError as exc:
        raise ProjectError("Frozen Editorial Guide validation is unavailable.") from exc
    return guide_module.validate(snapshot["editorial_guide"])


def _project_instructions(record: dict[str, Any]) -> str:
    snapshot = record.get("snapshot")
    instructions = (
        INSTRUCTIONS
        + "\n\n"
        + paper_acceptance.INSTRUCTIONS
        + "\n\n"
        + paper_writing_sources.DOMAIN_GUIDANCE_INSTRUCTIONS
        + "\n\nFor supplied Source Material, distinguish historical_only, "
        "prior_read_matches_selection and current_unread. Historical evidence may support "
        "recorded findings; it is not a current selection or fresh read. An unread pointer "
        "or preview is not a research-role read. Check exact version references."
    )
    if isinstance(snapshot, dict) and "editorial_guide" in snapshot:
        from importlib import import_module

        instructions += import_module("sigma.editorial_guide").instructions(snapshot)
    return instructions


def _make_score(judgment: PaperJudgment, sha: str) -> dict[str, Any]:
    categories: dict[str, dict[str, Any]] = {}
    weighted_sum = 0
    for key, weight in WEIGHTS.items():
        value = getattr(judgment, key)
        if type(value.earned) is not int or not CATEGORY_MIN <= value.earned <= CATEGORY_MAX:
            raise ProjectError(f"Paper score for {key} is outside the 1–100 category scale")
        categories[key] = {
            "earned": value.earned,
            "max": CATEGORY_MAX,
            "weight": weight / 100,
            "explanation": value.explanation.strip(),
        }
        weighted_sum += value.earned * weight
    score = {
        "rubric_id": RUBRIC_ID,
        "rubric_version": LEGACY_RUBRIC_VERSION,
        "pdf_sha256": sha,
        "categories": categories,
        "total": normalize_total(weighted_sum, CATEGORY_MAX * sum(WEIGHTS.values())),
        "provisional": True,
    }
    assert validate_score(score, sha) is not None
    return score


def _make_project_score(
    judgment: ProjectPaperJudgment, sha: str, packet: dict[str, Any], instructions: str = ""
) -> dict[str, Any]:
    score = _make_score(judgment, sha)
    score["rubric_version"] = RUBRIC_VERSION
    assessment = paper_acceptance.assessment_result(judgment.reader_assessment, packet)
    score["editorial_assessment"] = assessment
    score["evaluation_receipt"] = paper_acceptance.receipt(
        judgment.reader_assessment, packet, instructions, sha
    )
    score["weighted_total"] = score["total"]
    if assessment["disposition"] == "material_failure":
        # A known material editorial failure cannot receive the existing
        # high-quality star (70). The six category scores remain inspectable.
        score["total"] = min(score["total"], 69)
    assert validate_score(score, sha) is not None
    return score


class _ScorePersistenceBusy(Exception):
    """The shared paper version lock is currently held by another writer."""


def _save_score(
    path: str,
    paper_id: str,
    score: dict[str, Any],
    *,
    expected_project_id: str | None = None,
) -> dict[str, Any]:
    """Atomic update of the paper record with its immutable PDF unchanged."""
    from sigma import papers

    try:
        descriptor = papers._paper_version_lock(path, nonblocking=True)
    except BlockingIOError as exc:
        raise _ScorePersistenceBusy from exc
    try:
        record = papers._read_one(path, paper_id)
        project_id = inspect_project(path).project.id
        if record.get("project_id") != project_id or (
            expected_project_id is not None and project_id != expected_project_id
        ):
            raise ProjectError("Paper belongs to a different project")
        if record.get("pdf_sha256") != score["pdf_sha256"] or not papers._valid_pdf_file(
            path, record
        ):
            raise ProjectError(
                "Paper PDF changed while scoring. Retry against the current version."
            )
        record["score"] = score
        projected = score_projection(record)
        if projected is None:
            raise ProjectError("Paper score does not match the immutable assessment provenance")
        payload = papers._stored_paper_record_json(record)
        if len(payload) > papers.MAX_PAPER_BYTES:
            raise ProjectError("Paper score exceeds the record storage limit")
        target = project_path(path)
        if target.suffix == ".json":
            from sigma.projects import save_project_artifacts

            save_project_artifacts(
                target, {f"artifacts/papers/{papers._paper_id(paper_id)}.json": payload}
            )
        else:
            directory = papers._paper_dir(path, create=False)
            destination = directory / f"{papers._paper_id(paper_id)}.json"
            staged = _stage(directory, payload)
            try:
                os.replace(staged, destination)
                directory_fd = os.open(directory, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                staged.unlink(missing_ok=True)
        return projected
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


# Contenders do not hold an HTTP request or project lock indefinitely. These
# limits are for local admission and persistence, NOT the inference ceiling.
SCORE_LEASE_WAIT_SECONDS = 60.0
SCORE_PREFLIGHT_SECONDS = 60.0
SCORE_PERSIST_WAIT_SECONDS = 30.0
_SCORE_POLL_SECONDS = 0.2


class ScoreRecoveryError(ProjectError):
    """A bounded, user-safe scoring failure with explicit recovery guidance."""


@dataclass
class _ScoreFlight:
    binding: str
    manual_requested: bool
    funded_scope: str = "legacy"
    task: asyncio.Task[dict[str, Any]] | None = None
    phase: str = "Waiting for scoring lock"
    waiters: int = 0


_ScoreKey = tuple[str, str, str, str, int]
_tasks: dict[_ScoreKey, _ScoreFlight] = {}
_lock = asyncio.Lock()


def _attempt_file(path: str, paper_id: str) -> Path:
    from sigma import papers

    # Not a paper JSON record: listing/version allocation must ignore it.
    return papers._paper_dir(path) / f".{papers._paper_id(paper_id)}.score-attempt"


def _read_attempt(path: str, paper_id: str) -> dict[str, Any] | None:
    """Read only a tiny attempt fence, not provider content or credentials."""
    file = _attempt_file(path, paper_id)
    try:
        descriptor = os.open(file, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ScoreRecoveryError("Scoring attempt history is unsafe.") from exc
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size > 2048
        ):
            raise ValueError("invalid attempt file")
        value = json.loads(os.read(descriptor, 2049))
        if (
            not isinstance(value, dict)
            or value.get("version") != 1
            or type(value.get("rubric_version")) is not int
            or not isinstance(value.get("project_id"), str)
            or value.get("paper_id") != paper_id
            or not isinstance(value.get("pdf_sha256"), str)
            or len(value["pdf_sha256"]) != 64
            or not isinstance(value.get("attempt_id"), str)
            or len(value["attempt_id"]) != 32
            or value.get("status") not in {"started", "persisted"}
            or (
                value["status"] == "persisted"
                and (
                    not isinstance(value.get("score_sha256"), str)
                    or len(value["score_sha256"]) != 64
                )
            )
        ):
            raise ValueError("invalid attempt receipt")
        return value
    except (OSError, ValueError, TypeError) as exc:
        raise ScoreRecoveryError("Scoring attempt history is unreadable.") from exc
    finally:
        os.close(descriptor)


def _write_attempt(path: str, paper_id: str, value: dict[str, Any]) -> None:
    file = _attempt_file(path, paper_id)
    # The lease serializes all writers. Replace, never truncate an existing
    # fence: a crash cannot erase an uncertain earlier paid attempt.
    if file.is_symlink():
        raise ScoreRecoveryError("Scoring attempt history is unsafe.")
    staged = _stage(file.parent, json.dumps(value, separators=(",", ":")).encode())
    try:
        os.replace(staged, file)
        descriptor = os.open(file.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        staged.unlink(missing_ok=True)


def _score_digest(score: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(score, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


@asynccontextmanager
async def _exclusive_scoring_lease(path: str, paper_id: str):
    """One evaluation across processes; never block the event loop on flock."""
    from sigma import papers

    directory = papers._paper_dir(path)
    filename = directory / f".{papers._paper_id(paper_id)}.score.lock"
    if filename.is_symlink():
        raise ProjectError("Paper scoring lock must not be a symbolic link")
    descriptor = os.open(filename, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ProjectError("Paper scoring lock is unsafe")
        deadline = monotonic() + SCORE_LEASE_WAIT_SECONDS
        contended = False
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                contended = True
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise ScoreRecoveryError(
                        "Another score is still active. Check the saved paper before retrying."
                    ) from None
                await asyncio.sleep(min(_SCORE_POLL_SECONDS, remaining))
        try:
            yield contended
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


async def _persist_score(
    path: str,
    paper_id: str,
    score: dict[str, Any],
    expected_project_id: str,
    *,
    before_save: Callable[[], None] | None = None,
) -> dict[str, Any]:
    deadline = monotonic() + SCORE_PERSIST_WAIT_SECONDS
    while True:
        if before_save is not None:
            before_save()
        try:
            return _save_score(path, paper_id, score, expected_project_id=expected_project_id)
        except _ScorePersistenceBusy:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ScoreRecoveryError(
                    "The score could not be saved while another writer was active. "
                    "Use Score paper to retry."
                ) from None
            await asyncio.sleep(min(_SCORE_POLL_SECONDS, remaining))


async def score_paper(
    path: str,
    paper_id: str,
    expected_binding: str,
    expected_project_id: str,
    *,
    force: bool = False,
    origin: str = "manual",
    on_phase: Callable[[str], Awaitable[None]] | None = None,
    auxiliary: paper_inference.PaperAuxiliaryAdmission | None = None,
) -> dict[str, Any]:
    from sigma import papers
    from sigma.openai_connection import auth_context
    from sigma.proposals import configuration

    if origin not in {"manual", "automatic"} or (
        origin == "automatic" and (force or auxiliary is not None)
    ):
        raise ProjectError("Invalid scoring request origin")
    record = papers.get_paper(path, paper_id, include_tex=False)
    if inspect_project(path).project.id != expected_project_id:
        raise ProjectError("Project identity changed; reopen and retry")
    if not record["pdf_available"] or not papers._valid_pdf_file(path, record):
        raise ProjectError("The saved paper PDF is missing or unsafe")
    previous = record.get("score")
    if previous is not None and not force:
        return previous
    memory_guard.require_capacity()
    sha = record["pdf_sha256"]
    initial_attempt = _read_attempt(path, paper_id)
    key: _ScoreKey = (
        str(project_path(path).resolve()),
        expected_project_id,
        paper_id,
        sha,
        RUBRIC_VERSION,
    )
    from sigma.provider_managed_legacy import current_native_selection

    native = current_native_selection()
    funded_scope = (
        f"native:{native.browser.owner}:{native.selected.connection_id}:"
        f"{native.selected.selection_revision}:{native.selected.preference_revision}"
        if native is not None
        else "auxiliary"
        if auxiliary is not None
        else f"admitted-{origin}"
        if paper_inference.has_admitted_route()
        else "legacy"
    )
    log = logging.getLogger("sigma.lifecycle")
    async with _lock:
        # Recheck the durable score after any single-flight admission delay.
        if not force:
            latest = papers.get_paper(path, paper_id, include_tex=False)
            if latest["pdf_sha256"] != sha or latest["project_id"] != expected_project_id:
                raise ProjectError("Paper identity changed while scoring")
            current = latest.get("score")
            if current is not None:
                return current
        flight = _tasks.get(key)
        if flight is None or flight.task is None or flight.task.done():
            flight = _ScoreFlight(expected_binding, origin == "manual", funded_scope)
            owner = flight
            flight_started = monotonic()

            def set_phase(detail: str) -> None:
                if owner.phase == detail:
                    return
                owner.phase = detail
                log.info(
                    "paper.score_phase project_id=%s paper_id=%s origin=%s phase=%s elapsed_s=%.1f",
                    expected_project_id,
                    paper_id,
                    origin,
                    detail,
                    monotonic() - flight_started,
                )

            log.info(
                "paper.score_admission project_id=%s paper_id=%s origin=%s",
                expected_project_id,
                paper_id,
                origin,
            )

            async def evaluate() -> dict[str, Any]:
                async with (
                    _exclusive_scoring_lease(path, paper_id) as contended,
                    AsyncExitStack() as activity,
                ):
                    latest = papers.get_paper(path, paper_id, include_tex=False)
                    if latest["pdf_sha256"] != sha or latest["project_id"] != expected_project_id:
                        raise ProjectError("Paper identity changed while scoring")
                    saved = latest.get("score")
                    if saved is not None and not force:
                        log.info("paper.score_reused paper_id=%s origin=%s", paper_id, origin)
                        return saved
                    attempt = _read_attempt(path, paper_id)
                    # A concurrent force/retry must not become a second paid
                    # evaluation just because its predecessor failed or died.
                    if contended or attempt != initial_attempt:
                        if (
                            saved is not None
                            and attempt is not None
                            and attempt.get("status") == "persisted"
                            and attempt.get("project_id") == expected_project_id
                            and attempt.get("pdf_sha256") == sha
                            and attempt.get("score_sha256") == _score_digest(saved)
                        ):
                            return saved
                        raise ScoreRecoveryError(
                            "Another score attempt ended without a confirmed result. "
                            "Use Score paper to explicitly retry."
                        )
                    if (
                        origin == "automatic"
                        and attempt is not None
                        and attempt.get("project_id") == expected_project_id
                        and attempt.get("pdf_sha256") == sha
                    ):
                        raise ScoreRecoveryError(
                            "A previous score may have been billed. Use Score paper to retry."
                        )

                    await activity.enter_async_context(login_activity.running(path))
                    set_phase("Checking AI connection")
                    try:
                        async with asyncio.timeout(SCORE_PREFLIGHT_SECONDS):
                            admitted = (
                                await auxiliary.preflight(
                                    expected_project_id, path, expected_binding
                                )
                                if auxiliary is not None
                                else await paper_inference.selected_preflight(
                                    expected_project_id, path
                                )
                            )
                            if admitted is None:
                                admitted = await papers._native_paper_preflight(
                                    expected_project_id, path
                                )
                            auth: Mapping[str, Any]
                            if admitted is None:
                                auth = await auth_context()
                                if auth["identity"] != expected_binding:
                                    raise ScoreRecoveryError(
                                        "AI connection changed. Reopen the paper and retry scoring."
                                    )
                                config = await configuration(
                                    view=inspect_project(path), context=auth
                                )
                            else:
                                auth, config = admitted
                                if auth["identity"] != expected_binding:
                                    raise ScoreRecoveryError(
                                        "AI connection changed. Reopen the paper and retry scoring."
                                    )
                    except TimeoutError:
                        raise ScoreRecoveryError(
                            "AI connection check timed out. Use Score paper to retry."
                        ) from None
                    if not config["available"]:
                        raise ProjectError(config["message"])
                    set_phase("Preparing score request")
                    started = monotonic()
                    pdf = papers.get_pdf(path, paper_id)
                    if hashlib.sha256(pdf).hexdigest() != sha:
                        raise ProjectError("Paper PDF changed while preparing its score")
                    payload = _project_context(latest, pdf)
                    instructions = _project_instructions(latest)
                    input_bytes = len(
                        papers._provider_input_text(
                            payload, "sigma_paper_score_v4", paper_acceptance.MAX_SCORE_INPUT_BYTES
                        ).encode("utf-8")
                    )
                    log.info(
                        "paper.score_prepared paper_id=%s pdf_bytes=%d input_bytes=%d elapsed_ms=%.1f",
                        paper_id,
                        len(pdf),
                        input_bytes,
                        (monotonic() - started) * 1000,
                    )
                    # Record the uncertainty boundary durably BEFORE provider
                    # admission. A process crash or cancellation cannot cause
                    # an automatic replay; a fresh explicit manual request can.
                    attempt = {
                        "version": 1,
                        "project_id": expected_project_id,
                        "paper_id": paper_id,
                        "pdf_sha256": sha,
                        "rubric_version": RUBRIC_VERSION,
                        "attempt_id": uuid4().hex,
                        "status": "started",
                    }
                    _write_attempt(path, paper_id, attempt)
                    if auxiliary is not None:
                        identity = paper_inference.PaperAuxiliaryIdentity(
                            "score", expected_project_id, path, paper_id, sha, attempt["attempt_id"]
                        )
                        await activity.enter_async_context(
                            auxiliary.scope(identity, expected_binding)
                        )
                    set_phase("Preparing scoring transport")
                    log.info(
                        "paper.score_evaluation_started paper_id=%s origin=%s", paper_id, origin
                    )

                    async def receiving() -> None:
                        set_phase("Receiving scoring response")

                    # Scoring has its own checked account/configuration. Do not
                    # inherit the author's mutable model-selection callback.
                    score_usage: dict[str, Any] = {}
                    async with papers._paper_model_selection_scope():
                        result, _ = await papers._provider_structured(
                            payload,
                            auth,
                            config,
                            instructions=instructions,
                            schema_name="sigma_paper_score_v4",
                            response_model=ProjectPaperJudgment,
                            max_input_bytes=paper_acceptance.MAX_SCORE_INPUT_BYTES,
                            project_id=expected_project_id,
                            project_path_value=path,
                            on_output_delta=receiving,
                            on_transport_phase=set_phase,
                            usage_sink=score_usage,
                        )
                    task = asyncio.current_task()
                    if task is not None and task.cancelling():
                        raise asyncio.CancelledError

                    def check_skip() -> None:
                        if origin == "automatic" and not owner.manual_requested:
                            papers.reject_skipped_automatic_score(path)

                    set_phase("Saving score")
                    judgment = ProjectPaperJudgment.model_validate(result)
                    score = _make_project_score(judgment, sha, payload, instructions)
                    provider_attempt = score_usage.get("accepted_attempt")
                    if isinstance(
                        provider_attempt, dict
                    ) and paper_inference.valid_attempt_metadata(provider_attempt):
                        score["provider_attempt"] = dict(provider_attempt)
                    persisted = await _persist_score(
                        path,
                        paper_id,
                        score,
                        expected_project_id,
                        before_save=check_skip,
                    )
                    # The score itself is authoritative. Failure to update the
                    # advisory receipt cannot invalidate an already saved score.
                    try:
                        _write_attempt(
                            path,
                            paper_id,
                            {
                                **attempt,
                                "status": "persisted",
                                "score_sha256": _score_digest(persisted),
                            },
                        )
                    except (OSError, ProjectError):
                        log.warning("paper.score_receipt_update_failed paper_id=%s", paper_id)
                    log.info(
                        "paper.score_persisted paper_id=%s origin=%s total=%d",
                        paper_id,
                        origin,
                        persisted["total"],
                    )
                    return persisted

            task = asyncio.create_task(evaluate())
            flight.task = task
            memory_guard.track_task(task)
            _tasks[key] = flight

            def clear(done: asyncio.Task[dict[str, Any]]) -> None:
                if _tasks.get(key) is owner:
                    _tasks.pop(key, None)
                # A disconnected manual caller may have no remaining waiter.
                error = None if done.cancelled() else done.exception()
                log.info(
                    "paper.score_finished project_id=%s paper_id=%s origin=%s "
                    "phase=%s outcome=%s elapsed_s=%.1f",
                    expected_project_id,
                    paper_id,
                    origin,
                    owner.phase,
                    "cancelled" if done.cancelled() else type(error).__name__ if error else "saved",
                    monotonic() - flight_started,
                )

            task.add_done_callback(clear)
        elif flight.funded_scope != funded_scope:
            raise ScoreRecoveryError(
                "Scoring is active under another execution. Reopen the saved paper later."
            )
        elif flight.binding != expected_binding:
            raise ScoreRecoveryError(
                "Scoring is active under another connection. Reopen the saved paper later."
            )
        if origin == "manual":
            # An explicitly requested independent score must survive Stop of
            # a generation waiter and ordinary browser disconnects.
            flight.manual_requested = True
        flight.waiters += 1
        task = flight.task
        assert task is not None
    try:
        if on_phase is not None:
            last_phase = None
            while not task.done():
                if flight.phase != last_phase:
                    last_phase = flight.phase
                    await on_phase(last_phase)
                await asyncio.wait({task}, timeout=_SCORE_POLL_SECONDS)
            return task.result()
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if memory_guard.is_critical():
            raise ProjectError(memory_guard.MESSAGE) from None
        raise
    finally:
        flight.waiters -= 1
        if not task.done() and flight.waiters == 0 and not flight.manual_requested:
            # Stop an exclusively generation-owned score, waiting for provider
            # cleanup and flock release before acknowledging durable Stop.
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
