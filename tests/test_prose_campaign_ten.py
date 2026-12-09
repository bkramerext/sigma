"""Provider-free tests for C10 comparison and candidate acceptance."""

import unittest

from sigma.prose_campaign_five import PurposeVerdict, PurposeVerdicts
from sigma.prose_campaign_ten import ReaderPath, ReaderReview, assessment, review_packet
from sigma.prose_campaign_two import StyleVerdict, StyleVerdicts


class ReaderRefinementTests(unittest.TestCase):
    def test_review_packet_blinding_and_truth_reference(self):
        draft = {"sections": [], "claims": []}
        packet, key = review_packet("truth", "baseline", "revision", {}, draft)
        texts = packet["texts"]
        pair = next(p for p in packet["pairs"] if p["id"] == "real")
        self.assertEqual(texts[pair[key["candidate_side"]]], "revision")
        self.assertEqual(texts[packet["reference"]], "truth")
        self.assertNotIn("candidate_side", packet)

    def test_advance_requires_no_new_misunderstanding_or_warnings(self):
        key = {"candidate_side": "B", "good_side": "A"}
        review = ReaderReview(
            style=StyleVerdicts(
                verdicts=[
                    StyleVerdict(
                        id="real", preference="B", magnitude="substantial", reason="better"
                    ),
                    StyleVerdict(id="identity", preference="tie", magnitude="tie", reason="same"),
                    StyleVerdict(
                        id="degraded", preference="A", magnitude="substantial", reason="repeat"
                    ),
                ]
            ),
            purpose=PurposeVerdicts(
                verdicts=[
                    self.verdict(i, "fail" if i in {"false_content", "cal_material"} else "pass")
                    for i in ("A", "B", "identity", "false_content", "cal_safe", "cal_material")
                ]
            ),
            readings=[
                ReaderPath(
                    side=s,
                    takeaways=["insight"],
                    material_misunderstandings=[],
                    unnecessary_reasoning=[],
                )
                for s in ("A", "B")
            ],
            comprehension_preference="tie",
            progression_preference="B",
            economy_preference="B",
            naturalness_preference="B",
            persuasive_force_preference="B",
            comparison_reason="fixture",
        )
        self.assertTrue(assessment(review, key, [], [])["advance"])
        self.assertFalse(assessment(review, key, ["C999"], [])["advance"])
        self.assertFalse(assessment(review, key, [], ["new warning"])["advance"])
        review.readings[1].material_misunderstandings.append("new material ambiguity")
        self.assertFalse(assessment(review, key, [], [])["advance"])

    @staticmethod
    def verdict(identifier, status):
        return PurposeVerdict(
            id=identifier,
            accuracy=status,
            coverage=status,
            usefulness="high",
            accuracy_reason="fixture",
            consequential_omissions=[],
            permissible_omissions=[],
            usefulness_reason="fixture",
        )
