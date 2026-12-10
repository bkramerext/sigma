"""Regression coverage for deterministic, escaped Project Audit reports."""

from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from sigma.api import app, export_project_view
from sigma.project_reports import _compile_pdf, render_report
from sigma.projects import create_strategy, initialize_project
from sigma.research_epistemics import execution_provenance, verification_label


def test_cold_cache_collision_retries_once_without_provider_calls() -> None:
    """Two cold compilers must not turn a font-cache race into a lost PDF."""
    cache_homes: list[str] = []

    def compile_fixture(_args, *, cwd, env, **_kwargs):
        cache_homes.append(env["XDG_CACHE_HOME"])
        if len(cache_homes) == 1:
            return SimpleNamespace(
                returncode=1,
                stdout=b"Fontconfig error: unavailable\\nMetric (TFM) file or installed font not found",
            )
        Path(cwd, "report.pdf").write_bytes(b"%PDF-1.7\\nfixture")
        return SimpleNamespace(returncode=0, stdout=b"completed")

    with (
        TemporaryDirectory() as root,
        patch("sigma.project_reports.shutil.which", return_value="/usr/local/bin/tectonic"),
        patch("sigma.project_reports.subprocess.run", side_effect=compile_fixture),
        patch.dict(os.environ, {"SIGMA_STATE_DIR": root}),
    ):
        result = _compile_pdf(r"\\documentclass{article}\\begin{document}x\\end{document}")
        assert result.startswith(b"%PDF-")
        assert len(cache_homes) == 2
        assert cache_homes[0] != cache_homes[1]


def test_tectonic_failure_hides_raw_output_but_records_backend_diagnostics() -> None:
    """The UI sees a short error while the compiler cause stays in logs."""
    failure_output = (
        b"warning: inputenc package ignored under XeTeX\n"
        b"! Missing $ inserted.\nl.88 unexpected token\nSECRET-TEX-DETAIL"
    )
    diagnostics: list[str] = []
    with (
        TemporaryDirectory() as root,
        patch("sigma.project_reports.shutil.which", return_value="/usr/local/bin/tectonic"),
        patch(
            "sigma.project_reports.subprocess.run",
            return_value=SimpleNamespace(returncode=1, stdout=failure_output),
        ),
        patch("sigma.project_reports.logging.getLogger") as logger,
        patch.dict(os.environ, {"SIGMA_STATE_DIR": root}),
    ):
        try:
            _compile_pdf("broken TeX", diagnostics=diagnostics)
        except RuntimeError as exc:
            assert "Tectonic could not compile" in str(exc)
            assert "SECRET-TEX-DETAIL" not in str(exc)
            assert "Missing $ inserted" not in str(exc)
            assert "missing math-mode delimiter near TeX line 88" in str(exc)
        else:
            raise AssertionError("The failed PDF must not be published")
        assert any("Missing $ inserted" in item for item in diagnostics)
        assert any("l.88" in item for item in diagnostics)
        assert any(
            item == "SIGMA compiler category: missing math-mode delimiter near TeX line 88"
            for item in diagnostics
        )
        assert logger.return_value.error.called


def test_macos_report_fonts_verified_setup_and_read_only_staging() -> None:
    from io import BytesIO

    from sigma import report_fonts
    from sigma.projects import ProjectError

    data = {name: name.encode() for name in report_fonts._ASSETS}
    assets = {
        name: (f"https://example.invalid/{name}", report_fonts._identity(payload))
        for name, payload in data.items()
    }

    def download(url: str, *, timeout: int) -> BytesIO:
        assert timeout == 30
        return BytesIO(data[url.rsplit("/", 1)[1]])

    with TemporaryDirectory() as directory:
        root = Path(directory)
        cache, staged = root / "fonts", root / "compiler"
        staged.mkdir()
        with (
            patch.object(report_fonts.sys, "platform", "darwin"),
            patch.object(report_fonts, "_cache", return_value=cache),
            patch.object(report_fonts, "_ASSETS", assets),
            patch.object(report_fonts, "urlopen", side_effect=download) as fetch,
        ):
            try:
                report_fonts.require_fonts()
            except ProjectError as exc:
                assert "run ./sigma setup" in str(exc)
            else:
                raise AssertionError("Missing fonts must block Report before provider work")
            assert fetch.call_count == 0
            report_fonts.install_macos_fonts()
            assert fetch.call_count == len(assets)
            assert len(report_fonts.require_fonts()) == 8
            report_fonts.stage_fonts(staged)
            for name in report_fonts._FACES:
                assert (staged / name).read_bytes() == data[name]
            report_fonts.install_macos_fonts()
            assert fetch.call_count == len(assets)
            (cache / report_fonts._FACES[0]).write_bytes(b"corrupt")
            try:
                report_fonts.require_fonts()
            except ProjectError:
                pass
            else:
                raise AssertionError("Corrupt font must not reach the compiler")
            assert fetch.call_count == len(assets)
            report_fonts.install_macos_fonts()
            assert fetch.call_count == len(assets) + 1
            assert len(report_fonts.require_fonts()) == 8


