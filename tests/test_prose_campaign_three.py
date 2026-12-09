"""Provider-free tests of restoration experiment isolation."""

import unittest

from sigma.prose_campaign_three import ARMS, prompt, repair_packet, seed_for


class RestorationTests(unittest.TestCase):
    def test_factorial_seed_and_packet_isolation(self):
        block = {"original": "original [C1]", "tables": []}
        controls = {
            "versions": {"selective_analysis": "analysis", "selective_brief": "brief"},
            "diagnostics": {
                "selective_analysis": {"missing_citations": ["C1"]},
                "selective_brief": {"missing_citations": []},
            },
        }
        for arm in ARMS:
            packet = repair_packet(block, {}, controls, arm)
            seed = seed_for(arm)
            self.assertEqual(packet["reference_section"], block["original"])
            self.assertEqual(packet["selective_draft"], controls["versions"][seed])
            self.assertEqual(packet["prior_fidelity_diagnostic"], controls["diagnostics"][seed])
            self.assertNotIn("versions", packet)
        self.assertIn("smallest faithful repair", prompt("analysis_surgical"))
        self.assertIn("expository scaffold", prompt("analysis_integrated"))
        self.assertIn("smallest faithful repair", prompt("brief_surgical"))
        self.assertIn("expository scaffold", prompt("brief_integrated"))
