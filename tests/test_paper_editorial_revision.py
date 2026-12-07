"""Provider-free exercise of the canonical editorial core."""

from __future__ import annotations

import asyncio
import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from sigma import paper_editorial_revision as e


def manuscript() -> dict:
    return {
        "title": "An argument about decisions",
        "abstract": "The response is conditional on consent.",
        "sections": [
            {
                "heading": "The judgment this supports",
                "paragraphs": [
                    "Consent is a prerequisite for the response.",
                    "The response cannot proceed without consent.",
                ],
                "claim_ids": ["C1"],
                "examples": [
                    {
                        "title": "Example",
                        "text": "A conditional case.",
                        "after_paragraph": 2,
                        "claim_ids": ["C1"],
                    }
                ],
            }
        ],
        "claims": [
            {
                "id": "C1",
                "status": "conditional",
                "statement": "Consent is necessary.",
                "evidence_refs": ["source:test"],
            }
        ],
        "diagrams": [
            {
                "caption": "Sequence of decisions",
                "placement_after_section": "The judgment this supports",
            }
        ],
        "limitations": ["The response remains conditional."],
    }


class Provider:
    def __init__(self, *, edit: bool = True, reject: bool = False) -> None:
        self.edit = edit
        self.reject = reject
        self.calls: list[str] = []
        self.rows: dict[str, dict] = {}
        self.covered: list[str] = []
        self.interrupt = False
        self.block_cross_section = False
        self.diagnosis_fault: str | None = None
        self.plan_duplicate_once = False

    async def __call__(self, name, payload, prompt, model, usage):
        self.calls.append(name)
        assert e._fits(payload, prompt, model)
        usage["input_tokens"] = 10
        if self.interrupt:
            self.interrupt = False
            raise asyncio.CancelledError
        rows = payload.get("rows", [])
        if model is e.Diagnosis:
            self.rows.update({row["id"]: row for row in rows})
            result = model(
                passages=[
                    e.Passage(
                        id=row["id"],
                        argument_role="Evidence or argument",
                        proposition=str(row["value"])[:100],
                        qualification="Preserve conditionality",
                        dependencies=[],
                    )
                    for row in rows
                ],
                patterns=[],
                outline="Consent conditions the response.",
            )
            fault = self.diagnosis_fault
            self.diagnosis_fault = None
            if fault == "missing":
                return result.model_copy(update={"passages": result.passages[:-1]})
            if fault == "duplicate":
                return result.model_copy(
                    update={"passages": [*result.passages, result.passages[0]]}
                )
            return result
        if model is e.Plan:
            targets = [
                key
                for key, row in self.rows.items()
                if row["path"]
                in [
                    ["sections", 0, "heading"],
                    ["sections", 0, "paragraphs", 0],
                    ["sections", 0, "paragraphs", 1],
                ]
            ]
            result = model(
                children=[node["id"] for node in payload["children"]],
                argument="Consent is a necessary condition.",
                patterns=[],
                qualifications=[],
                issues=[
                    e.Issue(
                        targets=targets,
                        dependencies=[],
                        purpose="Consolidate repetition",
                        preserve="Necessary consent",
                    )
                ]
                if self.edit
                else [],
                rationale="Revise redundant prose." if self.edit else "Existing prose suffices.",
                blocking_problems=(
                    [
                        e.Finding(
                            ids=targets,
                            explanation="A material cross-section paragraph move is required.",
                        )
                    ]
                    if self.block_cross_section
                    else []
                ),
                editable_ids=[key for node in payload["children"] for key in node["editable_ids"]],
                section_order=[
                    key
                    for key, row in self.rows.items()
                    if row["path"][:1] == ["sections"]
                    and len(row["path"]) == 3
                    and row["path"][2] == "heading"
                ],
            )
            if self.plan_duplicate_once:
                self.plan_duplicate_once = False
                return result.model_copy(
                    update={"children": [*result.children, result.children[0]]}
                )
            return result
        if model is e.Revision:
            by_path = {tuple(row["path"]): row for row in rows}
            target = by_path[("sections", 0, "paragraphs", 0)]["id"]
            patches = []
            for row in rows:
                path = row["path"]
                replacement = (
                    "Consent and response"
                    if path[-1] == "heading"
                    else "Consent is necessary for the response."
                    if path[-1] == 0
                    else ""
                )
                patches.append(
                    e.Patch(
                        id=row["id"],
                        expected_sha256=row["sha256"],
                        replacement=replacement,
                        consolidated_into=target if not replacement else None,
                        rationale="Preserve the conditional claim.",
                    )
                )
            return model(edits=patches)
        if model is e.Assessment:
            self.covered.extend(row["id"] for row in rows)
            found = [
                row["id"]
                for row in rows
                if row["path"] == ["limitations", 0] and row["candidate_path"] is not None
            ]
            return model(
                reviewed=[row["id"] for row in rows],
                fidelity=not self.reject,
                problems=[],
                editorial_findings=[],
                disclosures=[e.Disclosure(id="conditional", passages=found)] if found else [],
                summary="Reviewed original and revised passages.",
            )
        if model is e.Summary:
            return model(
                children=[node["id"] for node in payload["children"]],
                outline="Consent conditions response.",
                patterns=[],
                qualifications=[],
                dependencies=[],
                disclosures=[],
                editable_ids=[
                    key for node in payload["children"] for key in node.get("editable_ids", [])
                ],
            )
        assert model is e.Verdict
        return model(
            children=[node["id"] for node in payload["children"]],
            fidelity=not self.reject,
            outcome="improved" if self.edit else "justified_no_edit",
            resolved_issues=[1] if self.edit else [],
            problems=[],
            rationale="Necessary qualification preserved.",
        )


class EditorialCoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # These CPU-bound in-memory fixtures intentionally exercise large manuscripts.
        # Keep asyncio debug slow-callback diagnostics from being mistaken for app warnings.
        asyncio.get_running_loop().slow_callback_duration = 2.0
        self.original = manuscript()
        self.provider = Provider()
        self.provider_call: e.Call = self.provider
        self.saved = None
        self.batch_progress: list[tuple[int, int, str]] = []

    def save(self, value):
        # The actual work-file JSON uses sorted keys.
        self.saved = json.loads(json.dumps(value, sort_keys=True))

    async def progress(self, current, total, detail):
        assert self.saved is not None
        if total is None:
            assert self.saved["units"][detail]["attempts"][-1]["status"] == "complete"
        else:
            self.batch_progress.append((current, total, detail))

    async def run_stage(
        self,
        recovery=None,
        *,
        local=False,
        render_disclosures=False,
        long_commission=False,
        commission=None,
    ):
        return await e.revise(
            self.original,
            checkpoint=self.saved,
            snapshot_sha256="a" * 64,
            policy="Preserve substantive conditions." * (450 if long_commission else 1),
            commission=commission
            or {
                "goal": "Assess response",
                **({"problem": "Detailed research brief. " * 700} if long_commission else {}),
            },
            disclosures=[
                {
                    "id": "conditional",
                    "fact": "Response is conditional.",
                    "source_refs": ["source:test"],
                }
            ],
            validate=lambda value: value,
            call=self.provider_call,
            save=self.save,
            progress=self.progress,
            recovery_unit=recovery,
            local=local,
            render_missing_local_disclosures=render_disclosures,
        )

    async def test_local_assessment_coverage_retries_then_withholds_unverified_edits(self):
        for repair_succeeds in (True, False):
            with self.subTest(repair_succeeds=repair_succeeds):
                self.saved = None
                self.batch_progress.clear()
                assessments = 0

                async def provider(
                    schema, payload, prompt, model, usage, *, repair=repair_succeeds
                ):
                    nonlocal assessments
                    if model is e.LocalRevision:
                        return model(
                            edits=[
                                e.Patch(
                                    id=row["id"],
                                    expected_sha256=row["sha256"],
                                    replacement="The response requires consent.",
                                    consolidated_into=None,
                                    rationale="Lead with the main point.",
                                )
                                for row in payload["rows"]
                            ]
                        )
                    assessments += 1
                    self.assertTrue(
                        all(row["value"] != row["candidate"] for row in payload["rows"])
                    )
                    review = await self.provider(schema, payload, prompt, e.Assessment, usage)
                    data = review.model_dump()
                    data["disclosures"] = [
                        {"id": "conditional", "passages": [payload["rows"][0]["id"]]}
                    ]
                    if assessments == 1:
                        data["reviewed"] = data["reviewed"][:-1]
                    elif not repair:
                        data["reviewed"][-1] = data["reviewed"][0]
                    return model(**data, editorial_gain=True)

                self.provider_call = provider
                with patch.object(e, "LOCAL_REVIEW_SCOPE", "changed_paragraphs"):
                    result = await self.run_stage(local=True, render_disclosures=True)
                self.assertEqual(assessments, 2)
                self.assertEqual(
                    self.batch_progress,
                    [
                        (0, 1, "Editing paragraphs"),
                        (1, 1, "Editing paragraphs"),
                        (1, 2, "Reviewing edits"),
                        (2, 2, "Reviewing edits"),
                    ],
                )
                assert self.saved is not None
                self.assertIn("local-assessment-1-coverage-retry", self.saved["units"])
                receipt = self.saved["acceptance"]
                if repair_succeeds:
                    self.assertEqual(
                        result["sections"][0]["paragraphs"][0], "The response requires consent."
                    )
                    self.assertEqual(receipt["children"], ["local-assessment-1-coverage-retry"])
                    self.assertNotIn("disclosures_to_render", receipt)
                else:
                    self.assertEqual(result, self.original)
                    self.assertEqual(receipt["children"], [])
                    self.assertEqual(receipt["disclosures_to_render"], ["conditional"])
                    self.assertEqual(receipt["disclosure_coverage"], [])
                    self.assertIn("invalid assessment coverage", self.saved["patch_diagnostics"][0])
                self.assertEqual(e.accepted_candidate(self.saved), result)

    async def test_local_unavailable_review_keeps_verified_edits_and_is_not_replayed(self):
        self.original["sections"][0]["paragraphs"].append("Consent must be verified.")
        reviewed = []
        original = self.original["sections"][0]["paragraphs"]

        async def local_provider(schema, payload, prompt, model, usage):
            if model is e.LocalProseEdits:
                return model(
                    edits=[
                        e.LocalProseEdit(
                            id=row["id"],
                            replacement="In this case, " + row["value"],
                        )
                        for row in payload["rows"]
                        if row["value"] in original
                    ]
                )
            row = payload["rows"][0]
            paragraph = original.index(row["value"])
            reviewed.append(paragraph)
            if paragraph == 1:
                raise e.LocalBatchUnavailable
            return model(decisions=[e.LocalParagraphDecision(id=row["id"], outcome="approve")])

        self.provider_call = local_provider
        groups = e._groups
        regular_progress = self.progress

        def review_individually(rows, base, instructions, model, *args):
            if model is e.LocalParagraphReview:
                return [[row] for row in rows]
            return groups(rows, base, instructions, model, *args)

        async def stop_after_failed_batch(current, total, detail):
            await regular_progress(current, total, detail)
            if (current, total, detail) == (3, 4, "Reviewing edits"):
                raise asyncio.CancelledError

        with patch.object(e, "_groups", new=review_individually):
            self.progress = stop_after_failed_batch
            with self.assertRaises(asyncio.CancelledError):
                await self.run_stage(local=True, render_disclosures=True)
            assert self.saved is not None
            self.assertIsNone(e.recoverable_unit(self.saved))
            self.assertEqual(
                self.saved["units"]["local-assessment-2"]["attempts"],
                [{"status": "unavailable", "usage": {}}],
            )
            self.progress = regular_progress
            result = await self.run_stage(local=True, render_disclosures=True)

        self.assertEqual(
            result["sections"][0]["paragraphs"],
            ["In this case, " + original[0], original[1], "In this case, " + original[2]],
        )
        self.assertEqual(reviewed, [0, 1, 2])
        assert self.saved is not None
        self.assertEqual(self.saved["acceptance"]["disclosures_to_render"], ["conditional"])
        self.assertEqual(self.saved["acceptance"]["outcome"], "improved")

    async def test_local_keeps_uniquely_approved_paragraphs_in_a_mixed_review(self):
        original = [
            f"The response warrants attention. The stated conditions also matter for group {n}."
            for n in range(5)
        ]
        self.original["sections"][0]["paragraphs"] = original
        brief = "Explain who makes the decision and what the evidence supports."
        deliverables = "Start with the decision, then explain the supporting evidence."

        async def local_provider(schema, payload, prompt, model, usage):
            rows = payload["rows"]
            self.assertEqual(payload["commission"]["project_brief"], brief)
            self.assertEqual(payload["commission"]["paper_requirements"], deliverables)
            if model is e.LocalProseEdits:
                self.assertIn("Lead with that point", prompt)
                self.assertIn("Break up stacked subordinate clauses", prompt)
                self.assertTrue(all(set(row) == {"id", "value", "heading"} for row in rows))
                return model(
                    edits=[
                        e.LocalProseEdit(
                            id=row["id"], replacement=row["value"].replace("also matter", "matter")
                        )
                        for row in rows
                    ]
                )
            self.assertIs(model, e.LocalParagraphReview)
            ids = [row["id"] for row in rows]
            return model(
                decisions=[
                    e.LocalParagraphDecision(id=ids[0], outcome="approve"),
                    e.LocalParagraphDecision(id=ids[1], outcome="changes_meaning"),
                    e.LocalParagraphDecision(id=ids[2], outcome="approve"),
                    e.LocalParagraphDecision(id=ids[2], outcome="approve"),
                    e.LocalParagraphDecision(id=ids[4], outcome="approve"),
                    e.LocalParagraphDecision(id="unknown", outcome="approve"),
                ]
            )

        self.provider_call = local_provider
        with patch.object(e, "LOCAL_REVIEW_SCOPE", "paragraph_decisions"):
            result = await self.run_stage(
                local=True,
                render_disclosures=True,
                commission={"problem": brief, "paper_requirements": deliverables},
            )
        self.assertEqual(
            result["sections"][0]["paragraphs"],
            [
                original[0].replace("also matter", "matter"),
                *original[1:4],
                original[4].replace("also matter", "matter"),
            ],
        )
        assert self.saved is not None
        self.assertEqual(set(self.saved["units"]), {"local-patch-1", "local-assessment-1"})
        self.assertIn("original text in 3 paragraphs", self.saved["patch_diagnostics"][0])

    async def test_local_rewrites_main_judgments_and_keeps_verified_siblings(self):
        abstract = self.original["abstract"]
        framing = "The issue calls for a consideration of whether consent is necessary."
        methods = "Our analysis carried out an assessment of the evidence on consent."
        conclusion = "The issue is important: the response requires consent before action."
        self.original["problem_framing"] = [framing]
        self.original["methods"] = [methods]
        self.original["conclusions"] = [conclusion]
        self.original["abstract_claim_ids"] = ["C1"]
        self.original["conclusion_claim_ids"] = ["C1"]
        paragraphs = self.original["sections"][0]["paragraphs"]
        paragraphs[1] = "Consent is required under Article 3."
        replacements = {
            abstract: "Obtain consent before the response proceeds. The decision depends on it.",
            framing: "Does the response require consent?",
            methods: "We assessed the evidence on consent.",
            conclusion: "Confirm consent before authorizing the response.",
            paragraphs[0]: "Obtain consent before responding.",
            paragraphs[1]: "Consent is required under Article 4.",
        }
        calls = []

        async def provider(schema, payload, prompt, model, usage):
            calls.append(model)
            rows = payload["rows"]
            outline = payload["manuscript_outline"]
            self.assertIn(abstract, outline)
            self.assertIn(self.original["sections"][0]["heading"], outline)
            self.assertIn(conclusion, outline)
            self.assertTrue(e._fits(payload, prompt, model))
            if model is e.LocalProseEdits:
                self.assertEqual(
                    [row["heading"] for row in rows[:4]],
                    ["Abstract", "Problem framing", "Methods", "Conclusions"],
                )
                self.assertIn("manufactured", prompt.lower())
                self.assertIn("Reorder or combine sentences", prompt)
                return model(
                    edits=[
                        e.LocalProseEdit(id=row["id"], replacement=replacements[row["value"]])
                        for row in rows
                    ]
                )
            self.assertIs(model, e.LocalParagraphReview)
            self.assertEqual(
                {row["value"] for row in rows},
                {abstract, framing, methods, conclusion, paragraphs[0]},
            )
            self.assertIn("supported judgment", prompt)
            self.assertIn("Do not assume an edit elsewhere will be accepted.", prompt)
            return model(
                decisions=[
                    e.LocalParagraphDecision(
                        id=row["id"],
                        outcome="changes_meaning" if row["value"] == paragraphs[0] else "approve",
                    )
                    for row in rows
                ]
            )

        self.provider_call = provider
        result = await self.run_stage(local=True, render_disclosures=True)
        self.assertEqual(calls, [e.LocalProseEdits, e.LocalParagraphReview])
        self.assertEqual(result["abstract"], replacements[abstract])
        self.assertEqual(result["problem_framing"], [replacements[framing]])
        self.assertEqual(result["methods"], [replacements[methods]])
        self.assertEqual(result["conclusions"], [replacements[conclusion]])
        self.assertEqual(result["sections"][0]["paragraphs"], paragraphs)
        self.assertEqual(result["abstract_claim_ids"], ["C1"])
        self.assertEqual(result["conclusion_claim_ids"], ["C1"])
        assert self.saved is not None
        self.assertIn("unsafe or invalid patch", self.saved["patch_diagnostics"][0])

    def test_local_outline_samples_every_section_with_bounded_utf8(self):
        self.original["abstract"] = "摘要" * 4000
        self.original["sections"] = [
            {"heading": f"Section {i} " + "标题" * 120, "paragraphs": ["正文" * 4000]}
            for i in range(1, 49)
        ]
        self.original["conclusions"] = [f"Conclusion {i} " + "结论" * 1000 for i in range(1, 9)]
        outline = e._local_manuscript_outline(self.original)
        self.assertLess(len(outline.encode()), 5_400)
        self.assertIn("1. Section 1 ", outline)
        self.assertIn("48. Section 48 ", outline)
        self.assertIn("Conclusion 8 ", outline)

    async def test_local_reviews_long_abstract_as_one_passage(self):
        abstract = "Consent is needed. " * 220
        revised = "Obtain consent before responding. " + abstract[19:]
        self.original["abstract"] = abstract
        self.assertGreater(len(abstract), e.MAX_LEAF_CHARS)

        async def provider(schema, payload, prompt, model, usage):
            rows = payload["rows"]
            if model is e.LocalProseEdits:
                (row,) = [row for row in rows if row["heading"] == "Abstract"]
                self.assertEqual(row["value"], abstract)
                return model(edits=[e.LocalProseEdit(id=row["id"], replacement=revised)])
            (row,) = rows
            self.assertTrue(e._fits(payload, prompt, model))
            self.assertEqual(row["candidate"], revised)
            return model(decisions=[e.LocalParagraphDecision(id=row["id"], outcome="approve")])

        self.provider_call = provider
        result = await self.run_stage(local=True, render_disclosures=True)
        self.assertEqual(result["abstract"], revised)

    async def test_local_withholds_oversized_review_pair_and_keeps_other_edit(self):
        abstract = "文" * 3900
        self.original["abstract"] = abstract
        body = self.original["sections"][0]["paragraphs"][0]
        revised = "Obtain consent before responding."

        async def provider(schema, payload, prompt, model, usage):
            rows = payload["rows"]
            if model is e.LocalProseEdits:
                return model(
                    edits=[
                        e.LocalProseEdit(
                            id=row["id"],
                            replacement="😀" * 8000 if row["value"] == abstract else revised,
                        )
                        for row in rows
                        if row["value"] in {abstract, body}
                    ]
                )
            (row,) = rows
            self.assertEqual(row["value"], body)
            self.assertTrue(e._fits(payload, prompt, model))
            return model(decisions=[e.LocalParagraphDecision(id=row["id"], outcome="approve")])

        self.provider_call = provider
        result = await self.run_stage(
            local=True, render_disclosures=True, commission={"problem": "Project direction. " * 300}
        )
        self.assertEqual(result["abstract"], abstract)
        self.assertEqual(result["sections"][0]["paragraphs"][0], revised)
        assert self.saved is not None
        self.assertIn(
            "review request would exceed its size limit", self.saved["patch_diagnostics"][0]
        )

    async def test_local_revises_paragraphs_without_document_synthesis(self):
        async def local_provider(schema, payload, prompt, model, usage):
            if model is e.LocalRevision:
                first, *_ = payload["rows"]
                self.assertTrue(all(row["path"][2] == "paragraphs" for row in payload["rows"]))
                return model(
                    edits=[
                        e.Patch(
                            id=first["id"],
                            expected_sha256=first["sha256"],
                            replacement="The response requires consent.",
                            consolidated_into=None,
                            rationale="Use a shorter, direct sentence.",
                        )
                    ]
                )
            self.assertIs(model, e.LocalAssessment)
            review = await self.provider(schema, payload, prompt, e.Assessment, usage)
            return model(**review.model_dump(), editorial_gain=True)

        self.provider_call = local_provider
        original = deepcopy(self.original)
        result = await self.run_stage(local=True)
        original["sections"][0]["paragraphs"][0] = "The response requires consent."
        self.assertEqual(result, original)
        assert self.saved is not None
        self.assertEqual(set(self.saved["units"]), {"local-patch-1", "local-assessment-1"})
        self.assertEqual(await self.run_stage(local=True), result)

    async def test_local_reviews_large_paper_prose_within_budget(self):
        paragraphs = [
            "For the purposes of this account, consent remains necessary. " * 8 for _ in range(111)
        ]
        self.original["sections"] = [
            {"heading": label, "paragraphs": paragraphs[start:end]}
            for label, start, end in (("First", 0, 60), ("Second", 60, 111))
        ]
        self.original["intent_coverage"] = [
            {"binding": f"source:record-{index}", "detail": "Immutable assessment. " * 60}
            for index in range(1000)
        ]
        original = deepcopy(self.original)
        edited_ids = []

        async def local_provider(schema, payload, prompt, model, usage):
            rows = payload["rows"]
            self.assertNotIn("problem", payload["commission"])
            self.assertTrue(e._fits(payload, prompt, model))
            if model is e.LocalRevision:
                self.assertLessEqual(len(rows), e.MAX_PATCH_TARGETS)
                edited_ids.extend(row["id"] for row in rows)
                return model(
                    edits=[
                        e.Patch(
                            id=row["id"],
                            expected_sha256=row["sha256"],
                            replacement="Consent remains necessary.",
                            consolidated_into=None,
                            rationale="Remove repetition.",
                        )
                        for row in rows
                    ]
                )
            self.assertIs(model, e.LocalAssessment)
            self.assertFalse(any(row["path"][0] == "intent_coverage" for row in rows))
            review = await self.provider(schema, payload, prompt, e.Assessment, usage)
            return model(**review.model_dump(), editorial_gain=True)

        self.provider_call = local_provider
        result = await self.run_stage(local=True, long_commission=True)
        self.assertEqual(
            [p for section in result["sections"] for p in section["paragraphs"]],
            ["Consent remains necessary."] * 111,
        )
        self.assertEqual(result["intent_coverage"], original["intent_coverage"])
        self.assertCountEqual(
            self.provider.covered,
            {
                row["id"]
                for row in e._local_review_rows(
                    e.apply_edits(original, e.manifest(original), [])[1]
                )
            },
        )
        self.assertEqual(len(set(edited_ids)), 111)
        self.assertEqual(len(edited_ids), 111)
        writing_counts = [
            (done, total)
            for done, total, phase in self.batch_progress
            if phase == "Editing paragraphs"
        ]
        reviewing_counts = [
            (done, total)
            for done, total, phase in self.batch_progress
            if phase == "Reviewing edits"
        ]
        self.assertEqual(writing_counts, [(done, 7) for done in range(8)])
        review_total = 7 + len(reviewing_counts) - 1
        self.assertEqual(
            reviewing_counts, [(done, review_total) for done in range(7, review_total + 1)]
        )
        assert self.saved is not None
        self.assertLessEqual(len(self.saved["units"]), e.MAX_LOCAL_ATTEMPTS)

    async def test_local_protected_notation_error_gets_one_bounded_repair(self):
        self.original["sections"][0]["paragraphs"][0] = (
            "The estimate is 12.5% under the stated conditions."
        )
        attempts = 0

        async def local_provider(schema, payload, prompt, model, usage):
            nonlocal attempts
            if model is e.LocalRevision:
                attempts += 1
                row = payload["rows"][0]
                replacement = (
                    "The estimate is 13% under the stated conditions."
                    if attempts == 1
                    else "The estimate is 12.5% under the stated conditions."
                )
                return model(
                    edits=[
                        e.Patch(
                            id=row["id"],
                            expected_sha256=row["sha256"],
                            replacement=replacement,
                            consolidated_into=None,
                            rationale="Clarify the estimate.",
                        )
                    ]
                )
            self.assertIs(model, e.LocalAssessment)
            review = await self.provider(schema, payload, prompt, e.Assessment, usage)
            return model(**review.model_dump(), editorial_gain=True)

        self.provider_call = local_provider
        result = await self.run_stage(local=True)
        self.assertEqual(attempts, 2)
        self.assertEqual(
            result["sections"][0]["paragraphs"][0],
            "The estimate is 12.5% under the stated conditions.",
        )
        assert self.saved is not None
        self.assertIn("local-patch-1-coverage-retry", self.saved["units"])

    async def test_unrepairable_local_patch_is_withheld_and_diagnosed(self):
        self.original["sections"][0]["paragraphs"] = [
            "The estimate is 12.5% under the stated conditions.",
            "The response cannot proceed without consent.",
        ]
        attempts = 0

        async def local_provider(schema, payload, prompt, model, usage):
            nonlocal attempts
            if model is e.LocalRevision:
                attempts += 1
                first, second = payload["rows"]
                return model(
                    edits=[
                        e.Patch(
                            id=first["id"],
                            expected_sha256=first["sha256"],
                            replacement="The estimate is 13% under the stated conditions.",
                            consolidated_into=None,
                            rationale="Clarify the estimate.",
                        ),
                        e.Patch(
                            id=second["id"],
                            expected_sha256=second["sha256"],
                            replacement="Consent is required before the response.",
                            consolidated_into=None,
                            rationale="Tighten the sentence.",
                        ),
                    ]
                )
            self.assertIs(model, e.LocalAssessment)
            review = await self.provider(schema, payload, prompt, e.Assessment, usage)
            return model(**review.model_dump(), editorial_gain=True)

        self.provider_call = local_provider
        result = await self.run_stage(local=True)
        self.assertEqual(attempts, 2)
        self.assertEqual(
            result["sections"][0]["paragraphs"],
            [
                "The estimate is 12.5% under the stated conditions.",
                "Consent is required before the response.",
            ],
        )

    async def test_unrepairable_document_issue_is_skipped_and_later_review_completes(self):
        self.original["sections"][0]["paragraphs"][0] = (
            "The estimate is 12.5% under the stated conditions."
        )
        ordinary = self.provider.__call__

        async def document_provider(name, payload, prompt, model, usage):
            result = await ordinary(name, payload, prompt, model, usage)
            if model is e.Revision:
                assert isinstance(result, e.Revision)
                patch = next(
                    item
                    for item in result.edits
                    if "12.5%"
                    in next(row["value"] for row in payload["rows"] if row["id"] == item.id)
                )
                return result.model_copy(
                    update={
                        "edits": [
                            item.model_copy(
                                update={
                                    "replacement": "The estimate is 13% under the stated conditions."
                                }
                            )
                            if item.id == patch.id
                            else item
                            for item in result.edits
                        ]
                    }
                )
            if model is e.Verdict:
                return result.model_copy(
                    update={"outcome": "justified_no_edit", "resolved_issues": []}
                )
            return result

        self.provider_call = document_provider
        result = await self.run_stage()
        self.assertEqual(result, self.original)
        assert self.saved is not None
        self.assertEqual(self.saved["status"], "accepted")
        self.assertEqual(
            self.saved["patch_diagnostics"],
            [
                (
                    "Document revision left 3 targeted passage(s) unchanged after a "
                    "corrective attempt because a valid, safe patch could not be produced."
                )
            ],
        )

    async def test_local_assessment_rejection_rolls_back_only_rejected_group(self):
        self.original["sections"][0]["paragraphs"] = [
            "The estimate is 12.5% under the stated conditions.",
            "The response cannot proceed without consent.",
        ]

        def singleton_groups(rows, *_args):
            return [[row] for row in rows]

        async def local_provider(schema, payload, prompt, model, usage):
            if model is e.LocalRevision:
                self.assertIn("clear, direct, persuasive", prompt)
                row = payload["rows"][0]
                replacement = (
                    "The estimate, at 12.5%, remains under the stated conditions."
                    if row["path"][-1] == 0
                    else "Consent is required before the response."
                )
                return model(
                    edits=[
                        e.Patch(
                            id=row["id"],
                            expected_sha256=row["sha256"],
                            replacement=replacement,
                            consolidated_into=None,
                            rationale="Tighten this sentence.",
                        )
                    ]
                )
            self.assertIs(model, e.LocalAssessment)
            self.assertIn("modest gain", prompt)
            review = await self.provider(schema, payload, prompt, e.Assessment, usage)
            changed_rows = [row for row in payload["rows"] if row["value"] != row["candidate"]]
            rejected = any(row["path"] == ["sections", 0, "paragraphs", 0] for row in changed_rows)
            return model(**review.model_dump(), editorial_gain=not rejected)

        self.provider_call = local_provider
        with patch.object(e, "_groups", new=singleton_groups):
            result = await self.run_stage(local=True)
        self.assertEqual(
            result["sections"][0]["paragraphs"],
            [
                "The estimate is 12.5% under the stated conditions.",
                "Consent is required before the response.",
            ],
        )
        assert self.saved is not None
        self.assertEqual(self.saved["status"], "accepted")
        self.assertEqual(len(self.saved["patch_diagnostics"]), 1)
        self.assertIn(
            "withheld edits in 1 passage(s) (insufficient editorial gain); original text was retained.",
            self.saved["patch_diagnostics"][0],
        )

    async def test_local_assessment_can_retain_original_when_every_edit_is_rejected(self):
        self.provider.reject = True

        async def local_provider(schema, payload, prompt, model, usage):
            if model is e.LocalRevision:
                row = payload["rows"][0]
                return model(
                    edits=[
                        e.Patch(
                            id=row["id"],
                            expected_sha256=row["sha256"],
                            replacement="Consent is required before the response.",
                            consolidated_into=None,
                            rationale="Tighten the sentence.",
                        )
                    ]
                )
            self.assertIs(model, e.LocalAssessment)
            review = await self.provider(schema, payload, prompt, e.Assessment, usage)
            return model(**review.model_dump(), editorial_gain=False)

        self.provider_call = local_provider
        self.assertEqual(await self.run_stage(local=True), self.original)
        assert self.saved is not None
        self.assertEqual(self.saved["status"], "accepted")
        self.assertEqual(self.saved["acceptance"]["outcome"], "justified_no_edit")
        self.assertTrue(self.saved["patch_diagnostics"])

    async def test_revision_and_full_assessment(self):
        before = deepcopy(self.original)
        result = await self.run_stage()
        self.assertEqual(self.original, before)
        self.assertEqual(result["sections"][0]["heading"], "Consent and response")
        self.assertEqual(len(result["sections"][0]["paragraphs"]), 1)
        self.assertEqual(result["sections"][0]["examples"][0]["after_paragraph"], 1)
        self.assertEqual(result["diagrams"][0]["placement_after_section"], "Consent and response")
        self.assertEqual(result["claims"], before["claims"])
        self.assertCountEqual(self.provider.covered, [row["id"] for row in e.manifest(before)])
        assert self.saved is not None
        self.assertEqual(e.accepted_candidate(self.saved), result)
        calls = len(self.provider.calls)
        self.assertEqual(await self.run_stage(), result)
        self.assertEqual(len(self.provider.calls), calls)

    async def test_dense_ancestry_can_reduce_singletons_before_merging(self):
        self.provider.edit = False
        self.original["sections"][0]["paragraphs"].extend(["Additional context."] * 55)
        fits = e._fits

        def dense_children(payload, instructions, model):
            children = payload.get("children", [])
            has_diagnosis = any("passages" in node["result"] for node in children)
            if has_diagnosis and (model is e.Plan or len(children) > 1):
                return False
            return fits(payload, instructions, model)

        with patch.object(e, "_fits", new=dense_children):
            self.assertEqual(await self.run_stage(), self.original)
        assert self.saved is not None
        summaries = [
            unit["result"]
            for key, unit in self.saved["units"].items()
            if key.startswith("diagnosis-1-halve-")
        ]
        self.assertGreaterEqual(len(summaries), 2)
        self.assertCountEqual(
            [child for summary in summaries for child in summary["children"]],
            [key for key in self.saved["units"] if key in {"diagnosis-1", "diagnosis-2"}],
        )
        self.assertCountEqual(
            self.provider.covered, [row["id"] for row in e.manifest(self.original)]
        )

    async def test_synthesis_halves_oversized_ancestry_and_keeps_every_child(self):
        self.provider.edit = False
        self.original["sections"][0]["paragraphs"].extend(["Additional context."] * 200)
        fits = e._fits

        def needs_halving(payload, instructions, model):
            children = payload.get("children", [])
            diagnoses = any("passages" in node["result"] for node in children)
            if diagnoses and (model is e.Plan or model is e.Summary and len(children) > 3):
                return False
            return fits(payload, instructions, model)

        report = self.progress

        async def stop_after_first_half(current, total, detail):
            await report(current, total, detail)
            if detail == "diagnosis-1-halve-1":
                raise asyncio.CancelledError

        with patch.object(e, "_fits", new=needs_halving):
            self.progress = stop_after_first_half
            with self.assertRaises(asyncio.CancelledError):
                await self.run_stage()
            assert self.saved is not None
            self.assertEqual(self.provider.calls.count("sigma_editorial_summary"), 1)
            self.progress = report
            self.assertEqual(await self.run_stage(), self.original)
        self.assertEqual(self.provider.calls.count("sigma_editorial_summary"), 2)
        assert self.saved is not None
        units = self.saved["units"]
        self.assertEqual(
            units["diagnosis-1-halve-1"]["result"]["children"],
            [
                "diagnosis-1",
                "diagnosis-2",
            ],
        )
        self.assertEqual(
            units["diagnosis-1-halve-2"]["result"]["children"],
            [
                "diagnosis-3",
                "diagnosis-4",
                "diagnosis-5",
            ],
        )
        self.assertCountEqual(
            self.provider.covered, [row["id"] for row in e.manifest(self.original)]
        )

    async def test_nonshrinking_ancestry_fails_without_accepting_a_candidate(self):
        self.provider.edit = False
        self.original["sections"][0]["paragraphs"].extend(["Additional context."] * 55)
        fits = e._fits

        def cannot_combine(payload, instructions, model):
            children = payload.get("children", [])
            if (model is e.Plan and children) or (model is e.Summary and len(children) > 1):
                return False
            return fits(payload, instructions, model)

        with (
            patch.object(e, "_fits", new=cannot_combine),
            self.assertRaisesRegex(e.EditorialError, "cannot fit complete ancestry"),
        ):
            await self.run_stage()
        assert self.saved is not None
        self.assertEqual(self.saved["original"], self.original)
        self.assertNotIn("acceptance", self.saved)

    async def test_legacy_failed_synthesis_gets_one_halving_attempt_on_resume(self):
        self.provider.edit = False
        self.original["sections"][0]["paragraphs"].extend(["Additional context."] * 55)
        report = self.progress

        async def stop_after_diagnosis(current, total, detail):
            await report(current, total, detail)
            if detail == "diagnosis-2":
                raise asyncio.CancelledError

        self.progress = stop_after_diagnosis
        with self.assertRaises(asyncio.CancelledError):
            await self.run_stage()
        assert self.saved is not None
        old_units = deepcopy(self.saved["units"])
        self.saved.update(
            status="failed",
            phase="planning",
            failure="Editorial synthesis cannot fit complete ancestry.",
        )
        self.assertEqual(e.legacy_synthesis_retry(self.saved), "diagnosis-1")
        self.progress = report
        fits = e._fits

        def needs_halving(payload, instructions, model):
            if model is e.Plan and any(
                "passages" in child["result"] for child in payload["children"]
            ):
                return False
            return fits(payload, instructions, model)

        with patch.object(e, "_fits", new=needs_halving):
            self.assertEqual(await self.run_stage(), self.original)
        assert self.saved is not None
        self.assertEqual(self.saved["synthesis_recovery"], "diagnosis-1")
        self.assertIn("diagnosis-1-halve-1", self.saved["units"])
        self.assertIsNone(e.legacy_synthesis_retry(self.saved))
        self.assertEqual(self.provider.calls.count("sigma_editorial_diagnosis"), 2)
        self.assertEqual({key: self.saved["units"][key] for key in old_units}, old_units)

    async def test_no_edit_still_assessed_and_multigroup(self):
        self.provider.edit = False
        self.original["sections"][0]["paragraphs"].extend(
            ["A substantive detail of the response. " * 35 for _ in range(65)]
        )
        result = await self.run_stage()
        assert self.saved is not None
        self.assertEqual(result, self.original)
        self.assertGreater(self.provider.calls.count("sigma_editorial_diagnosis"), 1)
        self.assertCountEqual(self.provider.covered, [row["id"] for row in e.manifest(result)])
        self.assertEqual(self.saved["acceptance"]["outcome"], "justified_no_edit")

    async def test_incomplete_diagnosis_repairs_with_exact_smaller_units(self):
        self.provider.edit = False
        original_call = self.provider.__call__
        first = True

        async def imperfect(name, payload, prompt, model, usage):
            nonlocal first
            result = await original_call(name, payload, prompt, model, usage)
            if model is e.Diagnosis and first:
                assert isinstance(result, e.Diagnosis)
                first = False
                return result.model_copy(update={"passages": result.passages[:-1]})
            return result

        self.provider_call = imperfect
        ordinary_progress = self.progress

        async def stop_after_saved_result(current, total, detail):
            await ordinary_progress(current, total, detail)
            if detail == "diagnosis-1":
                raise asyncio.CancelledError

        self.progress = stop_after_saved_result
        with self.assertRaises(asyncio.CancelledError):
            await self.run_stage()
        assert self.saved is not None
        self.saved["status"] = "failed"
        self.saved["failure"] = "Editorial diagnosis coverage is incomplete or duplicated."
        self.assertTrue(e.can_repair_diagnosis(self.saved))
        self.progress = ordinary_progress
        result = await self.run_stage()
        self.assertEqual(result, self.original)
        assert self.saved is not None
        self.assertEqual(self.saved["status"], "accepted")
        self.assertIn("diagnosis-1-left", self.saved["units"])
        self.assertIn("diagnosis-1-right", self.saved["units"])
        self.assertEqual(len(self.saved["units"]["diagnosis-1"]["attempts"]), 1)
        self.assertLessEqual(len(self.saved["units"]), e.MAX_ATTEMPTS)

    async def test_duplicate_diagnosis_repairs_without_accepting_duplicate(self):
        self.provider.edit = False
        ordinary = self.provider.__call__
        first = True

        async def duplicate(name, payload, prompt, model, usage):
            nonlocal first
            result = await ordinary(name, payload, prompt, model, usage)
            if model is e.Diagnosis and first:
                assert isinstance(result, e.Diagnosis)
                first = False
                return result.model_copy(
                    update={"passages": [*result.passages, result.passages[0]]}
                )
            return result

        self.provider_call = duplicate
        result = await self.run_stage()
        self.assertEqual(result, self.original)
        assert self.saved is not None
        self.assertEqual(self.saved["status"], "accepted")
        self.assertIn("diagnosis-1-left", self.saved["units"])
        self.assertIn("diagnosis-1-right", self.saved["units"])

    async def test_plan_identity_error_uses_bounded_new_receipt(self):
        self.provider.edit = False
        ordinary = self.provider.__call__
        first = True

        async def duplicate_plan(name, payload, prompt, model, usage):
            nonlocal first
            result = await ordinary(name, payload, prompt, model, usage)
            if model is e.Plan and first:
                assert isinstance(result, e.Plan)
                first = False
                return result.model_copy(
                    update={"children": [*result.children, result.children[0]]}
                )
            return result

        self.provider_call = duplicate_plan
        self.assertEqual(await self.run_stage(), self.original)
        assert self.saved is not None
        self.assertEqual(self.saved["status"], "accepted")
        self.assertIn("plan-1-coverage-retry", self.saved["units"])
        self.assertEqual(len(self.saved["units"]["plan-1"]["attempts"]), 1)

    async def test_ambiguous_dispatch_recovery(self):
        self.provider.interrupt = True
        with self.assertRaises(asyncio.CancelledError):
            await self.run_stage()
        assert self.saved is not None
        self.assertEqual(self.saved["units"]["diagnosis-1"]["attempts"][-1]["status"], "dispatched")
        with self.assertRaises(e.EditorialError):
            await self.run_stage()
        with self.assertRaises(e.EditorialError):
            await self.run_stage("wrong-unit")
        self.assertEqual(len(self.provider.calls), 1)
        await self.run_stage("diagnosis-1")
        assert self.saved is not None
        self.assertEqual(len(self.saved["units"]["diagnosis-1"]["attempts"]), 2)

    async def test_unsupported_cross_section_move_blocks_acceptance(self):
        self.provider.block_cross_section = True
        with self.assertRaises(e.EditorialError):
            await self.run_stage()
        assert self.saved is not None
        self.assertEqual(self.saved["status"], "failed")
        self.assertEqual(self.saved["original"], self.original)
        self.assertNotIn("acceptance", self.saved)

    async def test_rejection_is_bounded(self):
        self.provider.reject = True
        with self.assertRaises(e.EditorialError):
            await self.run_stage()
        assert self.saved is not None
        self.assertEqual(self.saved["status"], "failed")
        self.assertEqual(len(self.saved["rejections"]), 2)
        self.assertEqual(self.saved["original"], self.original)
        self.assertEqual(self.provider.calls.count("sigma_editorial_verdict"), 2)
        with self.assertRaises(e.EditorialError):
            e.accepted_candidate(self.saved)

    def test_section_reorder_uses_stable_ids_and_preserves_visual_target(self):
        original = {
            "title": "Order matters",
            "sections": [
                {
                    "heading": "Evidence",
                    "paragraphs": ["The observed result."],
                    "claim_ids": ["claim-evidence"],
                    "tables": [{"caption": "Evidence table", "claim_ids": ["claim-evidence"]}],
                    "examples": [
                        {
                            "title": "Evidence example",
                            "text": "An illustration.",
                            "claim_ids": ["claim-evidence"],
                            "after_paragraph": 1,
                        }
                    ],
                },
                {"heading": "Analysis", "paragraphs": ["The interpretation."]},
            ],
            "claims": [],
            "diagrams": [{"caption": "Figure", "placement_after_section": "Evidence"}],
            "maps": [{"caption": "Map", "placement_after_section": "Evidence"}],
        }
        rows = e.manifest(original)
        heading_ids = [
            row["id"]
            for row in rows
            if row["path"][:1] == ["sections"]
            and len(row["path"]) == 3
            and row["path"][2] == "heading"
        ]
        candidate, paired = e.apply_edits(
            original, rows, [], section_order=list(reversed(heading_ids))
        )
        self.assertEqual(
            [section["heading"] for section in candidate["sections"]],
            ["Analysis", "Evidence"],
        )
        self.assertEqual(candidate["diagrams"][0]["placement_after_section"], "Evidence")
        self.assertEqual(candidate["maps"][0]["placement_after_section"], "Evidence")
        evidence = candidate["sections"][1]
        self.assertEqual(evidence["claim_ids"], ["claim-evidence"])
        self.assertEqual(evidence["tables"][0]["claim_ids"], ["claim-evidence"])
        self.assertEqual(evidence["examples"][0]["claim_ids"], ["claim-evidence"])
        self.assertEqual(evidence["examples"][0]["after_paragraph"], 1)
        evidence_row = next(row for row in paired if row["path"] == ["sections", 0, "heading"])
        self.assertEqual(evidence_row["candidate_path"], ["sections", 1, "heading"])

    def test_section_reorder_rejects_ambiguous_visual_references(self):
        original = {
            "title": "Duplicate sections",
            "sections": [
                {"heading": "Evidence", "paragraphs": ["First."]},
                {"heading": "Evidence", "paragraphs": ["Second."]},
            ],
            "claims": [],
            "diagrams": [{"caption": "Figure", "placement_after_section": "Evidence"}],
        }
        rows = e.manifest(original)
        heading_ids = [
            row["id"]
            for row in rows
            if row["path"][:1] == ["sections"]
            and len(row["path"]) == 3
            and row["path"][2] == "heading"
        ]
        with self.assertRaises(e.EditorialError):
            e.apply_edits(original, rows, [], section_order=list(reversed(heading_ids)))

    def test_duplicate_conventional_headings_allow_identity_and_unanchored_reorder(self):
        original = {
            "title": "Repeated headings are ordinary",
            "sections": [
                {"heading": "Discussion", "paragraphs": ["First result."]},
                {"heading": "Discussion", "paragraphs": ["Second result."]},
            ],
            "claims": [],
        }
        rows = e.manifest(original)
        heading_ids = [
            row["id"]
            for row in rows
            if row["path"][:1] == ["sections"]
            and len(row["path"]) == 3
            and row["path"][2] == "heading"
        ]
        unchanged, _ = e.apply_edits(original, rows, [], section_order=heading_ids)
        self.assertEqual(unchanged, original)
        reordered, _ = e.apply_edits(original, rows, [], section_order=list(reversed(heading_ids)))
        self.assertEqual(
            [section["paragraphs"][0] for section in reordered["sections"]],
            ["Second result.", "First result."],
        )

    async def test_math_empirical_strategic_and_already_good_manuscript(self):
        self.provider.edit = False
        self.original["abstract"] = (
            "The exact identity $x^2+y^2=z^2$ is retained; empirical effect is "
            "associated with the intervention, not proven to be caused by it."
        )
        self.original["sections"].extend(
            [
                {
                    "heading": "Evidence",
                    "paragraphs": [
                        "The observed estimate was 12.5%, subject to the stated sampling limits."
                    ],
                },
                {
                    "heading": "Strategic implications",
                    "paragraphs": [
                        (
                            "The preferred course trades speed against reversibility; "
                            "the decision depends on the operator's tolerance for risk."
                        )
                    ],
                },
            ]
        )
        before = deepcopy(self.original)
        result = await self.run_stage()
        assert self.saved is not None
        self.assertEqual(result, before)
        self.assertEqual(self.saved["acceptance"]["outcome"], "justified_no_edit")
        self.assertTrue(
            any(
                "$x^2+y^2=z^2$" in row["candidate"]
                for row in [
                    item
                    for item in e.apply_edits(before, e.manifest(before), [])[1]
                    if item["path"] == ["abstract"]
                ]
            )
        )

    def test_protected_token_order_cannot_change(self):
        original = {
            "title": "Theorem C1 precedes source:alpha and then 12.",
            "sections": [],
            "claims": [],
        }
        rows = e.manifest(original)
        title = rows[0]
        with self.assertRaises(e.EditorialError):
            e.apply_edits(
                original,
                rows,
                [
                    e.Patch(
                        id=title["id"],
                        expected_sha256=title["sha256"],
                        replacement="Theorem 12 follows source:alpha and then C1.",
                        consolidated_into=None,
                        rationale="Adversarial reorder",
                    )
                ],
            )

    def test_manifest_and_protected_patch(self):
        rows = e.manifest(self.original)
        reordered = json.loads(json.dumps(self.original, sort_keys=True))
        self.assertEqual(rows, e.manifest(reordered))
        protected = next(row for row in rows if row["path"] == ["claims", 0, "status"])
        with self.assertRaises(e.EditorialError):
            e.apply_edits(
                self.original,
                rows,
                [
                    e.Patch(
                        id=protected["id"],
                        expected_sha256=protected["sha256"],
                        replacement="established",
                        consolidated_into=None,
                        rationale="Invalid strengthening",
                    )
                ],
            )


if __name__ == "__main__":
    unittest.main()