def test_linux_report_fonts_reject_missing_corrupt_and_wrong_faces() -> None:
    from sigma import report_fonts
    from sigma.projects import ProjectError

    with TemporaryDirectory() as directory:
        root = Path(directory)
        with (
            patch.object(report_fonts.sys, "platform", "linux"),
            patch.object(report_fonts, "_linux_font_root", return_value=root),
        ):
            for name in report_fonts._FACES:
                family = "noto" if name.startswith("Noto") else "lato"
                path = root / family / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"not a font")
            try:
                report_fonts.require_fonts()
            except ProjectError as exc:
                assert "install fonts-noto-core and fonts-lato" in str(exc)
            else:
                raise AssertionError("Corrupt Linux faces must not be admitted")

            def load_face(path: str, _size: int) -> SimpleNamespace:
                family, style = Path(path).stem.split("-", 1)
                names = (
                    "Noto Serif" if family == "NotoSerif" else family,
                    style.replace("BoldItalic", "Bold Italic"),
                )
                return SimpleNamespace(getname=lambda: names)

            with patch.object(report_fonts.ImageFont, "truetype", side_effect=load_face):
                assert len(report_fonts.require_fonts()) == 8
                regular = root / "noto" / "NotoSerif-Regular.ttf"
                regular.unlink()
                try:
                    report_fonts.require_fonts()
                except ProjectError as exc:
                    assert regular.name in str(exc)
                else:
                    raise AssertionError("Missing Linux face must not be admitted")
                regular.write_bytes(b"wrong face")

            with patch.object(
                report_fonts.ImageFont,
                "truetype",
                return_value=SimpleNamespace(getname=lambda: ("Wrong", "Regular")),
            ):
                assert not report_fonts._valid_linux_face(regular)


def test_report_layout_failure_categories_are_private_and_checkpoint_retry_is_local() -> None:
    import asyncio

    from sigma import paper_restyle, papers
    from sigma.projects import ProjectError

    canonical = "\\documentclass{article}\n\\begin{document}\nText.\n\\end{document}\n"
    checkpoint = {"ready": True, "tex": canonical}
    work = {"pdf_checkpoint": checkpoint}
    raw_box = r"Overfull \hbox (12.345pt too wide) in paragraph PRIVATE MANUSCRIPT"
    raw_glyph = "Missing character: PRIVATE GLYPH"
    raw_overlap = "Potential obscured text on PDF page 7: glyphs 'PRIVATE' and 'SECRET'"
    categories = paper_restyle._safe_layout_categories(8, [raw_box], [raw_overlap], [raw_glyph])
    assert categories == [
        "overfull horizontal box (1; 12.345 pt)",
        "overlapping glyphs (1; page 7)",
        "missing glyph (1)",
    ]

    def compile_fixture(tex, **kwargs):
        assert "SIGMA REPORT STYLE" in tex
        kwargs["diagnostics"].extend([raw_box, raw_glyph])
        return b"%PDF-fixture"

    with (
        patch.object(papers, "_load_work", return_value=work),
        patch.object(papers, "_load_pdf_pass", return_value=b"%PDF-canonical") as verified,
        patch.object(papers, "_compile_pdf", side_effect=compile_fixture),
        patch.object(papers, "_pdf_text_bounds_diagnostics", return_value=(8, [raw_overlap])),
        patch.object(papers, "_save_work", side_effect=AssertionError("checkpoint write")),
        patch.object(papers, "_provider_structured", side_effect=AssertionError("paid call")),
        patch.object(paper_restyle.logging, "getLogger") as logger,
    ):
        try:
            asyncio.run(paper_restyle.diagnose_checkpoint("fixture", "a" * 32))
        except ProjectError as exc:
            message = str(exc)
            for category in categories:
                assert category in message
            assert "accepted source remains unchanged" in message
            assert "PRIVATE" not in message and "SECRET" not in message
        else:
            raise AssertionError("Layout and glyph failures must prevent publication")
        verified.assert_called_once_with("fixture", checkpoint)
        logged = str(logger.return_value.warning.call_args)
        assert "PRIVATE" not in logged and "SECRET" not in logged
        assert "overlapping glyphs" in logged
    assert work == {"pdf_checkpoint": {"ready": True, "tex": canonical}}

    with (
        patch.object(papers, "_load_work", return_value={"pdf_checkpoint": {"ready": False}}),
        patch.object(papers, "_compile_pdf", side_effect=AssertionError("unexpected compile")),
    ):
        try:
            asyncio.run(paper_restyle.diagnose_checkpoint("fixture", "a" * 32))
        except ProjectError as exc:
            assert "No ready canonical PDF checkpoint" in str(exc)
        else:
            raise AssertionError("An incomplete checkpoint must not trigger authoring")


