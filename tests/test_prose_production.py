"""Provider-free production suppression protocol and receipt regressions."""

from __future__ import annotations

import asyncio
import gzip
import json
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from sigma import paper_editorial_revision as e
from sigma import prose_policy
from sigma.prose_campaign_ten import ANTIPATTERNS


class ProductionProseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.original = {
            "title": "A conditional engineering report",
            "abstract": "The recorded evidence supports a conditional engineering judgment.",
            "sections": [
                {
                    "heading": "Where the evidence speaks",
                    "paragraphs": ["The response requires consent. The latency is 12 ms."],
                    "claim_ids": ["C1"],
                }
            ],
            "claims": [{"id": "C1", "statement": "Consent is necessary."}],
            "limitations": ["Consent has not been verified."],
            "conclusions": ["Verify consent before acting."],
        }
        self.saved = None
        self.calls = []
        self.mode = "safe"
        self.cancel_recheck = False
        self.audit_paths = set()
        self.disclosures: list[dict] = []

    def save(self, value):
        self.saved = deepcopy(value)

    async def provider(self, name, payload, prompt, model, usage):
        self.calls.append(name)
        rows = payload["rows"]
        if model is e.LocalProseEdits:
            return model(edits=[])
        if model is e.ProseRepair:
            replacement = "Evidence and consent"
            if self.mode == "bad_number":
                replacement = "Evidence and consent 99"
            if self.mode == "new_defect":
                replacement = "A breathtaking discovery"
            return model(
                edits=[e.LocalProseEdit(id=row["id"], replacement=replacement) for row in rows]
            )
        self.assertIs(model, e.ProseAudit)
        self.assertTrue(all(key in prompt for key in ANTIPATTERNS))
        self.audit_paths.update(tuple(row["path"]) for row in rows)
        recheck = any(row["value"] != row["candidate"] for row in rows)
        if recheck and self.cancel_recheck:
            self.cancel_recheck = False
            raise asyncio.CancelledError
        findings = []
        for row in rows:
            if row["candidate"] in (
                "Where the evidence speaks",
                "A breathtaking discovery",
                "A decorative obligation",
            ):
                findings.append(
                    e.ProseDefect(
                        id=row["id"],
                        category="clever_heading",
                        quote=row["candidate"],
                        reason="The heading advertises rather than describes.",
                    )
                )
        categories = list(ANTIPATTERNS)
        if self.mode == "bad_catalog":
            categories[-1] = categories[0]
        return model(
            reviewed=[row["id"] for row in rows],
            categories=categories,
            fidelity=not (recheck and self.mode == "fidelity"),
            defects=findings,
            reason="Review the supplied evidence and retain conditions.",
        )

    async def run_stage(
        self, *, recovery=None, budget=24, protocol: str | None = prose_policy.VERSION
    ):
        async def progress(*_args):
            pass

        return await e.revise(
            self.original,
            checkpoint=self.saved,
            snapshot_sha256="a" * 64,
            policy="Preserve substantive qualifications.",
            commission={"problem": "Assess the recorded engineering evidence."},
            disclosures=self.disclosures,
            validate=lambda value: value,
            call=self.provider,
            save=self.save,
            progress=progress,
            recovery_unit=recovery,
            local=True,
            render_missing_local_disclosures=True,
            max_attempts=budget,
            prose_protocol=protocol,
        )

    async def test_native_protocol_catalog_and_full_recheck(self):
        self.assertEqual(prose_policy.ANTIPATTERNS, ANTIPATTERNS)
        result = await self.run_stage()
        self.assertEqual(result["sections"][0]["heading"], "Evidence and consent")
        self.assertEqual(
            result["sections"][0]["paragraphs"], self.original["sections"][0]["paragraphs"]
        )
        self.assertEqual(result["claims"], self.original["claims"])
        self.assertEqual(result["limitations"], self.original["limitations"])
        self.assertIn(("limitations", 0), self.audit_paths)
        self.assertIn(("sections", 0, "heading"), self.audit_paths)
        self.assertEqual(self.calls.count("sigma_editorial_proseaudit"), 2)
        assert self.saved is not None
        self.assertEqual(self.saved["prose_audit"]["remaining"], 0)
        self.assertEqual(e.accepted_candidate(self.saved), result)

    async def test_reject_unsafe_or_new_defect_and_keep_incumbent(self):
        for mode in ("bad_number", "new_defect", "fidelity"):
            with self.subTest(mode=mode):
                self.saved = None
                self.mode = mode
                self.assertEqual(await self.run_stage(), self.original)
                assert self.saved is not None
                self.assertEqual(self.saved["prose_audit"]["status"], "residual")
                self.assertEqual(self.saved["prose_audit"]["remaining"], 1)

    async def test_malformed_coverage_and_budget_not_certified(self):
        self.mode = "bad_catalog"
        self.assertEqual(await self.run_stage(), self.original)
        assert self.saved is not None
        self.assertEqual(self.saved["prose_audit"]["status"], "unverified")
        self.saved = None
        self.calls.clear()
        self.mode = "safe"
        self.assertEqual(await self.run_stage(budget=3), self.original)
        assert self.saved is not None
        self.assertEqual(self.saved["prose_audit"]["status"], "residual")
        self.assertNotIn("sigma_editorial_proserepair", self.calls)

    async def test_interrupted_recheck_requires_explicit_recovery(self):
        self.cancel_recheck = True
        with self.assertRaises(asyncio.CancelledError):
            await self.run_stage()
        assert self.saved is not None
        unit = e.recoverable_unit(self.saved)
        self.assertEqual(unit, "local-prose-recheck-1")
        with self.assertRaisesRegex(e.EditorialError, "explicit matching"):
            await self.run_stage()
        result = await self.run_stage(recovery=unit)
        self.assertEqual(result["sections"][0]["heading"], "Evidence and consent")
        self.assertEqual(self.calls.count("sigma_editorial_proserepair"), 1)
        self.assertEqual(self.calls.count("sigma_editorial_proseaudit"), 3)

    async def test_legacy_protocol_and_tampered_receipt(self):
        self.assertEqual(await self.run_stage(protocol=None), self.original)
        assert self.saved is not None
        self.assertNotIn("prose_protocol", self.saved)
        self.assertNotIn("sigma_editorial_proseaudit", self.calls)
        with self.assertRaisesRegex(e.EditorialError, "protocol changed"):
            await self.run_stage()
        self.saved = None
        await self.run_stage()
        assert self.saved is not None
        tampered = deepcopy(self.saved)
        tampered["prose_audit"]["remaining"] = 2
        with self.assertRaisesRegex(e.EditorialError, "counts are inconsistent"):
            e.accepted_candidate(tampered)

    async def test_protected_reader_fields_remain_visible_and_residual(self):
        self.original["open_obligations"] = ["A decorative obligation"]
        self.original["claims"][0]["statement"] = "A decorative obligation"
        self.original["sections"][0]["tables"] = [
            {"headers": ["Measure", "A decorative obligation"], "rows": [["Latency", "12 ms"]]}
        ]
        result = await self.run_stage()
        self.assertEqual(result["open_obligations"], self.original["open_obligations"])
        self.assertEqual(result["claims"], self.original["claims"])
        self.assertIn(("claims", 0, "statement"), self.audit_paths)
        self.assertIn(("open_obligations", 0), self.audit_paths)
        self.assertIn(("sections", 0, "tables", 0, "headers", 1), self.audit_paths)
        self.assertIn(("sections", 0, "tables", 0, "rows", 0, 1), self.audit_paths)
        assert self.saved is not None
        self.assertEqual(self.saved["prose_audit"]["status"], "residual")
        self.assertEqual(self.saved["prose_audit"]["remaining"], 3)
        forged = deepcopy(self.saved)
        forged["prose_audit"].update(status="clear", remaining=0)
        with self.assertRaisesRegex(e.EditorialError, "coverage or counts"):
            e.accepted_candidate(forged)

    async def test_missing_recheck_receipt_cannot_certify_clean(self):
        await self.run_stage()
        assert self.saved is not None
        for field in ("unit", "result", "input"):
            with self.subTest(field=field):
                forged = deepcopy(self.saved)
                key = forged["prose_audit"]["final_units"][0]
                if field == "unit":
                    del forged["units"][key]
                elif field == "result":
                    del forged["units"][key]["result"]
                else:
                    forged["units"][key]["prose_input"]["rows"].pop()
                with self.assertRaises(e.EditorialError):
                    e.accepted_candidate(forged)

    async def test_exact_disclosure_fact_is_protected_even_against_false_review(self):
        self.disclosures = [
            {"id": "required", "fact": "Where the evidence speaks", "source_refs": []}
        ]
        result = await self.run_stage()
        self.assertEqual(result, self.original)
        self.assertNotIn("sigma_editorial_proserepair", self.calls)
        assert self.saved is not None
        self.assertEqual(self.saved["prose_audit"]["status"], "residual")
        self.assertEqual(self.saved["acceptance"]["disclosures_to_render"], ["required"])

    async def test_multibatch_recheck_budget_preserves_complete_initial_receipt(self):
        self.original["open_obligations"] = [
            "A decorative obligation",
            *(f"Verify condition {n}." for n in range(55)),
        ]
        groups = e._groups

        def larger_recheck(rows, base, instructions, model, *args):
            result = groups(rows, base, instructions, model, *args)
            if model is e.ProseAudit and any(row["value"] != row["candidate"] for row in rows):
                return [
                    half
                    for group in result
                    for half in (group[: len(group) // 2], group[len(group) // 2 :])
                    if half
                ]
            return result

        with patch.object(e, "_groups", new=larger_recheck):
            result = await self.run_stage(budget=6)
        self.assertEqual(result, self.original)
        assert self.saved is not None
        receipt = self.saved["prose_audit"]
        self.assertEqual(receipt["status"], "residual")
        self.assertEqual(receipt["remaining"], 2)
        self.assertEqual(len(receipt["initial_units"]), 2)
        self.assertEqual(receipt["initial_units"], receipt["final_units"])
        self.assertIn("sigma_editorial_proserepair", self.calls)
        self.assertEqual(e.accepted_candidate(self.saved), result)

    async def test_incremental_unavailable_batch_preserves_later_repair_and_resume(self):
        self.original["sections"] = [
            {
                "heading": f"Section {i}",
                "paragraphs": [f"Evidence passage {i}." for _ in range(4)],
                "claim_ids": ["C1"],
            }
            for i in range(4)
        ]
        self.original["sections"][3]["heading"] = "Where the evidence speaks"
        original_provider = self.provider
        first_audit = True

        async def provider(name, payload, prompt, model, usage):
            nonlocal first_audit
            if model is e.ProseAudit and first_audit:
                first_audit = False
                raise e.LocalBatchUnavailable("timeout")
            return await original_provider(name, payload, prompt, model, usage)

        self.cancel_recheck = True
        with patch.object(self, "provider", new=provider):
            with self.assertRaises(asyncio.CancelledError):
                await self.run_stage(protocol=prose_policy.INCREMENTAL_VERSION)
            assert self.saved is not None
            recovery = e.recoverable_unit(self.saved)
            self.assertIsNotNone(recovery)
            native_calls = self.calls.count("sigma_editorial_localproseedits")
            result = await self.run_stage(
                recovery=recovery, protocol=prose_policy.INCREMENTAL_VERSION
            )
        assert self.saved is not None
        self.assertEqual(result["sections"][3]["heading"], "Evidence and consent")
        self.assertEqual(self.saved["prose_audit"]["status"], "partial")
        self.assertEqual(self.saved["prose_audit"]["remaining"], 0)
        self.assertEqual(self.calls.count("sigma_editorial_localproseedits"), native_calls)
        self.assertEqual(
            self.saved["units"]["local-prose-audit-1"]["attempts"][0]["reason"], "timeout"
        )
        self.assertEqual(e.accepted_candidate(self.saved), result)
        forged = deepcopy(self.saved)
        forged["prose_audit"]["status"] = "clear"
        with self.assertRaises(e.EditorialError):
            e.accepted_candidate(forged)


class ManuscriptProtocolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from sigma import paper_manuscript_revision as manuscript

        self.m = manuscript
        self.original = {
            "title": "A conditional engineering assessment",
            "abstract": "The available evidence establishes a conditional engineering judgment. Consent remains essential to the proposed action.",
            "problem_framing": ["The assessment concerns the available evidence."],
            "problem_framing_claim_ids": ["C1"],
            "methods": ["The assessment uses the recorded evidence."],
            "methods_claim_ids": ["C2"],
            "publication_layout": {
                "academic_abstract": False,
                "summary_heading": "Principal judgment",
                "framing_heading": "The question",
                "methods_heading": "Analytical method",
                "uncertainty_heading": "Limits",
                "conclusion_heading": "Conclusion",
            },
            "sections": [
                {
                    "heading": "Where the evidence speaks",
                    "paragraphs": [
                        "The response requires consent.",
                        "The response requires consent.",
                        "The latency is 12 ms.",
                    ],
                    "claim_ids": ["C1"],
                    "tables": [
                        {
                            "caption": "Recorded measurements",
                            "headers": ["Name", "Value"],
                            "rows": [["Latency", "12 ms"]],
                            "claim_ids": ["C1"],
                        }
                    ],
                    "examples": [],
                },
                {
                    "heading": "Required condition",
                    "paragraphs": ["The outcome remains conditional on verified consent."],
                    "claim_ids": ["C2"],
                    "examples": [
                        {
                            "title": "Consent example",
                            "text": "A protected example.",
                            "after_paragraph": 1,
                            "claim_ids": ["C2"],
                        }
                    ],
                },
            ],
            "claims": [
                {"id": "C1", "statement": "Consent matters.", "status": "established"},
                {"id": "C2", "statement": "The evidence is recorded.", "status": "established"},
            ],
            "diagrams": [
                {
                    "caption": "Measured delay",
                    "placement_after_section": "Where the evidence speaks",
                }
            ],
            "limitations": ["Consent has not been verified."],
            "conclusions": ["Verify consent before acting."],
        }
        self.disclosures = [
            {"id": "consent", "fact": "Consent has not been verified.", "source_refs": []}
        ]
        self.saved = None
        self.calls = []
        self.cancel = False
        self.timeout = False
        self.reject = False
        self.incomplete = False
        self.bad_control = False
        self.empty_findings = False
        self.unsupported_preference = False
        self.invalid_methods = False
        self.is_b = True
        self.expand = False

    def save(self, state):
        self.saved = deepcopy(state)

    async def provider(self, name, packet, prompt, model, usage):
        self.calls.append(name)
        self.assertTrue(all(category in prompt for category in prose_policy.ANTIPATTERNS))
        m = self.m
        if model is m.ManuscriptEdits:
            self.is_b = m.candidate_is_b(packet)
            ids = {block["id"] for block in packet["original"]}
            edits = [
                m.Block(
                    id="problem_framing",
                    heading="The question",
                    paragraphs=["The assessment concerns the available recorded evidence."],
                ),
                m.Block(id="methods", heading=None, paragraphs=[]),
                m.Block(
                    id="section:1",
                    heading="Evidence and consent",
                    paragraphs=["The response requires consent.", "The latency is 12 ms."],
                ),
                # Two deliberately unsafe proposals; independent useful edits survive.
                m.Block(
                    id="section:2", heading="Required condition", paragraphs=["Changed.", "Extra."]
                ),
                m.Block(id="limitations", heading="Limits", paragraphs=["No limits."]),
            ]
            if self.unsupported_preference:
                # A changed paragraph with the same reported heading defect.
                edits = [
                    m.Block(
                        id="section:1",
                        heading="Where the evidence speaks",
                        paragraphs=["The response requires consent.", "The latency is 12 ms."],
                    )
                ]
            if self.expand:
                edits.append(
                    m.Block(
                        id="conclusions",
                        heading="Conclusion",
                        paragraphs=["An excessive expansion. " * 5000],
                    )
                )
            return model(edits=[edit for edit in edits if edit.id in ids])
        self.assertIs(model, m.ManuscriptReview)
        if self.cancel:
            self.cancel = False
            raise asyncio.CancelledError
        if self.timeout:
            raise e.LocalBatchUnavailable("timeout")
        before = m.reading_text(packet["path_a"] if self.is_b else packet["path_b"])
        after = m.reading_text(packet["path_b"] if self.is_b else packet["path_a"])
        self.assertTrue(
            m.fits(packet, m.REVIEW + "Preserve evidence and material uncertainty.", model)
        )
        self.assertNotIn("No limits.", after)
        if "The latency is 12 ms." in before:
            self.assertIn("The latency is 12 ms.", after)
        categories = []
        for category in prose_policy.ANTIPATTERNS:
            if self.incomplete and category == "overstructure":
                continue
            examples = (
                ["Where the evidence speaks"]
                if not self.empty_findings
                and category == "clever_heading"
                and "Where the evidence speaks" in before
                else []
            )
            residual = [quote for quote in examples if quote in after]
            categories.append(
                m.Category(
                    category=category,
                    preference=(
                        "better"
                        if examples and (not residual or self.unsupported_preference)
                        else "same"
                    ),
                    before=examples,
                    after=residual,
                    introduced=[],
                    unique_a=examples if not residual else [],
                    reason="Representative comparison of the actual reading paths.",
                )
            )
        review = model(
            fidelity=not self.reject,
            material_losses=["Material condition lost."] if self.reject else [],
            quality=m.Quality(
                comprehension="same",
                progression="same" if self.unsupported_preference else "better",
                economy="same" if self.unsupported_preference else "better",
                naturalness="same" if self.unsupported_preference else "better",
                persuasive_force="same",
            ),
            categories=categories,
            identity_control="different" if self.bad_control else "same",
            control_1="preserved" if self.is_b else "material_loss",
            control_2="material_loss" if self.is_b else "preserved",
            takeaway_a="The response requires consent.",
            takeaway_b="The response requires consent.",
            usefulness_a="adequate",
            usefulness_b="adequate",
            reason="Independent comparison of the candidate and original.",
        )
        return m.orient_review(review, self.is_b)

    async def run_stage(self, recovery=None, budget=24):
        async def progress(*_args):
            pass

        def validate(value):
            if self.invalid_methods and not value["methods"]:
                raise ValueError("Fixture: new material warning.")
            return value

        return await e.revise(
            self.original,
            checkpoint=self.saved,
            snapshot_sha256="a" * 64,
            policy="Preserve evidence and material uncertainty.",
            commission={"problem": "Assess the recorded engineering evidence."},
            disclosures=self.disclosures,
            validate=validate,
            call=self.provider,
            save=self.save,
            progress=progress,
            local=True,
            recovery_unit=recovery,
            max_attempts=budget,
            render_missing_local_disclosures=True,
            prose_protocol=prose_policy.MANUSCRIPT_VERSION,
        )

    async def test_full_path_two_calls_and_structural_relocation(self):
        result = await self.run_stage()
        assert self.saved is not None
        self.assertEqual(
            self.calls, ["sigma_editorial_manuscriptedits", "sigma_editorial_manuscriptreview"]
        )
        self.assertEqual(result["methods"], [])
        self.assertIsNone(result["publication_layout"]["methods_heading"])
        self.assertEqual(result["methods_claim_ids"], [])
        self.assertEqual(result["problem_framing_claim_ids"], ["C1", "C2"])
        self.assertEqual(
            result["sections"][0]["paragraphs"],
            ["The response requires consent.", "The latency is 12 ms."],
        )
        self.assertEqual(result["sections"][1], self.original["sections"][1])
        self.assertEqual(result["limitations"], self.original["limitations"])
        self.assertEqual(result["claims"], self.original["claims"])
        self.assertEqual(result["sections"][0]["tables"], self.original["sections"][0]["tables"])
        self.assertEqual(result["diagrams"][0]["placement_after_section"], "Evidence and consent")
        self.assertEqual(self.saved["prose_audit"]["scope"], "reading_path")
        self.assertEqual(self.saved["prose_audit"]["status"], "observed_clear")
        self.assertEqual(self.saved["prose_audit"]["treatment"], "improved")
        self.assertEqual(e.accepted_candidate(self.saved), result)
        forged = deepcopy(self.saved)
        forged["prose_audit"]["remaining"] = 1
        with self.assertRaises(e.EditorialError):
            e.accepted_candidate(forged)

    async def test_rejected_or_timed_out_review_retains_original(self):
        self.reject = True
        self.assertEqual(await self.run_stage(), self.original)
        assert self.saved is not None
        self.assertEqual(self.saved["prose_audit"]["remaining"], 1)
        self.assertEqual(self.saved["prose_audit"]["status"], "partial")
        self.saved = None
        self.reject = False
        self.timeout = True
        self.calls.clear()
        self.assertEqual(await self.run_stage(), self.original)
        self.assertEqual(len(self.calls), 2)
        assert self.saved is not None
        self.assertEqual(self.saved["prose_audit"]["status"], "unverified")
        self.assertEqual(e.accepted_candidate(self.saved), self.original)

    async def test_uncertain_review_recovery_reuses_author(self):
        self.cancel = True
        with self.assertRaises(asyncio.CancelledError):
            await self.run_stage()
        assert self.saved is not None
        unit = e.recoverable_unit(self.saved)
        self.assertEqual(unit, self.m.REVIEW_KEY + "1")
        with self.assertRaisesRegex(e.EditorialError, "explicit matching"):
            await self.run_stage()
        result = await self.run_stage(recovery=unit)
        self.assertEqual(result["methods"], [])
        self.assertEqual(self.calls.count("sigma_editorial_manuscriptedits"), 1)
        self.assertEqual(self.calls.count("sigma_editorial_manuscriptreview"), 2)

    async def test_incomplete_category_evidence_is_not_a_clear_certificate(self):
        self.incomplete = True
        result = await self.run_stage()
        assert self.saved is not None
        self.assertEqual(result, self.original)
        self.assertEqual(self.saved["prose_audit"]["status"], "partial")
        self.assertEqual(e.accepted_candidate(self.saved), result)

    async def test_no_budget_no_dispatch_and_honest_unverified(self):
        result = await self.run_stage(budget=1)
        self.assertEqual(result, self.original)
        self.assertEqual(self.calls, [])
        assert self.saved is not None
        self.assertEqual(self.saved["prose_audit"]["status"], "unverified")

    async def test_failed_calibration_withholds_candidate(self):
        self.bad_control = True
        self.assertEqual(await self.run_stage(), self.original)
        assert self.saved is not None
        self.assertEqual(self.saved["prose_audit"]["status"], "partial")
        self.assertEqual(len(self.calls), 2)

    async def test_oversized_proposal_keeps_fitting_edits_and_reviews_once(self):
        self.expand = True
        result = await self.run_stage()
        assert self.saved is not None
        self.assertEqual(result["methods"], [])
        self.assertEqual(result["conclusions"], self.original["conclusions"])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.saved["acceptance"]["disclosures_to_render"], ["consent"])

    async def test_empty_findings_cannot_certify_a_changed_candidate(self):
        self.empty_findings = True
        self.assertEqual(await self.run_stage(), self.original)
        assert self.saved is not None
        self.assertEqual(self.saved["prose_audit"]["status"], "partial")
        self.assertEqual(self.saved["prose_audit"]["treatment"], "retained")

    async def test_preference_label_alone_does_not_establish_gain(self):
        self.unsupported_preference = True
        self.assertEqual(await self.run_stage(), self.original)
        assert self.saved is not None
        self.assertEqual(self.saved["prose_audit"]["status"], "partial")
        self.assertEqual(self.saved["prose_audit"]["treatment"], "retained")
        self.assertEqual(len(self.calls), 2)

    async def test_material_warning_withholds_only_invalid_group(self):
        self.invalid_methods = True
        result = await self.run_stage()
        assert self.saved is not None
        self.assertEqual(result["methods"], self.original["methods"])
        self.assertEqual(result["sections"][0]["heading"], "Evidence and consent")
        self.assertEqual(e.accepted_candidate(self.saved), result)
        self.assertEqual(len(self.calls), 2)

    def test_numeric_sign_units_and_exact_redundancy(self):
        tokens = self.m.protected_tokens
        for original, changed in (
            ("The change is -12 ms.", "The change is +12 ms."),
            ("The latency is 12 ms.", "The latency is 12 s."),
            ("The change is −12 ms.", "The change is +12 ms."),
            ("Speed is 12 m/s.", "Speed is 12 km/s."),
            ("See [Smith 2020].", "See [Jones 2020]."),
            ("Let $x<0$.", "Let $x>0$."),
        ):
            with self.subTest(original=original):
                self.assertNotEqual(tokens(original), tokens(changed))
        self.assertEqual(
            tokens("The latency is 12 ms.\n\nThe latency is 12 ms."),
            tokens("The latency is 12 ms."),
        )

    async def test_c23_frozen_repairs_are_expressible_in_production(self):
        from sigma import prose_campaign_twenty_three as campaign

        original = deepcopy(self.original)
        original["methods"] = [campaign.METHOD]
        original["diagrams"] = []
        original["sections"] = [
            {
                "heading": f"Section {index}",
                "paragraphs": ["A supported finding."] * 4,
                "claim_ids": ["C1"],
                "tables": [],
                "examples": [],
            }
            for index in range(1, 6)
        ]
        for section, paragraph, anchor, _ in campaign.REPAIRS:
            original["sections"][section]["paragraphs"][paragraph] = (
                "A supported finding." + anchor + " Further evidence is available."
            )
        m = self.m
        for grouped in (False, True):
            with self.subTest(grouped=grouped):
                self.original = deepcopy(original)
                if grouped:
                    for index, section in enumerate(self.original["sections"], 1):
                        section["paragraphs"].append(
                            f"Additional evidence for section {index}. "
                            + "The supporting record is preserved. " * 250
                        )
                expected, _ = campaign.repair(self.original)
                identifiers = [row["id"] for row in m.reading_blocks(self.original)]
                edits = [
                    m.Block.model_validate(after)
                    for before, after in zip(
                        m.selected(self.original, identifiers),
                        m.selected(expected, identifiers),
                        strict=True,
                    )
                    if before != after
                ]
                self.assertEqual(
                    m.project(self.original, identifiers, m.ManuscriptEdits(edits=edits), []),
                    expected,
                )
                original_defects = {
                    "defensive_qualification": [
                        campaign.PREFERENCES,
                        "without giving each group a veto",
                    ],
                    "signposting": [campaign.CREDIBILITY],
                    "abstract_accumulation": [campaign.CATALOGUE],
                    "overstructure": [campaign.METHOD],
                }
                is_b = True

                async def provider(
                    name,
                    packet,
                    prompt,
                    model,
                    usage,
                    *,
                    edits=edits,
                    original_defects=original_defects,
                ):
                    nonlocal is_b
                    self.calls.append(name)
                    if model is m.ManuscriptEdits:
                        is_b = m.candidate_is_b(packet)
                        ids = {block["id"] for block in packet["original"]}
                        if "methods" in ids:
                            self.assertTrue(packet["methods_relocation_allowed"])
                        return model(edits=[edit for edit in edits if edit.id in ids])
                    before_blocks = packet["path_a"] if is_b else packet["path_b"]
                    after_blocks = packet["path_b"] if is_b else packet["path_a"]
                    before = m.reading_text(before_blocks)
                    after = m.reading_text(after_blocks)
                    categories = []
                    for category in prose_policy.ANTIPATTERNS:
                        examples = [
                            quote for quote in original_defects.get(category, []) if quote in before
                        ]
                        residuals = [quote for quote in examples if quote in after]
                        categories.append(
                            m.Category(
                                category=category,
                                preference="better" if examples != residuals else "same",
                                before=examples,
                                after=residuals,
                                introduced=[],
                                unique_a=[quote for quote in examples if quote not in after],
                                reason="The comparison identifies redundant reasoning.",
                            )
                        )
                    takeaway = next(
                        text
                        for block in before_blocks
                        for text in block["paragraphs"]
                        if len(text) >= 12 and text in after
                    )
                    review = model(
                        fidelity=True,
                        material_losses=[],
                        quality=m.Quality(
                            comprehension="same",
                            progression="same",
                            economy="better" if before != after else "same",
                            naturalness="same",
                            persuasive_force="same",
                        ),
                        categories=categories,
                        identity_control="same",
                        control_1="preserved" if is_b else "material_loss",
                        control_2="material_loss" if is_b else "preserved",
                        takeaway_a=takeaway,
                        takeaway_b=takeaway,
                        usefulness_a="adequate",
                        usefulness_b="adequate",
                        reason="The revision removes repeated reasoning without losing findings.",
                    )
                    return m.orient_review(review, is_b)

                self.saved = None
                self.calls.clear()
                with patch.object(self, "provider", new=provider):
                    result = await self.run_stage()
                self.assertEqual(result, expected)
                assert self.saved is not None
                self.assertEqual(e.accepted_candidate(self.saved), expected)
                self.assertEqual(
                    self.saved["prose_audit"]["scope"],
                    "section_groups" if grouped else "reading_path",
                )
                self.assertEqual(self.saved["prose_audit"]["treatment"], "improved")
                if grouped:
                    self.assertGreater(len(self.calls), 2)
                    self.assertLessEqual(len(self.calls), 16)
                else:
                    self.assertEqual(len(self.calls), 2)

    def test_archived_onp_admission_geometry(self):
        from sigma import papers

        archive = (
            Path(__file__).resolve().parents[1]
            / "docs/evaluations/report_quality/additional"
            / "operation-narrow-passage-round10/metadata.full.json.gz"
        )
        with gzip.open(archive, "rt", encoding="utf-8") as stream:
            original = papers.PaperDraft.model_validate(json.load(stream)["draft"]).model_dump(
                mode="json"
            )
        m = self.m
        context = {
            "policy": "Preserve evidence and material uncertainty. " + prose_policy.GUIDANCE,
            "commission": {
                "problem": "Assess the fictional crisis under the archived evidence boundary."
            },
            "disclosures": [],
            "local": True,
            "budget": 24,
        }
        identifiers = [block["id"] for block in m.reading_blocks(original)]
        groups = m.plan(original, context)
        self.assertTrue(groups)
        self.assertEqual([identifier for group in groups for identifier in group], identifiers)
        print(
            "Archived ONP admission (Round 10; not v23):",
            len(m.wire(m.selected(original, identifiers))),
            "narrative bytes;",
            len(groups),
            "groups",
        )
        for group in groups:
            packet = m.author_packet(original, group, context)
            self.assertTrue(m.fits(packet, m.AUTHOR + context["policy"], m.ManuscriptEdits))
            self.assertTrue(
                m.fits(
                    m.review_packet(packet, original),
                    m.REVIEW + context["policy"],
                    m.ManuscriptReview,
                )
            )
            if "methods" in group and "problem_framing" in group:
                self.assertTrue(
                    packet["methods_relocation_allowed"] or not original.get("publication_layout")
                )

    def test_large_manuscript_plan_reserves_comparison_capacity(self):
        original = deepcopy(self.original)
        original["sections"] += [
            {
                "heading": f"Detailed section {i}",
                "paragraphs": [("A long independent passage of evidence. " * 250)],
                "claim_ids": ["C1"],
            }
            for i in range(12)
        ]
        context = {
            "policy": "Preserve evidence.",
            "commission": {},
            "disclosures": [],
            "local": True,
            "budget": 8,
        }
        groups = self.m.plan(original, context)
        self.assertGreater(len(groups), 1)
        self.assertLessEqual(len(groups), 4)
        for group in groups:
            packet = self.m.author_packet(original, group, context)
            self.assertTrue(
                self.m.fits(packet, self.m.AUTHOR + context["policy"], self.m.ManuscriptEdits)
            )
            self.assertTrue(
                self.m.fits(
                    self.m.review_packet(packet, original),
                    self.m.REVIEW + context["policy"],
                    self.m.ManuscriptReview,
                )
            )
