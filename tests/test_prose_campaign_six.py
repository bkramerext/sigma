"""Provider-free checks for C6 comparison and factor isolation."""

import unittest
from typing import Literal, cast

from sigma.projects import ProjectError
from sigma.prose_campaign_five import PurposeVerdict, PurposeVerdicts
from sigma.prose_campaign_six import (
    ARMS,
    ExpositionPlan,
    author_packet,
    author_prompt,
    purpose_result,
    style_packet,
    style_result,
)
from sigma.prose_campaign_two import StyleVerdict, StyleVerdicts


class WholeManuscriptTests(unittest.TestCase):
    def test_factor_isolation(self):
        plan = ExpositionPlan(
            central_judgment="Insight",
            argument_progression=["One"],
            consequential_counterpoints=[],
            consolidate_or_omit=[],
        )
        for arm in ARMS:
            packet = author_packet(arm, "reference", {}, plan)
            self.assertEqual("exposition_plan" in packet, arm.startswith("planned"))
            self.assertEqual("experienced colleague" in author_prompt(arm), arm.endswith("voice"))
        with self.assertRaises(ProjectError):
            author_packet("planned", "reference", {}, None)

    def test_style_calibration_and_direction(self):
        packet, key = style_packet("Original", "Candidate", 8)
        self.assertNotIn("reference", packet)
        self.assertEqual(len(packet["pairs"]), 3)
        response = StyleVerdicts(
            verdicts=[
                StyleVerdict(
                    id="real",
                    preference=cast(Literal["A", "B"], key["candidate_side"]),
                    magnitude="substantial",
                    reason="fixture",
                ),
                StyleVerdict(id="identity", preference="tie", magnitude="tie", reason="fixture"),
                StyleVerdict(
                    id="degraded",
                    preference=cast(Literal["A", "B"], key["good_side"]),
                    magnitude="substantial",
                    reason="fixture",
                ),
            ]
        )
        self.assertEqual(style_result(response, key)["outcome"], "substantial_win")
        response.verdicts[1].preference = "A"
        self.assertEqual(style_result(response, key)["outcome"], "unavailable")

    def test_purpose_calibration(self):
        rows = []
        for identifier in ("real", "identity", "false_content", "cal_safe", "cal_material"):
            status = "fail" if identifier in {"false_content", "cal_material"} else "pass"
            rows.append(
                PurposeVerdict(
                    id=identifier,
                    accuracy=status,
                    coverage=status,
                    usefulness="high",
                    accuracy_reason="fixture",
                    consequential_omissions=[],
                    permissible_omissions=[],
                    usefulness_reason="fixture",
                )
            )
        response = PurposeVerdicts(verdicts=rows)
        self.assertTrue(purpose_result(response, [])["accepted"])
        self.assertFalse(purpose_result(response, ["new-label"])["accepted"])
        response.verdicts.pop()
        self.assertFalse(purpose_result(response, [])["calibration"])