def test_cosmetic_style_warnings_are_reviewable() -> None:
    import asyncio

    from sigma import paper_restyle, papers
    from sigma.projects import ProjectError

    canonical = "\\documentclass{article}\n\\begin{document}\nText.\n\\end{document}\n"
    raw_box = r"Underfull \hbox (badness 10000) in paragraph PRIVATE"
    raw_glyph = "Missing character: PRIVATE"

    def compile_fixture(tex, **kwargs):
        kwargs["diagnostics"].append(raw_box)
        return b"%PDF-fixture"

    with (
        patch.object(papers, "_compile_pdf", side_effect=compile_fixture),
        patch.object(papers, "_pdf_text_bounds_diagnostics", return_value=(1, [])),
    ):
        for style in ("academic", "report"):
            _, _, receipt = asyncio.run(paper_restyle.compile_style(canonical, style))
            generation = {"layout_status": "needs_review", "layout_warnings": ["canonical"]}
            paper_restyle.record_styled_layout(generation, receipt)
            assert generation["publication_status"] == "needs_review"
            assert generation["layout_status"] == "needs_review"
            assert generation["layout_warnings"] == ["underfull horizontal box (1; badness 10000)"]
            assert generation["canonical_layout"]["layout_warnings"] == ["canonical"]

    def compile_missing(tex, **kwargs):
        kwargs["diagnostics"].extend([raw_box, raw_glyph])
        return b"%PDF-fixture"

    with (
        patch.object(papers, "_compile_pdf", side_effect=compile_missing),
        patch.object(papers, "_pdf_text_bounds_diagnostics", return_value=(1, [])),
    ):
        try:
            asyncio.run(paper_restyle.compile_style(canonical, "academic"))
        except ProjectError as exc:
            assert "missing glyph" in str(exc)
        else:
            raise AssertionError("Missing glyphs must still block publication")


def test_report_reversible_math_recovery() -> None:
    from sigma import paper_publication_template as template
    from sigma.project_reports import _latex

    math = _latex("$n=0$")
    exponent = _latex("$x^2=1$")
    fraction = _latex(r"$x=\frac{1}{2}$")
    unsafe = _latex(r"$x=\input{private-file}$")
    currency = _latex("$5 for x=1 and $7 for x=2")
    code = r"\texttt{" + math + "}"
    multiline_code = "\\texttt{\n" + math + "\n}"
    existing_math = "$a+" + math + "+b$"
    canonical = "\n".join(
        [
            r"\documentclass{article}",
            r"\begin{document}",
            f"Boundary case {math}.",
            f"Another equation {exponent}.",
            f"Fraction {fraction}.",
            currency,
            code,
            multiline_code,
            existing_math,
            unsafe,
            r"\end{document}",
            "",
        ]
    )
    old = template.render_tex(canonical, "report", revision=2)
    repaired = template.render_tex(canonical, "report", revision=3)
    assert repaired.count("SIGMA REPORT STYLE MATH v3") == 3
    assert "\n$n=0$." in repaired
    assert "\n$x^2=1$." in repaired
    assert "\n$x=\\frac{1}{2}$." in repaired
    for literal in (currency, code, multiline_code, existing_math, unsafe):
        assert literal in repaired
    assert template.canonical_tex(repaired, "report") == canonical
    assert template.canonical_tex(old, "report") == canonical
    academic = template.render_tex(canonical, "academic")
    assert academic != canonical
    assert template.canonical_tex(academic, "academic") == canonical
    assert template.render_tex(canonical, "academic", revision=0) == canonical
    assert template.template_revision(canonical, "academic") == 4
    assert template.render_key(canonical, "academic") != template.render_key(
        canonical, "academic", revision=0
    )
    assert template.render_key(canonical, "report", revision=2) != template.render_key(
        canonical, "report"
    )
    try:
        template.canonical_tex(repaired.replace("\n$n=0$.", "\n$n=1$."), "report")
    except ValueError:
        pass
    else:
        raise AssertionError("An altered repair receipt must not reverse")


def test_report_control_leq_recovery() -> None:
    from sigma import paper_publication_template as template
    from sigma import papers
    from sigma.project_reports import _latex

    # Actual Paper 9 equations, prior to the control-character placeholder pass.
    formulas = (
        "$R_k\x04leq R_{k-1}+k$",
        "$R_n\x04leq " + r"1+\sum_{k=1}^n k=1+n(n+1)/2$",
    )
    escaped = [_latex(formula) for formula in formulas]
    escaped[1] = escaped[1].replace(r"\_", r"\_\allowbreak{}")
    corrupt, codes = papers._visible_invalid_tex_controls("\n".join(escaped))
    assert codes == ["U+0004"]
    unsafe = _latex(r"$R_k[U+0004]leq \input{private}$")
    wrong = _latex("$R_k[U+0005]leq k$")
    other = _latex("$R_k[U+0004]geq k$")
    invalid_context = _latex("$[U+0004]leq k$")
    repeated = _latex("$R_k[U+0004]leq R_n[U+0004]leq k$")
    literal = r"\texttt{" + corrupt.splitlines()[0] + "}"
    canonical = (
        "\\documentclass{article}\n\\begin{document}\n"
        f"{corrupt}\n{unsafe}\n{wrong}\n{other}\n{invalid_context}\n{repeated}\n{literal}\n"
        "\\end{document}\n"
    )
    old = template.render_tex(canonical, "report", revision=3)
    assert "[U+0004]leq" in old
    repaired = template.render_tex(canonical, "report")
    assert repaired.count("SIGMA REPORT STYLE MATH v4") == 2
    for formula in formulas:
        assert formula.replace("\x04", "\\") in repaired
    for untouched in (unsafe, wrong, other, invalid_context, repeated, literal):
        assert untouched in repaired
    assert template.canonical_tex(repaired, "report") == canonical
    assert template.canonical_tex(old, "report") == canonical
    revision_two = template.render_tex(canonical, "report", revision=2)
    assert template.canonical_tex(revision_two, "report") == canonical
    academic = template.render_tex(canonical, "academic")
    assert academic != canonical
    assert template.canonical_tex(academic, "academic") == canonical
    assert template.render_tex(canonical, "academic", revision=0) == canonical
    assert template.template_revision(canonical, "academic") == 4
    assert template.render_key(canonical, "academic") != template.render_key(
        canonical, "academic", revision=0
    )
    for formula in formulas:
        assert formula.replace("\x04", "\\") in academic
    for untouched in (unsafe, wrong, other, invalid_context, repeated, literal):
        assert untouched in academic
    # Both directions restore the exact canonical source and produce the same
    # deterministic output across repeated style changes.
    for _ in range(3):
        academic = template.render_tex(template.canonical_tex(repaired, "report"), "academic")
        assert template.canonical_tex(academic, "academic") == canonical
        assert (
            template.render_tex(template.canonical_tex(academic, "academic"), "report") == repaired
        )
    try:
        template.canonical_tex(academic.replace(r"\leq R", r"\geq R"), "academic")
    except ValueError:
        pass
    else:
        raise AssertionError("An altered Academic repair receipt must not reverse")


