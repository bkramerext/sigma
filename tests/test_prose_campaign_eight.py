"""Check the C8 factorial contrasts and shared transport limit."""
import unittest

from sigma import papers
from sigma.prose_campaign_eight import (
    ARMS, PURPOSE_INPUT_BYTES, TRANSPORT_BYTES, author_prompt,
)


class LengthRelevanceTests(unittest.TestCase):
    def test_purpose_recovery_budget(self):
        packet = {"text": "x" * 49900}
        self.assertGreater(PURPOSE_INPUT_BYTES, papers.MAX_PROVIDER_INPUT_BYTES)
        encoded = papers._provider_input_text(packet, "sigma_editorial_campaign_judge",
                                              PURPOSE_INPUT_BYTES)
        self.assertGreater(len(encoded.encode("utf-8")), papers.MAX_PROVIDER_INPUT_BYTES)

    def test_factorial_contrasts(self):
        for arm in ARMS:
            prompt = author_prompt(arm)
            self.assertIn(f"{TRANSPORT_BYTES:,}", prompt)
            self.assertEqual("1600–2000" in prompt, arm.endswith("_target"))
            self.assertEqual(
                "Retain every distinct substantive proposition" in prompt,
                arm.startswith("complete_"),
            )
            self.assertEqual(
                "You need not retain every proposition" in prompt,
                arm.startswith("relevant_"),
            )
            self.assertNotIn("16,000", prompt)
