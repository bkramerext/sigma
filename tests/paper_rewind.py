"""Provider-free checks for immutable Paper restart from saved publication boundaries."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
from uuid import uuid4

from sigma import api, paper_restyle, paper_rewind, papers, project_transfer
from sigma.projects import ProjectError, initialize_project


class SavedPaperRewindTests(TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = str(Path(temporary.name) / "rewind.sigma")
        self.view = initialize_project(
            self.path, "Checkpoint test", "What can an immutable manuscript prove?"
        )
        package, digest = papers._snapshot(self.path)
        self.paper_id = uuid4().hex
        ref = package["sources"][0]["id"]
        draft = papers.PaperDraft.model_validate(
            {
                "title": "A published test manuscript",
                "abstract": "This paper records a bounded, fixture-only investigation of the saved evidence, avoiding any assertion that its conclusions constitute independent verification.",
                "abstract_claim_ids": ["C1"],
                "problem_framing": ["The question is bounded."],
                "problem_framing_claim_ids": ["C1"],
                "methods": ["Inspect the frozen evidence."],
                "methods_claim_ids": ["C1"],
                "claims": [
                    {
                        "id": "C1",
                        "statement": "The source has a research question.",
                        "status": "established",
                        "evidence_refs": [ref],
                        "reasoning": "The question is in the evidence.",
                    }
                ],
                "sections": [
                    {"heading": "Finding", "paragraphs": ["Test output"], "claim_ids": ["C1"]}
                ],
                "limitations": ["This is only a fixture."],
                "open_obligations": [],
                "conclusions": ["The source is saved."],
                "conclusion_claim_ids": ["C1"],
                "validation_warnings": [],
            }
        )
        original = {
            "schema_version": 1,
            "paper_id": self.paper_id,
            "project_id": self.view.project.id,
            "created_at": papers._now(),
            "snapshot_sha256": digest,
            "snapshot": package,
            "draft": draft.model_dump(),
            "validation_warnings": [],
            "generation": {
                "long_form": True,
                "include_diagrams": False,
                "writing_sources": [
                    {
                        "url": "https://example.org/publication-standards",
                        "excerpt": "Fixture editorial standards.",
                        "sha256": "a" * 64,
                        "title": "Fixture standards",
                    }
                ],
                "writing_source_selection": "saved-publication",
                "writing_source_diagnostics": {
                    "configured_count": 3,
                    "snapshot_omitted_count": 0,
                    "filtered_or_capped_count": 0,
                    "references": [
                        {
                            "url": "https://example.org/publication-standards",
                            "status": "selected_bounded_excerpt",
                        },
                        {"url": "https://example.org/denied", "status": "access_denied"},
                        {"url": "https://example.org/omitted", "status": "omitted_selection_limit"},
                    ],
                },
            },
        }
        pdf = (Path(__file__).parent / "fixtures/sigma-valid-sample-paper.pdf").read_bytes()
        papers._save(self.path, original, pdf)
        self.pdf = pdf
        self.record_bytes = (
            papers._paper_dir(self.path, create=False) / f"{self.paper_id}.json"
        ).read_bytes()
        self.binding = {"identity": "fixture-account", "mode": "api_key"}
        self.config = {
            "available": True,
            "model": "gpt-6-luna",
            "reasoning_effort": "medium",
        }

    def _new(self, stage: str, *, source_hash: str | None = None) -> dict:
        return asyncio.run(
            paper_rewind.create(
                self.path,
                self.paper_id,
                self.view.project.id,
                source_hash or hashlib.sha256(self.pdf).hexdigest(),
                stage,
                auth=self.binding,
                config=self.config,
            )
        )

    def test_restyle_preserves_archived_manuscript_and_is_idempotent(self) -> None:
        source = papers._read_one(self.path, self.paper_id)
        source["paper_id"] = uuid4().hex
        source["paper_version"] = None
        source["tex_source"] = (
            r"\documentclass[11pt]{article}"
            + "\n"
            + r"\begin{document}"
            + "\n"
            + r"Accepted manuscript. \(x^2\)."
            + "\n"
            + r"\end{document}"
            + "\n"
        )
        original_tex = source["tex_source"]
        attempt = {
            "provider": "vertex",
            "model": "gemini-fixture",
            "effort": "high",
            "attempt_id": "proofread-fixture",
        }
        source["generation"]["proofreading_completed_attempts"] = {"2": attempt}
        source["generation"]["provider_calls_lifetime_total"] = 2
        papers._save(self.path, source, self.pdf)
        source_id = source["paper_id"]
        original = papers._read_one(self.path, source_id)
        request = uuid4().hex
        with (
            patch.object(papers, "_compile_pdf", return_value=self.pdf) as compiler,
            patch.object(papers, "_pdf_text_bounds_diagnostics", return_value=(1, [])),
            patch.object(papers, "_provider_structured", side_effect=AssertionError("paid call")),
        ):
            args = (
                self.path,
                source_id,
                self.view.project.id,
                original["pdf_sha256"],
                original["snapshot_sha256"],
                "report",
                request,
            )
            result = asyncio.run(paper_restyle.create(*args))
            self.assertTrue(result["created"])
            replay = asyncio.run(paper_restyle.create(*args))
            self.assertFalse(replay["created"])
            self.assertEqual(compiler.call_count, 1)
            saved = papers.get_paper(self.path, request)
            self.assertEqual(saved["draft"], original["draft"])
            self.assertEqual(saved["snapshot_sha256"], original["snapshot_sha256"])
            self.assertEqual(saved["generation"]["restyle_origin"]["provider_calls_attempted"], 0)
            self.assertEqual(saved["generation"]["proofreading_completed_attempts"], {"2": attempt})
            self.assertFalse(saved["generation"]["automatically_score_paper"])
            self.assertIsNone(saved["score"])
            academic = uuid4().hex
            asyncio.run(
                paper_restyle.create(
                    self.path,
                    request,
                    self.view.project.id,
                    saved["pdf_sha256"],
                    saved["snapshot_sha256"],
                    "academic",
                    academic,
                )
            )
            self.assertEqual(papers.get_paper(self.path, academic)["tex_source"], original_tex)
            self.assertEqual(compiler.call_count, 2)
        self.assertEqual(papers._read_one(self.path, source_id), original)
        self.assertEqual(papers.get_pdf(self.path, source_id), self.pdf)

    def test_presentation_default_is_not_frozen_evidence(self) -> None:
        from sigma import project_types

        exported = api.export_project_view(self.path)
        original = dict(exported["project"])
        builtin = project_types.get_type("physics")
        assert builtin is not None
        metadata = builtin.record()
        metadata.pop("publication_style_default", None)
        original.update(investigation_type="physics", project_type_snapshot=metadata)
        with patch.object(
            api, "export_project_view", return_value={**exported, "project": original}
        ):
            before = papers._snapshot(self.path)
        for style in ("academic", "report"):
            changed = {
                **original,
                "project_type_snapshot": {**metadata, "publication_style_default": style},
            }
            with patch.object(
                api, "export_project_view", return_value={**exported, "project": changed}
            ):
                self.assertEqual(papers._snapshot(self.path), before)

    def test_restyle_rejects_missing_glyph_diagnostic(self) -> None:
        def compiler(tex: str, **kwargs: object) -> bytes:
            diagnostics = kwargs["diagnostics"]
            assert isinstance(diagnostics, list)
            diagnostics.append("Missing character: fixture")
            return self.pdf

        with (
            patch.object(papers, "_compile_pdf", side_effect=compiler),
            patch.object(papers, "_pdf_text_bounds_diagnostics", return_value=(1, [])),
            self.assertRaisesRegex(ProjectError, "glyph warnings"),
        ):
            asyncio.run(paper_restyle.compile_style("canonical", "academic"))

    def test_admission_settings_survive_queue_and_interruption(self) -> None:
        first, second = uuid4().hex, uuid4().hex
        with papers.paper_run_scope(first):
            settings = papers.admission_settings(
                self.path,
                {
                    "publication_style": "report",
                    "include_diagrams": False,
                    "editorial_attention": "local",
                    "include_claim_details": True,
                },
            )
            papers._write_queue_status(
                self.path, "queued", papers._now(), admitted_settings=settings
            )
            progress = papers.progress_status(self.path)
            assert progress is not None
            self.assertEqual(progress["admitted_settings"], settings)
            self.assertEqual(settings["publication_style"], "report")
            self.assertFalse(settings["include_diagrams"])
            self.assertTrue(settings["include_claim_details"])
            papers._write_queue_status(
                self.path, "cancelled", papers._now(), admitted_settings=settings
            )
            progress = papers.progress_status(self.path)
            assert progress is not None
            self.assertEqual(progress["admitted_settings"], settings)
        with papers.paper_run_scope(second):
            other = papers.admission_settings(self.path, {"publication_style": "academic"})
            self.assertEqual(other["publication_style"], "academic")
            self.assertTrue(other["include_diagrams"])
            self.assertIsNone(papers._read_queue_status(self.path))

    def test_duplicate_submission_cannot_replace_admitted_editorial_attention(self) -> None:
        async def exercise() -> None:
            async def waiting() -> dict:
                await asyncio.Event().wait()
                return {}

            with papers.paper_run_scope(uuid4().hex):
                first = asyncio.create_task(waiting())
                second = asyncio.create_task(waiting())
                try:
                    local = papers.admission_settings(self.path, {"editorial_attention": "local"})
                    papers.register_submission(self.path, first, admitted_settings=local)
                    document = papers.admission_settings(
                        self.path, {"editorial_attention": "document"}
                    )
                    with self.assertRaisesRegex(ProjectError, "already active or queued"):
                        papers.register_submission(self.path, second, admitted_settings=document)
                    receipt = papers._read_queue_status(self.path)
                    assert receipt is not None
                    self.assertEqual(receipt["admitted_settings"]["editorial_attention"], "local")
                    self.assertEqual(receipt["status"], "queued")
                finally:
                    first.cancel()
                    second.cancel()
                    await asyncio.gather(first, second, return_exceptions=True)

        asyncio.run(exercise())

    def test_missing_report_fonts_reject_before_reservation_or_dispatch(self) -> None:
        body = api.PaperGenerateRequest(
            path=self.path,
            expected_project_id=self.view.project.id,
            expected_binding=self.binding["identity"],
            expected_snapshot_sha256=papers._snapshot(self.path)[1],
            publication_style="report",
        )
        with (
            patch.object(api, "require_cloud_inference_binding", return_value=None),
            patch.object(api.cloud_workspaces, "current", return_value=None),
            patch.object(api.project_collaboration, "reserve_paper_draft") as reserve,
            patch.object(api.project_collaboration, "reserve_execution_run") as reserve_run,
            patch.object(papers, "_generate_impl") as dispatch,
            patch(
                "sigma.report_fonts.require_fonts",
                side_effect=ProjectError("Required Report fonts are missing; run ./sigma setup."),
            ) as require,
        ):
            with self.assertRaisesRegex(ProjectError, "Required Report fonts"):
                asyncio.run(
                    api.paper_generate_view(body, api.Request({"type": "http", "app": api.app}))
                )
            reserve.assert_not_called()
            reserve_run.assert_not_called()
            dispatch.assert_not_called()
            self.assertIsNone(papers._read_queue_status(self.path))
            self.assertIsNone(papers._load_work(self.path))
            with self.assertRaisesRegex(ProjectError, "Required Report fonts"):
                asyncio.run(papers.generate(self.path, publication_style="report"))
            dispatch.assert_not_called()
            self.assertEqual(require.call_count, 2)
            papers.require_publication_fonts(self.path, "academic")
            self.assertEqual(require.call_count, 2)

    def test_production_tex_report_roundtrip(self) -> None:
        from sigma import paper_publication_template

        source = papers.get_paper(self.path, self.paper_id)
        draft = papers.PaperDraft.model_validate(source["draft"])
        canonical = papers._tex(draft, [], source["snapshot_sha256"], math_style=True)
        styled = paper_publication_template.render_tex(canonical, "report")
        self.assertEqual(paper_publication_template.canonical_tex(styled, "report"), canonical)
        self.assertTrue(styled.startswith(r"\PassOptionsToPackage{table}{xcolor}"))
        self.assertIn(draft.title, styled)
        self.assertNotEqual(
            paper_publication_template.render_key(canonical, "report"),
            paper_publication_template.render_key(canonical, "academic"),
        )

    def test_publication_style_checkpoint_roundtrip_and_restart(self) -> None:
        with papers.paper_run_scope(uuid4().hex):
            self._new("typesetting")
            work = papers._load_work(self.path)
            assert work is not None
            work["publication_style"] = "report"
            work["progress"]["publication_style"] = "report"
            papers._save_work(self.path, work)
            loaded = papers._load_work(self.path)
            assert loaded is not None
            self.assertEqual(loaded["publication_style"], "report")
            self.assertEqual(loaded["progress"]["publication_style"], "report")
            progress = papers.progress_status(self.path)
            assert progress is not None
            self.assertEqual(progress["publication_style"], "report")
            self.assertEqual(papers._admitted_publication_style(loaded, None), "report")
            self.assertEqual(papers._admitted_publication_style(loaded, "academic"), "academic")
            self.assertEqual(
                papers._admitted_publication_style(
                    {**loaded, "published_paper_id": self.paper_id}, "academic"
                ),
                "report",
            )
            loaded["progress"].pop("publication_style")
            papers._save_work(self.path, loaded)
            self.assertIsNotNone(papers._load_work(self.path))
            loaded["progress"]["publication_style"] = "invalid"
            papers._save_work(self.path, loaded)
            with self.assertRaisesRegex(ProjectError, "progress checkpoint"):
                papers._load_work(self.path)

    def test_api_accepts_real_validation_restart_stage(self) -> None:
        request = api.PaperRewindRequest(
            path=self.path,
            expected_project_id=self.view.project.id,
            expected_binding=self.binding["identity"],
            source_pdf_sha256=hashlib.sha256(self.pdf).hexdigest(),
            expected_snapshot_sha256=papers._snapshot(self.path)[1],
            stage="validation",
            confirm_restart=True,
            run_id=uuid4().hex,
        )
        self.assertEqual(request.stage, "validation")

    def test_archived_rewind_retains_authoring_receipts_not_new_call_charges(self) -> None:
        record = papers._read_one(self.path, self.paper_id)
        self.paper_id = uuid4().hex
        record["paper_id"] = self.paper_id
        record["paper_version"] = None
        attempt = {
            "provider": "vertex",
            "model": "fixture-gemini",
            "effort": "high",
            "attempt_id": "authoring-fixture",
        }
        record["generation"]["section_attempts"] = {"1": attempt, "²": attempt}
        record["generation"]["proofreading_completed_attempts"] = {"2": attempt}
        record["generation"]["provider_calls_lifetime_total"] = 2
        papers._save(self.path, record, self.pdf)
        with papers.paper_run_scope(uuid4().hex):
            self._new("typesetting")
            work = papers._load_work(self.path)
            assert work is not None
            self.assertEqual(work["provider_calls_total"], 0)
            self.assertEqual(
                work["inherited_authoring_provenance"],
                {"source_paper_id": self.paper_id, "section_attempts": {"1": attempt}},
            )
            self.assertNotIn("proofreading_completed_attempts", work)
        with papers.paper_run_scope(uuid4().hex):
            self._new("writing")
            work = papers._load_work(self.path)
            assert work is not None
            self.assertNotIn("inherited_authoring_provenance", work)

    def test_typesetting_uses_frozen_evidence_and_validated_manuscript(self) -> None:
        options = paper_rewind.describe(self.path, self.paper_id, self.view.project.id)
        self.assertEqual(
            [option["id"] for option in options["stages"]],
            ["started", "writing", "validation", "typesetting"],
        )
        with papers.paper_run_scope(uuid4().hex):
            first = self._new("typesetting")
            self.assertTrue(first["created"])
            saved = papers._load_work(self.path)
            self.assertIsNotNone(saved)
            assert saved is not None
            self.assertIn("validated_draft", saved)
            self.assertEqual(saved["provider_calls"], 0)
            self.assertEqual(saved["snapshot_sha256"], options["snapshot_sha256"])
            self.assertEqual(saved["rewind_origin"]["paper_id"], self.paper_id)
            self.assertFalse(saved["include_diagrams"])
            self.assertEqual(saved["writing_source_selection"], "saved-publication")
            self.assertEqual(saved["writing_sources"][0]["excerpt"], "Fixture editorial standards.")
            self.assertEqual(
                saved["writing_source_diagnostics"]["references"],
                [
                    {
                        "url": "https://example.org/publication-standards",
                        "status": "selected_bounded_excerpt",
                    },
                    {"url": "https://example.org/denied", "status": "access_denied"},
                    {"url": "https://example.org/omitted", "status": "omitted_selection_limit"},
                ],
            )
            self.assertEqual(saved["progress"]["status"], "paused")
            self.assertIn("ready to resume", saved["progress"]["detail"])
            self.assertEqual(saved["progress"]["stage"], "proofreading")
            progress = papers.progress_status(self.path)
            self.assertIsNotNone(progress)
            assert progress is not None
            self.assertEqual(progress["status"], "interrupted")
            second = self._new("typesetting")
            self.assertFalse(second["created"])
            next_work = papers._load_work(self.path)
            self.assertIsNotNone(next_work)
            assert next_work is not None
            self.assertEqual(next_work["validated_draft"], saved["validated_draft"])
        self.assertEqual(
            (papers._paper_dir(self.path, create=False) / f"{self.paper_id}.json").read_bytes(),
            self.record_bytes,
        )
        self.assertEqual(papers.get_pdf(self.path, self.paper_id), self.pdf)

    def test_published_editorial_revision_restarts_from_archived_manuscript(self) -> None:
        record_path = papers._paper_dir(self.path, create=False) / f"{self.paper_id}.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["generation"]["editorial_stage_version"] = 1
        record["generation"]["editorial_attention"] = "document"
        record["generation"]["optional_stages"] = {"editorial_revision": "failed"}
        record_path.write_text(json.dumps(record), encoding="utf-8")
        failed_options = paper_rewind.describe(self.path, self.paper_id, self.view.project.id)
        self.assertIn("editorial_revision", [item["id"] for item in failed_options["stages"]])
        record["generation"]["optional_stages"] = {}
        record_path.write_text(json.dumps(record), encoding="utf-8")

        options = paper_rewind.describe(self.path, self.paper_id, self.view.project.id)
        self.assertIn("editorial_revision", [item["id"] for item in options["stages"]])
        request = api.PaperRewindRequest(
            path=self.path,
            expected_project_id=self.view.project.id,
            expected_binding=self.binding["identity"],
            source_pdf_sha256=hashlib.sha256(self.pdf).hexdigest(),
            expected_snapshot_sha256=papers._snapshot(self.path)[1],
            stage="editorial_revision",
            confirm_restart=True,
            run_id=uuid4().hex,
        )
        self.assertEqual(request.stage, "editorial_revision")
        with papers.paper_run_scope(uuid4().hex):
            result = self._new("editorial_revision")
            self.assertEqual(result["stage"], "editorial_revision")
            saved = papers._load_work(self.path)
            self.assertIsNotNone(saved)
            assert saved is not None
            self.assertEqual(saved["progress"]["stage"], "editorial_revision")
            self.assertEqual(saved["editorial_restart_draft"], record["draft"])
            self.assertEqual(papers._unfinished_resume_stage(saved), "editorial_revision")
            self.assertEqual(saved["provider_calls"], 0)
            self.assertNotIn("editorial_revision", saved.get("optional_stages", {}))
            admitted = papers.preflight(
                self.path,
                expected_project_id=self.view.project.id,
                expected_binding=self.binding["identity"],
                mode=self.binding["mode"],
                model=self.config["model"],
                reasoning_effort=self.config["reasoning_effort"],
            )
            self.assertTrue(admitted["resume_available"], admitted)
            self.assertLessEqual(
                admitted["provider_calls_remaining"],
                papers.MAX_PROOFREAD_CALLS + papers.paper_editorial_revision.MAX_ATTEMPTS,
            )
            self.assertEqual(
                admitted["maximum_restart_provider_calls"],
                papers.MAX_PROOFREAD_CALLS + papers.paper_editorial_revision.MAX_ATTEMPTS,
            )
        self.assertEqual(papers.get_paper(self.path, self.paper_id)["draft"], record["draft"])
        self.assertEqual(papers.get_pdf(self.path, self.paper_id), self.pdf)

    def test_imported_paper_preserves_original_guidance_dispositions(self) -> None:
        original = papers._read_one(self.path, self.paper_id)
        exported = json.loads(project_transfer.export_project(self.path))
        destination = Path(self.path).with_name("imported.sigma")
        project_transfer.import_project(exported, destination)
        imported = papers._read_one(str(destination), self.paper_id)
        self.assertEqual(
            imported["generation"]["writing_source_diagnostics"],
            original["generation"]["writing_source_diagnostics"],
        )
        self.assertEqual(
            imported["generation"]["writing_sources"],
            original["generation"]["writing_sources"],
        )

    def test_started_restart_reuses_frozen_evidence_without_downstream_work(self) -> None:
        with papers.paper_run_scope(uuid4().hex):
            result = self._new("started")
            self.assertTrue(result["created"])
            work = papers._load_work(self.path)
            self.assertIsNotNone(work)
            assert work is not None
            self.assertEqual(work["rewind_origin"]["stage"], "started")
            self.assertEqual(work["snapshot_sha256"], papers._snapshot(self.path)[1])
            self.assertIn("frozen_package", work)
            self.assertEqual(work["progress"]["stage"], "queued")
            self.assertEqual(work["progress"]["status"], "paused")
            admitted = papers.preflight(
                self.path,
                expected_project_id=self.view.project.id,
                expected_binding=self.binding["identity"],
                mode=self.binding["mode"],
                model=self.config["model"],
                reasoning_effort=self.config["reasoning_effort"],
            )
            self.assertTrue(admitted["resume_available"], admitted)
            self.assertNotIn("validated_draft", work)
            self.assertNotIn("plan", work)
            self.assertEqual(work["evidence_notes"], [])
            self.assertEqual(work["provider_calls"], 0)
        self.assertEqual(
            (papers._paper_dir(self.path, create=False) / f"{self.paper_id}.json").read_bytes(),
            self.record_bytes,
        )
        self.assertEqual(papers.get_pdf(self.path, self.paper_id), self.pdf)

    def test_legacy_rewind_new_authorship_freezes_guide_without_rewriting_source(self) -> None:
        original = papers.get_paper(self.path, self.paper_id, include_tex=False)
        legacy = {
            key: value for key, value in original["snapshot"].items() if key != "editorial_guide"
        }
        legacy_digest = hashlib.sha256(papers._json(legacy)).hexdigest()
        legacy_id = uuid4().hex
        record = {
            "schema_version": 1,
            "paper_id": legacy_id,
            "project_id": self.view.project.id,
            "created_at": papers._now(),
            "snapshot_sha256": legacy_digest,
            "snapshot": legacy,
            "draft": original["draft"],
            "validation_warnings": [],
            "generation": original["generation"],
        }
        papers._save(self.path, record, self.pdf)
        for stage in ("started", "writing", "validation", "typesetting"):
            with papers.paper_run_scope(uuid4().hex):
                result = asyncio.run(
                    paper_rewind.create(
                        self.path,
                        legacy_id,
                        self.view.project.id,
                        hashlib.sha256(self.pdf).hexdigest(),
                        stage,
                        auth=self.binding,
                        config=self.config,
                        expected_snapshot_sha256=legacy_digest,
                    )
                )
                work = papers._load_work(self.path)
                assert work is not None
                self.assertEqual(work["provider_calls"], 0)
                self.assertEqual(result["snapshot_sha256"], work["snapshot_sha256"])
                if stage in {"started", "writing"}:
                    frozen = work["frozen_package"]
                    self.assertEqual(
                        frozen["editorial_guide_source_snapshot_sha256"], legacy_digest
                    )
                    self.assertEqual(
                        frozen["editorial_guide"], original["snapshot"]["editorial_guide"]
                    )
                    self.assertNotEqual(work["snapshot_sha256"], legacy_digest)
                else:
                    self.assertEqual(work["frozen_package"], legacy)
                    self.assertEqual(work["snapshot_sha256"], legacy_digest)
        self.assertEqual(papers.get_paper(self.path, legacy_id)["snapshot"], legacy)
        self.assertEqual(papers.get_pdf(self.path, legacy_id), self.pdf)

        # Round-trip the actual archived paper through the supported bundle import.
        from sigma.project_bundle import import_independent_bundle, restore, snapshot

        destination = Path(self.path).parent / "restored.sigma"
        restore(snapshot(Path(self.path)), destination)
        restored = papers.get_paper(str(destination), self.paper_id, include_tex=False)
        self.assertEqual(restored["snapshot"], original["snapshot"])
        self.assertEqual(restored["snapshot_sha256"], original["snapshot_sha256"])
        self.assertEqual(papers.get_pdf(str(destination), self.paper_id), self.pdf)
        self.assertEqual(papers.get_paper(str(destination), legacy_id)["snapshot"], legacy)

        imported = destination.parent / "independent.json"
        import_independent_bundle(snapshot(Path(self.path)), imported)
        imported_paper = papers.get_paper(str(imported), self.paper_id, include_tex=False)
        self.assertNotEqual(imported_paper["project_id"], self.view.project.id)
        self.assertEqual(
            imported_paper["snapshot"]["editorial_guide"],
            original["snapshot"]["editorial_guide"],
        )
        self.assertEqual(papers.get_pdf(str(imported), self.paper_id), self.pdf)
        # The derived rewind snapshots are also present in the copied archive.
        from sigma.project_bundle import list_files

        archive_names = [
            name for name in list_files(imported) if name.startswith("artifacts/papers/snapshots/")
        ]
        imported_packages = [
            papers._load_frozen_snapshot(
                str(imported),
                Path(name).name.removesuffix(".json.zlib"),
                imported_paper["project_id"],
            )
            for name in archive_names
        ]
        derived = [
            package
            for package in imported_packages
            if "editorial_guide_source_snapshot_sha256" in package
        ]
        self.assertTrue(derived)
        for package in derived:
            self.assertEqual(package["editorial_guide"], original["snapshot"]["editorial_guide"])

    def test_validation_restart_rechecks_draft_without_ai_dispatch(self) -> None:
        with papers.paper_run_scope(uuid4().hex):
            result = self._new("validation")
            self.assertTrue(result["created"])
            work = papers._load_work(self.path)
            self.assertIsNotNone(work)
            assert work is not None
            self.assertEqual(work["progress"]["stage"], "validation")
            self.assertFalse(work["rewind_validation_done"])
            self.assertEqual(work["provider_calls"], 0)
            self.assertNotIn("proofread_ready", work)
            original = work["validated_draft"]
            checked, warnings = papers._revalidate_rewind_manuscript(work, work["frozen_package"])
            self.assertTrue(work["rewind_validation_done"])
            self.assertEqual(checked.model_dump(), original)
            self.assertEqual(work["validated_warnings"], warnings)
            self.assertEqual(work["provider_calls"], 0)
            self.assertNotIn("proofread_ready", work)
            papers._save_work(self.path, work)
            recovered = papers._load_work(self.path)
            self.assertIsNotNone(recovered)
            assert recovered is not None
            self.assertTrue(recovered["rewind_validation_done"])
            with self.assertRaisesRegex(ProjectError, "unavailable"):
                papers._revalidate_rewind_manuscript(work, work["frozen_package"])
        self.assertEqual(
            (papers._paper_dir(self.path, create=False) / f"{self.paper_id}.json").read_bytes(),
            self.record_bytes,
        )

    def test_invalid_restart_validation_marker_is_rejected(self) -> None:
        with papers.paper_run_scope(uuid4().hex):
            self._new("validation")
            work = papers._load_work(self.path)
            self.assertIsNotNone(work)
            assert work is not None
            work["rewind_validation_done"] = "true"
            papers._save_work(self.path, work)
            with self.assertRaisesRegex(ProjectError, "validation marker"):
                papers._load_work(self.path)

    def test_writing_restart_cannot_mutate_published_paper(self) -> None:
        with papers.paper_run_scope(uuid4().hex):
            self._new("writing")
            work = papers._load_work(self.path)
            self.assertIsNotNone(work)
            assert work is not None
            self.assertNotIn("validated_draft", work)
            self.assertEqual(work["rewind_origin"]["stage"], "writing")
            admitted = papers.preflight(
                self.path,
                expected_project_id=self.view.project.id,
                expected_binding=self.binding["identity"],
                mode=self.binding["mode"],
                model=self.config["model"],
                reasoning_effort=self.config["reasoning_effort"],
            )
            self.assertTrue(admitted["resume_available"], admitted)
            self.assertTrue(admitted["checkpoint_exists"], admitted)
            with self.assertRaisesRegex(ProjectError, "already has unfinished"):
                self._new("typesetting")
        self.assertEqual(
            (papers._paper_dir(self.path, create=False) / f"{self.paper_id}.json").read_bytes(),
            self.record_bytes,
        )

    def test_stale_source_and_invalid_stage_fail_without_new_work(self) -> None:
        with papers.paper_run_scope(uuid4().hex):
            with self.assertRaisesRegex(ProjectError, "changed"):
                self._new("typesetting", source_hash="f" * 64)
            with self.assertRaisesRegex(ProjectError, "Unknown"):
                self._new("not-a-stage")
            self.assertIsNone(papers._load_work(self.path))

    def test_rewind_runs_are_isolated(self) -> None:
        first = uuid4().hex
        second = uuid4().hex
        with papers.paper_run_scope(first):
            self._new("typesetting")
        with papers.paper_run_scope(second):
            self._new("writing")
            loaded = papers._load_work(self.path)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["rewind_origin"]["stage"], "writing")
        with papers.paper_run_scope(first):
            loaded = papers._load_work(self.path)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["rewind_origin"]["stage"], "typesetting")

    def _stopped_long_form(self, run_id: str) -> tuple[dict, dict]:
        paper = papers.get_paper(self.path, self.paper_id, include_tex=False)
        package, digest = papers._snapshot(self.path)
        ref = package["sources"][0]["id"]
        plan = {
            **paper["draft"],
            "sections": [
                {
                    "heading": "Finding",
                    "purpose": "Explain the frozen source and its bounded result.",
                    "evidence_refs": [ref],
                    "claim_ids": ["C1"],
                }
            ],
        }
        papers.LongPaperPlan.model_validate(plan)
        work = papers._new_work(
            digest,
            self.view.project.id,
            "f" * 64,
            self.config["model"],
            self.config["reasoning_effort"],
            kind="long_form",
            provider_calls_total=4,
        )
        work.update(
            {
                "frozen_package": package,
                "writing_sources": [],
                "evidence_indexed": True,
                "evidence_strategy": "structured_v1",
                "plan": plan,
                "planning_origin": "fallback",
                "planning_fallback_reason": "response_invalid",
                "validated_draft": paper["draft"],
                "validated_warnings": [],
                "provider_calls": 4,
                "progress": {
                    "run_id": run_id,
                    "status": "paused",
                    "stage": "proofreading",
                    "current": None,
                    "total": None,
                    "started_at": papers._now(),
                    "updated_at": papers._now(),
                    "elapsed_seconds": 100,
                    "detail": "Stopped before proofreading",
                },
            }
        )
        papers._save_work(self.path, work)
        return package, work

    def test_unfinished_stages_are_gated_by_real_checkpoints(self) -> None:
        run_id = uuid4().hex
        with papers.paper_run_scope(run_id):
            _package, work = self._stopped_long_form(run_id)
            options = papers.unfinished_restart_options(self.path)
            self.assertEqual(
                options["stages"],
                [
                    "started",
                    "review",
                    "evidence",
                    "planning",
                    "writing",
                    "validation",
                    "typesetting",
                ],
            )
            self.assertEqual(options["resume_stage"], "proofreading")
            self.assertNotIn("pdf", options["stages"])
            with self.assertRaisesRegex(ProjectError, "verified checkpoint"):
                asyncio.run(
                    papers.restart_unfinished_step(
                        self.path,
                        self.view.project.id,
                        work["snapshot_sha256"],
                        "pdf",
                    )
                )
            persisted = papers._load_work(self.path)
            assert persisted is not None
            self.assertEqual(persisted["provider_calls"], 4)

    def test_planning_has_no_future_restart_boundary(self) -> None:
        run_id = uuid4().hex
        with papers.paper_run_scope(run_id):
            _package, work = self._stopped_long_form(run_id)
            work.pop("plan")
            work.pop("validated_draft")
            work["progress"]["stage"] = "planning"
            papers._save_work(self.path, work)
            before = papers._load_work(self.path)
            for status, observed_stage, reached_stage in (
                ("active", "planning", "planning"),
                ("queued", "queued", "queued"),
                ("interrupted", "validation", "planning"),
                ("cancelled", "sections", "planning"),
                ("failed", "proofreading", "planning"),
            ):
                with (
                    self.subTest(status=status),
                    patch.object(
                        papers,
                        "progress_status",
                        return_value={"status": status, "stage": observed_stage},
                    ),
                ):
                    options = papers.unfinished_restart_options(self.path, allow_active=True)
                    self.assertEqual(options["reached_stage"], reached_stage)
                    self.assertEqual(
                        options["stages"], ["started", "review", "evidence", "planning"]
                    )
                    for future in ("writing", "validation", "typesetting", "pdf"):
                        with self.assertRaisesRegex(ProjectError, "verified checkpoint"):
                            asyncio.run(
                                papers.restart_unfinished_step(
                                    self.path,
                                    self.view.project.id,
                                    work["snapshot_sha256"],
                                    future,
                                )
                            )
                    self.assertEqual(papers._load_work(self.path), before)
            # A legitimate stopped Planning rewind still uses frozen evidence.
            restored = asyncio.run(
                papers.restart_unfinished_step(
                    self.path,
                    self.view.project.id,
                    work["snapshot_sha256"],
                    "planning",
                )
            )
            self.assertEqual(restored["progress"]["resume_stage"], "planning")

    def test_resume_target_comes_from_durable_work_not_last_streamed_stage(self) -> None:
        run_id = uuid4().hex
        with papers.paper_run_scope(run_id):
            _package, work = self._stopped_long_form(run_id)
            # A cancelled queued resume can leave its last streamed frame
            # pointing at an earlier step, while the plan is already saved.
            work.pop("validated_draft")
            work["progress"]["stage"] = "publication_compilation"
            work["progress"]["status"] = "paused"
            papers._save_work(self.path, work)
            self.assertEqual(
                papers.unfinished_restart_options(self.path)["resume_stage"], "writing"
            )
            visible = papers.progress_status(self.path)
            assert visible is not None
            self.assertEqual(visible["stage"], "publication_compilation")
            self.assertEqual(visible["resume_stage"], "writing")
            # Polling must never hydrate the potentially 100 MB manuscript.
            with patch.object(papers, "_load_work", side_effect=AssertionError("large read")):
                polled = papers.progress_status(self.path)
            assert polled is not None
            self.assertEqual(polled["resume_stage"], "writing")

    def test_review_restarts_from_frozen_package_without_prior_compilation(self) -> None:
        run_id = uuid4().hex
        with papers.paper_run_scope(run_id):
            _package, work = self._stopped_long_form(run_id)
            for key in ("writing_sources", "evidence_indexed", "plan", "validated_draft"):
                work.pop(key, None)
            work["progress"]["stage"] = "publication_compilation"
            papers._save_work(self.path, work)
            options = papers.unfinished_restart_options(self.path)
            self.assertEqual(options["stages"], ["started", "review"])
            result = asyncio.run(
                papers.restart_unfinished_step(
                    self.path, self.view.project.id, work["snapshot_sha256"], "review"
                )
            )
            self.assertEqual(result["progress"]["resume_stage"], "publication_compilation")
            self.assertEqual(result["progress"]["status"], "interrupted")

    def test_one_shot_incomplete_writing_can_restart_writing(self) -> None:
        run_id = uuid4().hex
        with papers.paper_run_scope(run_id):
            package, digest = papers._snapshot(self.path)
            work = papers._new_work(
                digest,
                self.view.project.id,
                "f" * 64,
                self.config["model"],
                self.config["reasoning_effort"],
                kind="one_shot",
            )
            work.update(
                {
                    "frozen_package": package,
                    "writing_sources": [],
                    "progress": {
                        "run_id": run_id,
                        "status": "paused",
                        "stage": "writing",
                        "current": None,
                        "total": None,
                        "started_at": papers._now(),
                        "updated_at": papers._now(),
                        "elapsed_seconds": 12,
                    },
                }
            )
            papers._save_work(self.path, work)
            self.assertIn("writing", papers.unfinished_restart_options(self.path)["stages"])
            result = asyncio.run(
                papers.restart_unfinished_step(
                    self.path, self.view.project.id, work["snapshot_sha256"], "writing"
                )
            )
            self.assertEqual(result["progress"]["resume_stage"], "writing")

    def test_active_checkpoint_inspection_is_read_only(self) -> None:
        run_id = uuid4().hex
        with papers.paper_run_scope(run_id):
            _package, work = self._stopped_long_form(run_id)
            before = papers._load_work(self.path)
            with patch.object(
                papers,
                "progress_status",
                return_value={"status": "active", "stage": "proofreading"},
            ):
                with self.assertRaisesRegex(ProjectError, "Stop this Paper"):
                    papers.unfinished_restart_options(self.path)
                available = papers.unfinished_restart_options(self.path, allow_active=True)
                self.assertIn("validation", available["stages"])
                with self.assertRaisesRegex(ProjectError, "Stop this Paper"):
                    asyncio.run(
                        papers.restart_unfinished_step(
                            self.path, self.view.project.id, work["snapshot_sha256"], "validation"
                        )
                    )
            self.assertEqual(papers._load_work(self.path), before)

    def test_unfinished_writing_restart_preserves_plan_and_paid_call_history(self) -> None:
        run_id = uuid4().hex
        with papers.paper_run_scope(run_id):
            _package, work = self._stopped_long_form(run_id)
            result = asyncio.run(
                papers.restart_unfinished_step(
                    self.path, self.view.project.id, work["snapshot_sha256"], "writing"
                )
            )
            self.assertEqual(result["stage"], "writing")
            next_work = papers._load_work(self.path)
            self.assertIsNotNone(next_work)
            assert next_work is not None
            self.assertEqual(next_work["plan"], work["plan"])
            self.assertEqual(next_work["planning_origin"], "fallback")
            self.assertEqual(next_work["planning_fallback_reason"], "response_invalid")
            self.assertNotIn("validated_draft", next_work)
            self.assertNotIn("proofread_ready", next_work)
            self.assertEqual(next_work["provider_calls"], 0)
            self.assertEqual(next_work["provider_calls_total"], 4)
            self.assertEqual(next_work["prior_runs"][-1]["provider_calls_attempted"], 4)
            self.assertEqual(result["progress"]["stage"], "writing")
            self.assertEqual(result["progress"]["status"], "interrupted")
        self.assertEqual(papers.get_pdf(self.path, self.paper_id), self.pdf)

    def test_unfinished_validation_restart_rechecks_without_paid_call(self) -> None:
        run_id = uuid4().hex
        with papers.paper_run_scope(run_id):
            package, work = self._stopped_long_form(run_id)
            result = asyncio.run(
                papers.restart_unfinished_step(
                    self.path, self.view.project.id, work["snapshot_sha256"], "validation"
                )
            )
            self.assertEqual(result["stage"], "validation")
            next_work = papers._load_work(self.path)
            self.assertIsNotNone(next_work)
            assert next_work is not None
            self.assertTrue(next_work["checkpoint_revalidate_pending"])
            self.assertEqual(next_work["planning_origin"], "fallback")
            self.assertEqual(next_work["planning_fallback_reason"], "response_invalid")
            self.assertIn("validated_draft", next_work)
            checked, warnings = papers._revalidate_rewind_manuscript(next_work, package)
            self.assertFalse(next_work["checkpoint_revalidate_pending"])
            self.assertEqual(next_work["provider_calls"], 0)
            self.assertEqual(next_work["validated_warnings"], warnings)
            self.assertEqual(checked.model_dump(), next_work["validated_draft"])

    def test_unfinished_restart_replayed_request_is_idempotent(self) -> None:
        run_id = uuid4().hex
        request_id = uuid4().hex
        with papers.paper_run_scope(run_id):
            _package, work = self._stopped_long_form(run_id)
            first = asyncio.run(
                papers.restart_unfinished_step(
                    self.path,
                    self.view.project.id,
                    work["snapshot_sha256"],
                    "writing",
                    request_id=request_id,
                )
            )
            restored = papers._load_work(self.path)
            self.assertIsNotNone(restored)
            assert restored is not None
            second = asyncio.run(
                papers.restart_unfinished_step(
                    self.path,
                    self.view.project.id,
                    work["snapshot_sha256"],
                    "writing",
                    request_id=request_id,
                )
            )
            self.assertFalse(second["created"])
            with self.assertRaisesRegex(ProjectError, "different step"):
                asyncio.run(
                    papers.restart_unfinished_step(
                        self.path,
                        self.view.project.id,
                        work["snapshot_sha256"],
                        "validation",
                        request_id=request_id,
                    )
                )
            self.assertEqual(first["snapshot_sha256"], second["snapshot_sha256"])
            persisted = papers._load_work(self.path)
            assert persisted is not None
            self.assertEqual(persisted["prior_runs"], restored["prior_runs"])

    def test_restart_history_remains_bounded_after_many_attempts(self) -> None:
        run_id = uuid4().hex
        with papers.paper_run_scope(run_id):
            _, work = self._stopped_long_form(run_id)
            work["prior_runs"] = [
                {
                    "provider_calls_attempted": 1,
                    "snapshot_sha256": work["snapshot_sha256"],
                    "model": work["model"],
                    "reset_at": papers._now(),
                }
                for _ in range(100)
            ]
            papers._save_work(self.path, work)
            result = asyncio.run(
                papers.restart_unfinished_step(
                    self.path, self.view.project.id, work["snapshot_sha256"], "writing"
                )
            )
            self.assertEqual(result["stage"], "writing")
            saved = papers._load_work(self.path)
            assert saved is not None
            self.assertEqual(len(saved["prior_runs"]), 100)
            self.assertEqual(saved["prior_runs"][-1]["provider_calls_attempted"], 4)
            self.assertEqual(saved["provider_calls_total"], 4)

    def test_missing_editorial_attention_defaults_to_none_without_rewriting_history(self) -> None:
        self.assertEqual(papers.admission_settings(self.path, {})["editorial_attention"], "none")
        for choice in ("none", "local", "document"):
            self.assertEqual(
                papers.admission_settings(self.path, {"editorial_attention": choice})[
                    "editorial_attention"
                ],
                choice,
            )
        work = {"editorial_stage_version": 1}
        self.assertTrue(papers._apply_admitted_editorial_attention(work, "none"))
        self.assertEqual(work["editorial_attention"], "none")
        self.assertEqual(work["optional_stages"], {"editorial_revision": "skipped"})
        historical = {
            "editorial_stage_version": 1,
            "editorial_revision": {"status": "accepted"},
            "editorial_provider_calls": 3,
            "optional_stages": {"editorial_revision": "complete"},
        }
        self.assertEqual(papers._admitted_editorial_attention(historical, None), "document")
        self.assertTrue(papers._apply_admitted_editorial_attention(historical, "document"))
        self.assertEqual(historical["editorial_provider_calls"], 3)
        self.assertEqual(historical["optional_stages"]["editorial_revision"], "complete")

    def test_editorial_attention_admission_preserves_checkpoint_boundary(self) -> None:
        work = {
            "editorial_stage_version": 1,
            "editorial_attention": "none",
            "optional_stages": {"editorial_revision": "skipped", "scoring": "pending"},
            "provider_calls": 3,
            "section_drafts": {"1": {"text": "saved"}},
        }
        self.assertEqual(papers._admitted_editorial_attention(work, "document"), "document")
        self.assertTrue(papers._apply_admitted_editorial_attention(work, "document"))
        self.assertTrue(work["editorial_two_pass"])
        self.assertEqual(work["optional_stages"], {"scoring": "pending"})
        self.assertEqual(work["provider_calls"], 3)
        self.assertEqual(work["section_drafts"], {"1": {"text": "saved"}})
        work["editorial_revision"] = {}
        before = json.dumps(work, sort_keys=True)
        with self.assertRaisesRegex(ProjectError, "Restart at Write sections"):
            papers._apply_admitted_editorial_attention(work, "local")
        self.assertEqual(json.dumps(work, sort_keys=True), before)

    def test_saved_editorial_expansion_preserves_archived_draft(self) -> None:
        record_path = papers._paper_dir(self.path, create=False) / f"{self.paper_id}.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["generation"].update(
            editorial_stage_version=1,
            editorial_attention="none",
            optional_stages={"editorial_revision": "skipped"},
        )
        record_path.write_text(json.dumps(record), encoding="utf-8")
        before = record_path.read_bytes()

        async def rewind(stage: str) -> dict:
            return await paper_rewind.create(
                self.path,
                self.paper_id,
                self.view.project.id,
                hashlib.sha256(self.pdf).hexdigest(),
                stage,
                auth=self.binding,
                config=self.config,
                editorial_attention="document",
            )

        with papers.paper_run_scope(uuid4().hex):
            plan = paper_rewind.describe(
                self.path,
                self.paper_id,
                self.view.project.id,
                requested_stage="validation",
                editorial_attention="document",
            )
            self.assertEqual(plan["resolved_stage"], "editorial_revision")
            restored = asyncio.run(rewind("validation"))
            self.assertEqual(restored["stage"], "editorial_revision")
            saved = papers._load_work(self.path)
            assert saved is not None
            self.assertEqual(saved["editorial_attention"], "document")
            self.assertTrue(saved["editorial_two_pass"])
            self.assertNotIn("editorial_revision", saved.get("optional_stages", {}))
            self.assertEqual(saved["provider_calls"], 0)
            admitted = papers.admission_settings(self.path, {"editorial_attention": "document"})
            self.assertEqual(admitted["editorial_attention"], "document")
        self.assertEqual(record_path.read_bytes(), before)
        self.assertEqual(papers.get_pdf(self.path, self.paper_id), self.pdf)

    def test_unfinished_expansion_requires_earlier_restart_after_validation(self) -> None:
        run_id = uuid4().hex
        with papers.paper_run_scope(run_id):
            _package, work = self._stopped_long_form(run_id)
            work["editorial_stage_version"] = 1
            work["editorial_attention"] = "none"
            work["optional_stages"] = {"editorial_revision": "skipped"}
            papers._save_work(self.path, work)
            before = papers._load_work(self.path)
            with self.assertRaisesRegex(ProjectError, "Restart at Write sections"):
                papers.admission_settings(self.path, {"editorial_attention": "document"})
            self.assertEqual(papers._load_work(self.path), before)
            asyncio.run(
                papers.restart_unfinished_step(
                    self.path, self.view.project.id, work["snapshot_sha256"], "writing"
                )
            )
            rewound = papers._load_work(self.path)
            assert rewound is not None
            admitted = papers.admission_settings(self.path, {"editorial_attention": "document"})
            self.assertEqual(admitted["editorial_attention"], "document")
            self.assertEqual(papers._load_work(self.path), rewound)
            self.assertTrue(papers._apply_admitted_editorial_attention(rewound, "document"))
            self.assertTrue(rewound["editorial_two_pass"])
            self.assertEqual(rewound["plan"], work["plan"])
            self.assertEqual(rewound["provider_calls_total"], 4)
            self.assertNotIn("validated_draft", rewound)
            self.assertNotIn("editorial_revision", rewound.get("optional_stages", {}))

    def test_unfinished_proofreading_restart_clears_later_outputs(self) -> None:
        run_id = uuid4().hex
        with papers.paper_run_scope(run_id):
            _package, work = self._stopped_long_form(run_id)
            with self.assertRaisesRegex(ProjectError, "changed"):
                asyncio.run(
                    papers.restart_unfinished_step(
                        self.path, self.view.project.id, "a" * 64, "typesetting"
                    )
                )
            result = asyncio.run(
                papers.restart_unfinished_step(
                    self.path, self.view.project.id, work["snapshot_sha256"], "typesetting"
                )
            )
            next_work = papers._load_work(self.path)
            assert next_work is not None
            self.assertIn("validated_draft", next_work)
            self.assertNotIn("checkpoint_revalidate_pending", next_work)
            self.assertEqual(next_work["planning_origin"], "fallback")
            self.assertEqual(next_work["planning_fallback_reason"], "response_invalid")
            self.assertNotIn("proofread_ready", next_work)
            self.assertEqual(result["progress"]["stage"], "proofreading")
            self.assertEqual(papers.get_pdf(self.path, self.paper_id), self.pdf)


if __name__ == "__main__":
    main()