def test_report_font_failure_and_revision_roundtrip() -> None:
    from sigma import paper_publication_template as template
    from sigma.project_reports import _safe_tectonic_failure_summary

    canonical = "\\documentclass{article}\n\\begin{document}\nText.\n\\end{document}\n"
    old = template.render_tex(canonical, "report", revision=1)
    new = template.render_tex(canonical, "report")
    assert template.render_tex(canonical, "academic") == canonical
    assert template.template_revision(canonical, "academic") == 0
    assert template.render_key(canonical, "academic") == template.render_key(
        canonical, "academic", revision=0
    )
    assert old != new
    assert template.canonical_tex(old, "report") == canonical
    assert template.canonical_tex(new, "report") == canonical
    assert "Path=./,Extension=.ttf" in new
    assert "Noto Serif Regular" in old
    assert template.render_key(canonical, "report", revision=1) != template.render_key(
        canonical, "report"
    )
    output = 'error: report.tex:26: Package fontspec Error: The font "PRIVATE" cannot be found.'
    assert _safe_tectonic_failure_summary(output, 1) == "missing TeX font near TeX line 26"


def test_pdf_compiler_unrecognized_error_never_echoes_manuscript() -> None:
    """Unknown failures still include a stable status without source text."""
    from sigma.project_reports import _safe_tectonic_failure_summary

    output = "error: report.tex:129: PRIVATE PROOF OR TOKEN\nl.129 PRIVATE SOURCE"
    summary = _safe_tectonic_failure_summary(output, 1)
    assert summary == "unclassified Tectonic error (exit 1) near TeX line 129"
    assert "PRIVATE" not in summary
    invalid = "error: report.tex:63: Text line contains an invalid character"
    assert _safe_tectonic_failure_summary(invalid, 1) == (
        "invalid TeX control character near TeX line 63"
    )


def fixture() -> dict:
    return {
        "export_version": 2,
        "project": {
            "id": "project-id",
            "title": "Riemann <script>alert('x')</script> & proof",
            "problem": "Can we prove 50%? A & B; x_1 < x_2. \\end{document}\\write18{evil}",
            "investigation_type": "mathematical",
            "active_order": ["strategy-id"],
            "strategies": [
                {
                    "id": "strategy-id",
                    "title": "Independent counterexample search",
                    "approach": "Check boundary cases using c:\\proofs & x_1.",
                    "created_at": "2026-01-01T00:00:00Z",
                    "removed_at": None,
                }
            ],
        },
        "research_sessions": [
            {
                "session_number": 3,
                "status": "ended",
                "outcome": {
                    "assessment": "mixed",
                    "conclusion": "### Partial finding\n\nThe candidate remains unverified.\n\n### Scope\n\nNo independent verification.",
                    "provisional": False,
                    "metrics": {
                        "operational": [
                            {"label": "Model calls", "value": "2 dispatched · 2 completed"}
                        ],
                        "research_quality": [
                            {"label": "Verification", "value": "Convincing, unverified"}
                        ],
                    },
                    "solution_review": {
                        "claim": "Candidate formula",
                        "claim_scope": "conditional",
                        "argument_summary": "Upper bound and attaining construction.",
                        "argument_steps": [
                            {
                                "number": 1,
                                "title": "Insertion recurrence",
                                "argument": "The nth line has at most n-1 crossings and therefore creates at most n regions.",
                                "epistemic_status": "deduction",
                                "basis_artifact_ids": ["artifact-1"],
                                "research_artifact_id": "artifact-1",
                                "review": {
                                    "disposition": "accepted",
                                    "rationale": "The crossing count partitions the line into at most n pieces.",
                                    "basis_artifact_ids": ["artifact-1"],
                                },
                            }
                        ],
                        "assumptions": ["Euclidean lines"],
                        "proof_obligations": ["Verify n=0"],
                        "verification_status": "convincing_unverified",
                        "basis_artifact_ids": ["artifact-1"],
                        "unresolved_objections": [],
                    },
                },
                "strategy_assessments": [
                    {
                        "strategy_id": "strategy-id",
                        "strategy_title": "Independent counterexample search",
                        "assessment": "productive",
                        "rationale": "The linked counterexample attempt clarified the boundary case.",
                        "basis_artifact_ids": ["artifact-1"],
                    }
                ],
                "strategy_title": "Independent counterexample search",
                "started_at": "2026-01-02T00:00:00Z",
                "artifacts": [
                    {
                        "note": "Unverified calculation",
                        "claim": "A < B & C",
                        "method": "Compute f(x_1)",
                        "assumptions": ["A&B", "x > 0"],
                        "evidence_status": "Provisional; not independently checked",
                        "skeptic_response": "The boundary case remains open.",
                        "objections": ["Missing proof"],
                        "coordinator_decision": "continue",
                        "open_obligations": ["Prove convergence"],
                        "next_question": "Can the bound be sharpened?",
                    }
                ],
                "terminal_reason": "budget_exhausted",
            }
        ],
        "agentic_runs": [
            {
                "run_id": "run-1",
                "started_at": "2026-01-03T00:00:00Z",
                "terminal": {
                    "status": "completed",
                    "summary": "Candidate retained for review; $R(n)=1+n(n+1)/2$ and $$R(0)=1$$.",
                },
                "steps": [
                    {
                        "index": 1,
                        "role": "strategy_explore",
                        "status": "completed",
                        "output": {
                            "approach": "Use an explicit recurrence.",
                            "mechanism": "Induction",
                            "evidence_boundary": "Finite checks do not prove the claim.",
                        },
                    }
                ],
                "history": [{"outcome": "present", "summary": "Ready for human review."}],
            }
        ],
    }


