"""Provider-free checks for factorial campaign inputs and independent calibration."""

import unittest
from typing import Literal

from sigma.prose_campaign_two import (
    FidelityVerdict,
    FidelityVerdicts,
    StyleVerdict,
    StyleVerdicts,
    citation_set,
    evaluate,
    make_packets,
    prompt,
)


class CampaignTwoTests(unittest.TestCase):
    def test_factorial_prompts(self):
        self.assertIn("every distinct material claim", prompt("strict_brief"))
        self.assertIn("65–80 percent", prompt("strict_brief"))
        self.assertIn("editorial selection", prompt("selective_analysis"))
        self.assertNotIn("65–80 percent", prompt("selective_analysis"))

    def test_independent_judges(self):
        text = "## Title\n\nFirst claim [C1].\n\nSecond claim."
        st, fi, key = make_packets(text, {"strict_brief": "New [C1]."}, 1)
        self.assertNotIn("reference", st)
        self.assertIn("reference", fi)
        styles = []
        fidelities = []
        for identifier, item in key.items():
            arm = item["arm"]
            side = item["candidate_side"]
            assert side == "A" or side == "B"
            if arm != "false_content":
                preference: Literal["A", "B", "tie"] = (
                    "tie"
                    if arm == "identical"
                    else (("B" if side == "A" else "A") if arm == "degraded" else side)
                )
                styles.append(
                    StyleVerdict(
                        id=identifier,
                        preference=preference,
                        magnitude="tie" if preference == "tie" else "substantial",
                        reason="fixture",
                    )
                )
            if arm != "degraded":
                fidelities.append(
                    FidelityVerdict(
                        id=identifier,
                        fidelity="pass" if arm == "identical" else "fail",
                        reason="fixture",
                    )
                )
        trials = {"strict_brief": {"missing_citations": [], "added_citations": []}}
        calibration = evaluate(
            key, StyleVerdicts(verdicts=styles), FidelityVerdicts(verdicts=fidelities), trials
        )
        self.assertEqual(calibration, {"style": True, "fidelity": True})
        self.assertEqual(trials["strict_brief"]["style"], "substantial_win")
        self.assertEqual(trials["strict_brief"]["fidelity"], "fail")
        self.assertFalse(trials["strict_brief"]["faithful_substantial_win"])

    def test_source_labels_include_uploaded_documents(self):
        self.assertEqual(
            citation_set("Source uploaded-pdf:abcd; C30."), {"uploaded-pdf:abcd", "C30"}
        )
