"""Provider-free score packet experiment controls."""

from __future__ import annotations

import copy
import json
from typing import Any
from unittest import TestCase, TextTestRunner, defaultTestLoader, main

from sigma.score_packet_experiment import PROTOCOL, compare_packets


def fixture(texts: list[str]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    full: list[dict[str, Any]] = [
        {"page": number, "text": text, "width": 612, "height": 792}
        for number, text in enumerate(texts, 1)
    ]
    count = len(full)
    indices = (
        set(range(count))
        if count <= 24
        else set(range(8))
        | set(range(max(8, count // 2 - 4), min(count, count // 2 + 4)))
        | set(range(count - 8, count))
    )
    pages = [
        {**row, "text": row["text"][:2400], "truncated": len(row["text"]) > 2400}
        for index, row in enumerate(full)
        if index in indices
    ]
    packet = {
        "commissioned_intent": {"problem": "Compare two methods."},
        "snapshot_sha256": "a" * 64,
        "saved_research_excerpts": [{"data_excerpt": "Evidence " * 3000}],
        "claim_register": [{"statement": "A result.", "reasoning": "Proof " * 2000}],
        "evaluation_budget_omissions": {"saved_research_excerpts": 2},
        "pdf": {
            "page_count": count,
            "pages": pages,
            "geometry_warnings": ["Geometry only"],
            "additional_pages_omitted": count - len(pages),
        },
    }
    return packet, full


class PacketExperimentTests(TestCase):
    def test_small_and_medium_pages_are_complete_without_evidence_loss(self) -> None:
        for count in (9, 15, 24):
            with self.subTest(count=count):
                packet, full = fixture(["proof " * 450 + "Late caveat."] * count)
                original = copy.deepcopy(packet)
                result = compare_packets(packet, full)
                self.assertEqual(packet, original)
                self.assertEqual(result, compare_packets(packet, full))
                self.assertEqual(result["candidate"]["omitted_chars"], 0)
                self.assertEqual(result["legacy"]["truncated_pages"], count)
                candidate = result["candidate_packet"]
                self.assertEqual(candidate["experimental_protocol"], PROTOCOL)
                self.assertEqual(result["visual_inspection"], "not_performed")
                self.assertEqual(candidate["pdf"]["pages"][-1]["text"], full[-1]["text"])
                candidate = copy.deepcopy(candidate)
                candidate.pop("experimental_protocol")
                candidate["pdf"]["pages"] = packet["pdf"]["pages"]
                self.assertEqual(candidate, packet)

    def test_long_and_unicode_pages_respect_both_byte_budgets(self) -> None:
        packet, full = fixture(["∀α∈ℝ: α²≥0. \"\\\n" * 350] * 31)
        result = compare_packets(packet, full, page_bytes=40_000, packet_bytes=70_000)
        candidate = result["candidate_packet"]
        report = result["candidate"]
        self.assertLessEqual(report["page_row_bytes"], 40_000)
        self.assertLessEqual(report["packet_bytes"], 70_000)
        self.assertEqual(
            report["packet_bytes"],
            len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":")).encode()),
        )
        self.assertGreater(report["omitted_pages"], 0)
        self.assertEqual(report["truncated_pages"], 0)
        self.assertEqual(
            report["omitted_chars"] + report["retained_chars"], report["original_chars"]
        )
        self.assertEqual(candidate["claim_register"], packet["claim_register"])
        for row in candidate["pdf"]["pages"]:
            self.assertEqual(row["text"], full[row["page"] - 1]["text"])
        self.assertGreater(report["receipt_facts_headroom_estimate"], 0)

    def test_textless_page_and_oversized_page_do_not_claim_visual_inspection(self) -> None:
        packet, full = fixture(["Intro", "", "x" * 100_000, "Conclusion"])
        result = compare_packets(packet, full)
        self.assertEqual(result["visual_inspection"], "not_performed")
        self.assertEqual(result["candidate"]["textless_pages"], 1)
        self.assertEqual(result["candidate"]["omitted_pages"], 1)
        self.assertEqual(
            [row["page"] for row in result["candidate_packet"]["pdf"]["pages"]], [1, 2, 4]
        )

    def test_pdf_omission_metadata_is_recomputed_without_changing_source_omissions(self) -> None:
        packet, full = fixture(["Proof", "Conclusion"])
        packet["pdf"]["pages"].pop()
        packet["pdf"]["additional_pages_omitted"] = 1
        packet["evaluation_budget_omissions"]["pdf.pages"] = 1
        result = compare_packets(packet, full)
        candidate = result["candidate_packet"]
        self.assertEqual(candidate["pdf"]["additional_pages_omitted"], 0)
        self.assertEqual(candidate["evaluation_budget_omissions"], {"saved_research_excerpts": 2})
        self.assertEqual(packet["evaluation_budget_omissions"]["pdf.pages"], 1)

    def test_mismatched_extraction_and_impossible_reserve_fail_closed(self) -> None:
        packet, full = fixture(["Proof", "Conclusion"])
        with self.assertRaisesRegex(ValueError, "Reserved"):
            compare_packets(packet, full, packet_bytes=100)
        with self.assertRaisesRegex(ValueError, "inventory"):
            compare_packets(packet, full[:1])
        full[0]["text"] = "Different"
        with self.assertRaisesRegex(ValueError, "does not match"):
            compare_packets(packet, full)


def run() -> None:
    suite = defaultTestLoader.loadTestsFromTestCase(PacketExperimentTests)
    result = TextTestRunner().run(suite)
    assert result.wasSuccessful()


if __name__ == "__main__":
    main()