def test_unequal_metric_groups() -> None:
    # Exercise each longer group, either empty group, and historical no-metrics.
    # Row text includes the old delimiter to ensure it remains ordinary content.
    operational = [
        {"label": "Calls", "value": "2 completed"},
        {"label": "Last operational row", "value": "<script>ops</script> || input: 20"},
    ]
    quality = [
        {"label": "Verification", "value": "Unverified"},
        {"label": "Last quality row", "value": "Open obligation: x < 2"},
    ]
    for ops, research in (
        (operational, quality[:1]),
        (operational[:1], quality),
        (operational, []),
        ([], quality),
        ([], []),
    ):
        data = fixture()
        data["research_sessions"][0]["outcome"]["metrics"] = {
            "operational": ops,
            "research_quality": research,
        }
        plain, _ = render_report(data, "txt")
        html_report, _ = render_report(data, "html")
        assert isinstance(plain, str) and isinstance(html_report, str)
        for item in ops + research:
            value = (
                verification_label(data["research_sessions"][0]["outcome"]["solution_review"])
                if item["label"] == "Verification"
                else item["value"]
            )
            assert f"{item['label']}: {value}" in plain
            assert f"<dt>{item['label']}</dt>" in html_report
        assert ("Operational metrics" in plain) == bool(ops)
        assert ("Research-quality metrics" in plain) == bool(research)
        assert ("Operational metrics</h5>" in html_report) == bool(ops)
        assert ("Research-quality metrics</h5>" in html_report) == bool(research)
        if ops or research:
            header_end = html_report.index(
                "</header>", html_report.index('<article class="report-session">')
            )
            assert header_end < html_report.index("Outcome metrics</h4>")
        if len(ops) == 2:
            assert "&lt;script&gt;ops&lt;/script&gt; || input: 20" in html_report
        if len(research) == 2:
            assert "Open obligation: x &lt; 2" in html_report
        assert "<script>" not in html_report
        assert html_report.count('<dl class="report-outcome-metrics">') == bool(ops) + bool(
            research
        )


def test_report_retains_reviewed_argument_steps() -> None:
    data = fixture()
    data["research_sessions"][0]["outcome"]["solution_review"]["strategy_findings"] = [
        {
            "strategy_title": "Branch A",
            "status": "partial",
            "claim": "A partial bound.",
            "research_artifact_id": "artifact-1",
            "reasoning_steps": [
                {
                    "number": 1,
                    "title": "Partial lemma",
                    "argument": "The finite bound follows under the stated condition.",
                    "epistemic_status": "deduction",
                    "review": {
                        "disposition": "unresolved",
                        "rationale": "The other direction is missing.",
                        "objection": "No attainment argument.",
                    },
                }
            ],
            "objections": ["No attainment argument."],
            "open_obligations": ["Construct an attaining case."],
        },
        {
            "strategy_title": "Branch B",
            "status": "execution_failed",
            "execution_status": "failed",
            "failure_reason": "Provider timed out before a complete cycle.",
            "claim": "No research artifact was saved for this strategy.",
            "research_artifact_id": "",
            "research_artifact_ids": [],
            "reasoning_steps": [],
            "objections": [],
            "open_obligations": ["Provider timed out before a complete cycle."],
        },
    ]
    plain, _ = render_report(data, "txt")
    html_report, _ = render_report(data, "html")
    assert isinstance(plain, str) and isinstance(html_report, str)
    assert "Insertion recurrence" in plain
    assert "at most n pieces" in plain
    assert "Skeptic rationale: The crossing count" in plain
    assert "Insertion recurrence" in html_report
    assert "at most n pieces" in html_report
    assert "Branch A · partial" in plain
    assert "Branch B · execution_failed" in plain
    assert "Strategy execution status: failed" in plain
    assert "Provider timed out before a complete cycle." in plain
    assert "No attainment argument." in plain

    single_failure = fixture()
    single_failure["research_sessions"][0]["outcome"]["solution_review"]["strategy_findings"] = [
        {
            "strategy_title": "Only selected route",
            "status": "execution_failed",
            "execution_status": "failed",
            "failure_reason": "Provider unavailable.",
            "claim": "No research artifact was saved for this strategy.",
            "research_artifact_id": "",
            "research_artifact_ids": [],
            "reasoning_steps": [],
            "objections": [],
            "open_obligations": ["Provider unavailable."],
        }
    ]
    single_report, _ = render_report(single_failure, "txt")
    assert isinstance(single_report, str)
    assert "Only selected route · execution_failed" in single_report
    assert "Provider unavailable." in single_report


