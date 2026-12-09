"""Provider-free tests of the preregistered prose experiment metric."""

import unittest

from sigma import papers
from sigma.projects import ProjectError
from sigma.prose_experiment import (
    STYLE_EXEMPLARS,
    TARGETED_EDIT,
    TRANSFER_EDIT,
    Alternatives,
    Ledgers,
    Omission,
    PairVerdict,
    PairVerdicts,
    PurposeRevision,
    Rating,
    Ratings,
    blind,
    compact_pairs,
    metrics,
    pair_metrics,
    pair_packets,
    section_citations,
    section_cluster,
    validate_omissions,
)


class ProseStudyTests(unittest.TestCase):
    def test_provider_wire_schema_is_closed_and_required(self):
        def check(node):
            if isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertIs(node.get("additionalProperties"), False)
                    self.assertEqual(set(node["required"]), set(node["properties"]))
                for value in node.values():
                    check(value)
            elif isinstance(node, list):
                for value in node:
                    check(value)

        for model in (Alternatives, Ratings, Ledgers, PairVerdicts, PurposeRevision):
            with self.subTest(model=model.__name__):
                check(papers._paper_response_schema(model))

    def test_pairwise_metric_and_identical_control(self):
        rows = [{"id": "s1", "heading": "Heading", "text": "Original"}]
        versions = {
            "original": {"s1": "Original"},
            "demonstration": {"s1": "Better"},
            "reconstruction": {"s1": "Misleading"},
        }
        packets, key = pair_packets(rows, versions)
        self.assertEqual(len(packets), 4)
        verdicts = []
        for identifier, pair in key.items():
            a, b = pair["A"], pair["B"]
            verdicts.append(
                PairVerdict(
                    id=identifier,
                    fidelity_a="fail" if a == "reconstruction" else "pass",
                    fidelity_b="fail" if b == "reconstruction" else "pass",
                    fidelity_reason_a="fixture",
                    fidelity_reason_b="fixture",
                    preference="tie" if a == b else "A",
                    magnitude="tie" if a == b else "substantial",
                    editorial_reason="fixture",
                )
            )
        result = pair_metrics(PairVerdicts(verdicts=verdicts), key, versions)
        self.assertTrue(result["calibration_passed"])
        self.assertEqual(
            result["substantial_fidelity_gated_comparisons"]["original vs reconstruction"],
            {"original": 1},
        )

    def test_question_led_control_and_word_patterns(self):
        text = "Neither approval nor arrival establishes completion. [C1]"
        rows = [{"id": "s1", "heading": "Heading", "text": text}]
        versions = {
            "original": {"s1": text},
            "demonstration": {"s1": text},
            "question_led": {"s1": text},
        }
        packets, key = pair_packets(rows, versions, "question_led")
        self.assertEqual(len(packets), 4)
        verdicts = [
            PairVerdict(
                id=identifier,
                fidelity_a="pass",
                fidelity_b="fail" if pair["B"] == "fidelity_control" else "pass",
                fidelity_reason_a="fixture",
                fidelity_reason_b="fixture",
                preference="tie",
                magnitude="tie",
                editorial_reason="fixture",
            )
            for identifier, pair in key.items()
        ]
        result = pair_metrics(PairVerdicts(verdicts=verdicts), key, versions)
        self.assertTrue(result["calibration_passed"])
        counts = result["word_and_marker_counts"]["original"]
        self.assertEqual(counts["neither"], 1)
        self.assertEqual(counts["nor"], 1)
        self.assertEqual(counts["establish_variants"], 1)
        self.assertEqual(counts["citation_labels_preserved"], 1)

    def test_compact_pairs_round_trip_and_deduplication(self):
        original = "original " * 1000
        revised = "revised " * 1000
        packets = [
            {"id": str(i), "source_reference": original, "A": original, "B": revised}
            for i in range(5)
        ]
        result = compact_pairs(packets)
        self.assertEqual(len(result["texts"]), 2)
        for before, after in zip(packets, result["rows"], strict=True):
            for field in ("source_reference", "A", "B"):
                self.assertEqual(before[field], result["texts"][after[field]])
            self.assertEqual(before["id"], after["id"])

    def test_transfer_cluster_and_control(self):
        draft = {
            "sections": [{"heading": str(i), "paragraphs": [f"Text {i} [C{i}]"]} for i in range(4)]
        }
        cluster = section_cluster(draft, start=2)
        self.assertNotIn("Text 0", cluster)
        self.assertIn("Text 2", cluster)
        self.assertIn("Text 3", cluster)
        self.assertEqual(section_citations(cluster), {"C2", "C3"})
        self.assertNotIn("Beijing", TRANSFER_EDIT)
        rows = [{"id": "cluster1", "heading": "Sections", "text": cluster}]
        versions = {
            "original": {"cluster1": cluster},
            "transfer_edit": {"cluster1": "Revised [C2] [C3]"},
        }
        packets, key = pair_packets(rows, versions, "transfer_edit")
        self.assertEqual(len(packets), 3)
        self.assertEqual(len(key), 3)
        versions["targeted_edit"] = versions["transfer_edit"]
        packets, key = pair_packets(rows, versions, "targeted_edit")
        self.assertEqual(len(packets), 3)
        self.assertEqual(len(key), 3)
        self.assertIn("Keep quoted", TARGETED_EDIT)

    def test_style_exemplars_and_pairs(self):
        self.assertEqual(len({item["url"] for item in STYLE_EXEMPLARS}), len(STYLE_EXEMPLARS))
        for item in STYLE_EXEMPLARS:
            self.assertLessEqual(len(item["text"].split()), 25)
        rows = [{"id": "cluster1", "heading": "Sections", "text": "Source"}]
        versions = {
            "original": {"cluster1": "Source"},
            "purpose_edit": {"cluster1": "Prior"},
            "style_edit": {"cluster1": "Candidate"},
        }
        packets, key = pair_packets(rows, versions, "style_edit")
        self.assertEqual(len(packets), 4)
        self.assertEqual(len(key), 4)
        self.assertTrue(
            any({row["A"], row["B"]} == {"purpose_edit", "style_edit"} for row in key.values())
        )

    def test_omission_audit_is_grounded(self):
        item = Omission(
            source_excerpt="Repeat the finding.", category="redundant", rationale="Already stated."
        )
        validate_omissions([item], "Repeat the\nfinding.")
        with self.assertRaises(ProjectError):
            validate_omissions([item], "Different source.")

    def test_section_cluster_control(self):
        draft = {
            "sections": [
                {"heading": "First", "paragraphs": ["one", "two", "three", "four", "five [C1]"]},
                {"heading": "Second", "paragraphs": ["a", "b", "c", "d", "e", "f [C2]"]},
            ]
        }
        before = section_cluster(draft)
        after = section_cluster(draft, {"s2": "revised [C1]", "s3": "edited [C2]"})
        self.assertIn("## First", before)
        self.assertIn("## Second", after)
        self.assertIn("revised [C1]", after)
        self.assertIn("edited [C2]", after)
        self.assertNotIn("five [C1]", after)
        self.assertEqual(section_citations(before), section_citations(after))
        rows = [{"id": "cluster1", "heading": "Sections", "text": before}]
        versions = {
            "original": {"cluster1": before},
            "compression_control": {"cluster1": after},
            "section_edit": {"cluster1": after},
        }
        packets, key = pair_packets(rows, versions, "section_edit")
        self.assertEqual(len(packets), 5)
        self.assertEqual(len(key), 5)

    def test_fidelity_gate_and_blind_key(self):
        rows = [{"id": "s1", "heading": "Heading", "text": "Original"}]
        versions = {
            "original": {"s1": "Original"},
            "direct": {"s1": "Clearer"},
            "demonstration": {"s1": "Misleading"},
        }
        packets, key = blind(rows, versions)
        self.assertEqual(len(packets[0]["options"]), 3)
        ratings = []
        for label, method in key["s1"].items():
            value = 2 if method == "original" else 4
            ratings.append(
                Rating(
                    id="s1",
                    option=label,
                    fidelity="fail" if method == "demonstration" else "pass",
                    fidelity_reason="fixture",
                    clarity=value,
                    naturalness=value,
                    density=value,
                    coherence=value,
                    editorial_reason="fixture",
                )
            )
        result = metrics(Ratings(ratings=ratings), key, versions)["summary"]
        self.assertEqual(result["original"]["mean_quality"], 50)
        self.assertEqual(result["direct"]["mean_gated_quality"], 100)
        self.assertEqual(result["demonstration"]["mean_gated_quality"], 0)
        self.assertEqual(result["demonstration"]["outcomes_vs_original"]["loss"], 1)
        with self.assertRaises(ProjectError):
            metrics(Ratings(ratings=ratings[:-1]), key, versions)
