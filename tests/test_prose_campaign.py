"""Provider-free tests for the parallel prose campaign."""

import unittest

from sigma import papers
from sigma.projects import ProjectError
from sigma.prose_campaign import (
    ARMS,
    PLAN_ARMS,
    AuthoredSection,
    Group,
    Item,
    Representation,
    review_packets,
    valid_inventory,
    valid_plan,
    writer_packet,
)


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.block = {
            "id": "section-1",
            "heading": "Test",
            "original": "Original [C1]",
            "claims": [{"id": "C1", "statement": "Claim register"}],
            "tables": [],
        }
        group = Group(idea="Central insight", ids=["i1", "i2"])
        self.rep = Representation(
            inventory=[
                Item(id="i1", content="Finding", citations=["C1"]),
                Item(id="i2", content="Limit", citations=[]),
            ],
            hierarchy=[group],
            reader=[group],
            decision=[group],
        )

    def test_representation_isolation(self):
        self.assertTrue(valid_inventory(self.rep))
        flat = writer_packet(self.block, {}, "flat", self.rep)
        for name in PLAN_ARMS:
            self.assertTrue(valid_plan(self.rep, name))
            packet = writer_packet(self.block, {}, name, self.rep)
            self.assertEqual(
                packet["source"]["semantic_inventory"], flat["source"]["semantic_inventory"]
            )
            self.assertIn("expository_plan", packet["source"])
            self.assertNotIn("Original [C1]", str(packet))
        self.rep.hierarchy[0].ids = ["i1"]
        self.assertFalse(valid_plan(self.rep, "hierarchy"))
        with self.assertRaises(ProjectError):
            writer_packet(self.block, {}, "hierarchy", self.rep)

    def test_controls_and_pair_counts(self):
        versions = {"original": {"section-1": self.block["original"]}}
        for arm in ARMS:
            versions[arm] = {"section-1": arm}
        packets, key = review_packets(self.block, versions, list(ARMS[:3]), 1410)
        self.assertEqual(len(packets), 5)
        self.assertEqual(len(key), 5)
        self.assertEqual(sum(pair["A"] == pair["B"] == "original" for pair in key.values()), 1)
        self.assertEqual(sum(pair["B"] == "fidelity_control" for pair in key.values()), 1)

    def test_strict_schemas(self):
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

        for model in (Representation, AuthoredSection):
            check(papers._paper_response_schema(model))