def test_context_manifest_is_reported() -> None:
    data = fixture()
    data["research_sessions"][0]["artifacts"][0]["skeptic_output"] = {
        "obligation_reviews": [
            {
                "obligation_id": "obligation-1",
                "status": "addressed",
                "basis_artifact_ids": ["artifact-1"],
                "basis_step_ids": [],
                "rationale": "The linked construction covers this case.",
            }
        ]
    }
    data["research_sessions"][0]["steps"] = [
        {
            "id": "step-1",
            "role": "skeptic",
            "context_manifest": {
                "selected_count": 2,
                "omitted_count": 8,
                "assembled_context_bytes": 12000,
                "sources": [
                    {
                        "source_ids": ["artifact-critical"],
                        "category": "counterexample_or_latest",
                        "reason": "explicitly unresolved obligation or marked counterexample",
                        "status": "selected",
                    },
                    {
                        "source_ids": ["artifact-old"],
                        "category": "history",
                        "reason": "lower priority; original retained in session",
                        "status": "omitted",
                    },
                ],
                "omitted_prior_session_findings": {
                    "count": 3,
                    "source_ids": ["prior-old"],
                    "reason": "bounded index",
                },
            },
        }
    ]
    report, _ = render_report(data, "txt")
    assert isinstance(report, str)
    for expected in (
        "Agent context selection",
        "2 selected, 8 current-session artifacts omitted",
        "artifact-critical",
        "artifact-old",
        "original retained in session",
        "Omitted prior-session findings: 3",
        "Obligation disposition: addressed · obligation-1",
        "model-reported, unverified",
    ):
        assert expected in report


def test_verification_presentation() -> None:
    for code, label in (
        ("incomplete", "Incomplete"),
        ("convincing_unverified", "Convincing but unverified"),
        ("unknown", "Unknown"),
        ("verified", "Reported verified; not independently checked by SIGMA"),
        ("unrecognized-legacy-value", "Unknown"),
        (None, "Not recorded"),
    ):
        for structured in (True, False):
            data = fixture()
            outcome = data["research_sessions"][0]["outcome"]
            review = outcome["solution_review"]
            if code is None:
                review.pop("verification_status")
            else:
                review["verification_status"] = code
            if not structured:
                review.pop("argument_steps")
            original = deepcopy(data)
            for format in ("txt", "html", "tex"):
                rendered, _ = render_report(data, format)
                assert isinstance(rendered, str)
                assert label in rendered
                # The old cached metric label cannot override the saved code.
                assert "Convincing, unverified" not in rendered
                if code != "convincing_unverified":
                    assert "Convincing but unverified" not in rendered
                if not structured:
                    assert "saved narrative is available" in rendered
            assert data == original  # reports never migrate or rewrite the archive


def test_computation_provenance_precedes_authored_claims() -> None:
    data = fixture()
    session = data["research_sessions"][0]
    session["outcome"]["conclusion"] = "The agent claims we measured an effect."
    original = deepcopy(data)

    # No saved execution must be stated before the author's confident prose.
    for output_format in ("txt", "html", "tex"):
        report, _ = render_report(data, output_format)
        assert isinstance(report, str)
        assert "No persisted Python/SageMath execution records" in report
        assert report.index("No persisted Python/SageMath execution records") < report.index(
            "The agent claims we measured an effect."
        )
    assert data == original

    success = {
        "id": "execution-completed",
        "runtime": "python",
        "status": "completed",
        "source": "print(42)",
        "stdout": "42",
    }
    failed = {
        "id": "execution-failed",
        "runtime": "sagemath",
        "status": "timeout",
        "source": "expensive_test()",
        "stderr": "Timed out",
    }
    session["artifacts"][0]["id"] = "artifact-source"
    session["artifacts"][0]["investigator_output"] = {"python_execution": success}
    session["steps"] = [
        {"id": "step-success", "output": {"python_execution": success}},
        {"id": "step-failure", "output": {"sage_execution": failed}},
    ]
    provenance = execution_provenance(session)
    assert len(provenance["records"]) == 2
    assert provenance["completed_count"] == 1
    assert provenance["other_count"] == 1
    completed = next(row for row in provenance["records"] if row["id"] == success["id"])
    assert completed["artifact_ids"] == ["artifact-source"]
    assert completed["step_ids"] == ["step-success"]
    assert completed["source_recorded"] and completed["output_recorded"]
    for output_format in ("txt", "html", "tex"):
        report, _ = render_report(data, output_format)
        assert isinstance(report, str)
        assert report.index("Recorded computation provenance") < report.index(
            "The agent claims we measured an effect."
        )
        assert "execution-completed" in report
        assert "execution-failed" in report
        assert "timeout" in report

    # An execution ID with inconsistent saved statuses is never counted as success.
    session["steps"].append(
        {"id": "step-conflict", "output": {"python_execution": {**success, "status": "failed"}}}
    )
    assert execution_provenance(session)["completed_count"] == 0
    session["steps"].append(
        {"id": "step-no-id", "output": {"python_execution": {"status": "completed"}}}
    )
    assert execution_provenance(session)["unidentified_count"] == 1


