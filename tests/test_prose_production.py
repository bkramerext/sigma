"""Provider-free production suppression protocol and receipt regressions."""

from __future__ import annotations

import asyncio
import unittest
from copy import deepcopy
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
                await self.run_stage(protocol=prose_policy.ACTIVE_VERSION)
            assert self.saved is not None
            recovery = e.recoverable_unit(self.saved)
            self.assertIsNotNone(recovery)
            native_calls = self.calls.count("sigma_editorial_localproseedits")
            result = await self.run_stage(recovery=recovery, protocol=prose_policy.ACTIVE_VERSION)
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
