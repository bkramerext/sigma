"""Provider-free tests of purpose calibration and selective authorship."""

import unittest
from typing import Literal

from sigma.projects import ProjectError
from sigma.prose_campaign_five import (
    ARMS,
    PurposeVerdict,
    PurposeVerdicts,
    RelevanceMap,
    assess,
    author_packet,
    new_case,
)
from sigma.prose_campaign_two import StyleVerdict, StyleVerdicts, make_packets


class DecisionTests(unittest.TestCase):
    def test_packet_isolation(self):
        relevance = RelevanceMap(
            central_insight="Insight", consequential_lessons=[], safely_omittable=[]
        )
        for arm in ARMS:
            packet = author_packet(arm, "reference", {}, [], "seed", relevance)
            self.assertEqual("selective_draft" in packet, arm.endswith("revision"))
            self.assertEqual("reader_needs" in packet, arm.startswith("relevance"))
        with self.assertRaises(ProjectError):
            author_packet("relevance_led", "reference", {}, [], "seed", None)

    def test_omitted_unused_citation_allowed_but_added_label_fails(self):
        _, _, key = make_packets("reference [C1]", {"purpose_led": "candidate"}, 1)
        styles = []
        purposes = []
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
                purposes.append(
                    self.verdict(
                        identifier,
                        "fail" if arm == "false_content" else "pass",
                    )
                )
        purposes.extend([self.verdict("cal_safe", "pass"), self.verdict("cal_material", "fail")])
        case = new_case("section-1", "purpose_led", "reference [C1]")
        case.update(unused_citations=["C1"], added_citations=[])
        args = (key, StyleVerdicts(verdicts=styles), PurposeVerdicts(verdicts=purposes))
        self.assertEqual(assess(*args, {"purpose_led": case}), {"style": True, "purpose": True})
        self.assertTrue(case["accepted_substantial_win"])
        case["added_citations"] = ["C2"]
        assess(*args, {"purpose_led": case})
        self.assertFalse(case["accepted_substantial_win"])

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