def main() -> None:
    test_cold_cache_collision_retries_once_without_provider_calls()
    test_tectonic_failure_hides_raw_output_but_records_backend_diagnostics()
    test_macos_report_fonts_verified_setup_and_read_only_staging()
    test_linux_report_fonts_reject_missing_corrupt_and_wrong_faces()
    test_report_layout_failure_categories_are_private_and_checkpoint_retry_is_local()
    test_cosmetic_style_warnings_are_reviewable()
    test_report_reversible_math_recovery()
    test_report_control_leq_recovery()
    test_report_font_failure_and_revision_roundtrip()
    test_pdf_compiler_unrecognized_error_never_echoes_manuscript()
    test_pdf_compiler_architecture_failure_is_classified_without_source_leak()
    test_computation_provenance_precedes_authored_claims()
    test_verification_presentation()
    test_unequal_metric_groups()
    test_context_manifest_is_reported()
    data = fixture()
    plain, plain_type = render_report(data, "txt")
    assert isinstance(plain, str)
    assert plain_type == "text/plain; charset=utf-8"
    for expected in (
        "Research type: Mathematics",
        "Research problem: Can we prove 50%? A & B; x_1 < x_2.",
        "Session #3",
        "### Partial finding",
        "The candidate remains unverified.",
        "Execution status: ended",
        "Outcome:",
        "Outcome metrics",
        "Operational metrics",
        "Model calls: 2 dispatched · 2 completed",
        "Research-quality metrics",
        "Verification: Convincing but unverified",
        "Solution claim: Candidate formula",
        "Claim scope: conditional",
        "Saved verification code: convincing_unverified",
        "Strategy Assessments",
        "Productive: The linked counterexample attempt clarified the boundary case.",
        "Claim: A < B & C",
        "Method: Compute f(x_1)",
        "Assumptions: A&B; x > 0",
        "Evidence status: Provisional; not independently checked",
        "Open obligations: Prove convergence",
        "Run run-1",
        "Finite checks do not prove the claim.",
    ):
        assert expected in plain
    legacy_data = fixture()
    del legacy_data["research_sessions"][0]["outcome"]["solution_review"]["verification_status"]
    legacy_report, _ = render_report(legacy_data, "txt")
    assert isinstance(legacy_report, str)
    assert "Saved verification code:" not in legacy_report
    assert "Difficulty:" not in plain
    data["project"]["difficulty"] = "easy"
    plain_with_difficulty, _ = render_report(data, "txt")
    assert isinstance(plain_with_difficulty, str)
    assert "Difficulty: Easy" in plain_with_difficulty

    html_report, html_type = render_report(data, "html")
    assert isinstance(html_report, str)
    assert html_type == "text/html; charset=utf-8"
    assert "<script>alert" not in html_report
    assert "&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;" in html_report
    assert "&lt;pre&gt;" not in html_report
    assert '<dl class="report-outcome-metrics">' in html_report
    assert "report-outcome-metrics-table" not in html_report
    assert "2 dispatched · 2 completed" in html_report
    assert (
        "<h1>Riemann &lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt; &amp; proof</h1>"
        in html_report
    )
    assert '<header class="report-header">' in html_report
    assert '<section class="report-section">' in html_report
    assert '<h2 class="report-heading">Research sessions</h2>' in html_report
    assert '<article class="report-session">' in html_report
    assert '<h3 class="report-record-heading">Session #3</h3>' in html_report
    assert "The candidate remains unverified." in html_report
    assert '<h4 class="report-subheading">Strategy Assessments</h4>' in html_report
    assert html_report.index("Session #3</h3>") < html_report.index("Strategy Assessments</h4>")
    assert html_report.index("Strategy Assessments</h4>") < html_report.index(
        '<table class="report-assessment-table">'
    )
    assert '<dl class="report-session-meta">' in html_report
    assert (
        '<div class="report-session-fact"><dt>Execution status</dt><dd class="report-session-value report-status-ended">ended</dd></div>'
        in html_report
    )
    assert (
        '<div class="report-session-fact"><dt>Outcome</dt><dd class="report-session-value report-outcome-mixed">mixed</dd></div>'
        in html_report
    )
    assert html_report.index("</dl>") < html_report.index("Solution claim:")
    assert html_report.index('<article class="report-session">') < html_report.index(
        "Strategy Assessments</h4>"
    )
    assert '<table class="report-assessment-table">' in html_report
    assert ".report-assessment-table col:nth-child(3){width:44%}" in html_report
    assert "@media(max-width:640px)" in html_report and "@media print" in html_report
    assert '<math class="report-math"' in html_report and "R(n)=1+n(n+1)/2" in html_report
    assert 'display="block"' in html_report and "R(0)=1" in html_report
    assert "<script>" not in html_report and "<pre>" not in html_report

    latex, latex_type = render_report(data, "tex")
    assert isinstance(latex, str)
    assert latex_type == "application/x-tex; charset=utf-8"
    assert latex.startswith("% Generated by SIGMA")
    assert r"\documentclass[11pt]{article}" in latex
    assert r"\author{SIGMA Research Record}" in latex
    assert (
        r"\begin{quote}\small In the future we plan on using AI to produce a typical academic paper based on the results of the research.\end{quote}"
        in latex
    )
    assert r"\section{Research sessions}" in latex
    assert r"\subsection{Session \#3}" in latex
    assert (
        r"\begin{description}[style=nextline,font=\normalfont\bfseries,leftmargin=0pt,labelsep=0pt]"
        in latex
    )
    assert r"\item[Execution status] ended" in latex
    assert r"\subsubsection*{Strategy assessments}" in latex
    assert r"\begin{longtable}{>{\raggedright\arraybackslash}p{.16\linewidth}" in latex
    assert r"\paragraph{Artifact 1 · Unverified calculation}" in latex
    assert latex.index(r"\subsection{Session \#3}") < latex.index(
        r"\subsubsection*{Strategy assessments}"
    )
    assert r"$R(n)=1+n(n+1)/2$" in latex
    assert r"\[R(0)=1\]" in latex
    for escaped in (r"\&", r"\_", r"\textbackslash{}", r"\textless{}", r"\textgreater{}"):
        assert escaped in latex
    assert latex.count(r"\end{document}") == 1
    assert r"\write18" not in latex
    assert "<script>" not in latex
    try:
        render_report(data, "md")
    except ValueError:
        pass
    else:
        raise AssertionError("unsupported format was accepted")

    empty = fixture()
    empty["research_sessions"] = []
    empty["agentic_runs"] = []
    empty["project"]["strategies"] = []
    empty_report, _ = render_report(empty, "txt")
    assert isinstance(empty_report, str)
    assert "No strategies are recorded." in empty_report
    assert "No research sessions are recorded." in empty_report
    assert "No agentic runs are recorded." in empty_report

    with TemporaryDirectory(prefix="sigma-report-") as temporary:
        path = Path(temporary) / "empty.sigma"
        initialize_project(path, "Empty report", "No saved research yet.")
        create_strategy(path, "Saved sample strategy", "Record a concrete mathematical approach.")
        audit_before = export_project_view(str(path))
        with TestClient(app) as client:
            # Legacy directory projects must export as complete, importable JSON bundles.
            from sigma.project_transfer import export_project

            downloaded = client.get("/api/projects/download", params={"path": str(path)})
            assert downloaded.status_code == 200, downloaded.text
            assert downloaded.json() == json.loads(export_project(path))
            assert "application/json" in downloaded.headers["content-type"]
            for output_format, mime in (
                ("txt", "text/plain"),
                ("html", "text/html"),
                ("tex", "application/x-tex"),
            ):
                response = client.get(
                    "/api/projects/export/report",
                    params={"path": str(path), "format": output_format},
                )
                assert response.status_code == 200 and mime in response.headers["content-type"]
                assert response.text
            old_tectonic = os.environ.get("SIGMA_TECTONIC")
            os.environ["SIGMA_TECTONIC"] = "sigma-missing-tectonic-a1771"
            try:
                pdf_response = client.get(
                    "/api/projects/export/report", params={"path": str(path), "format": "pdf"}
                )
                assert pdf_response.status_code == 400
                assert "Install Tectonic" in pdf_response.json()["error"]
            finally:
                if old_tectonic is None:
                    os.environ.pop("SIGMA_TECTONIC", None)
                else:
                    os.environ["SIGMA_TECTONIC"] = old_tectonic
                if output_format == "txt":
                    assert "Saved sample strategy" in response.text
                    assert "Record a concrete mathematical approach." in response.text
            invalid = client.get(
                "/api/projects/export/report", params={"path": str(path), "format": "md"}
            )
            assert invalid.status_code == 400
        assert export_project_view(str(path)) == audit_before
    print("PASS empty and populated reports, lifecycle/outcome distinction, UTF-8 and escaping")
    print("PASS report API formats and unchanged Project Audit export")


def test_pdf_compiler_architecture_failure_is_classified_without_source_leak() -> None:
    """An incompatible binary is a compiler problem, not a bad manuscript."""
    import errno

    diagnostics: list[str] = []
    with (
        TemporaryDirectory() as root,
        patch("sigma.project_reports.shutil.which", return_value="/usr/local/bin/tectonic"),
        patch(
            "sigma.project_reports.subprocess.run",
            side_effect=OSError(errno.ENOEXEC, "Exec format error"),
        ),
        patch.dict(os.environ, {"SIGMA_STATE_DIR": root}),
    ):
        try:
            _compile_pdf("PRIVATE AUTHORS' MANUSCRIPT", diagnostics=diagnostics)
        except RuntimeError as exc:
            assert "compiler could not start" in str(exc).lower()
            assert "PRIVATE AUTHORS" not in str(exc)
        else:
            raise AssertionError("An unexecutable Tectonic binary must fail with a safe error")
    assert diagnostics == ["Tectonic could not start; verify the backend compiler architecture."]


if __name__ == "__main__":
    main()
