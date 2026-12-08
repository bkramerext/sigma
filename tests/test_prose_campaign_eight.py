"""Check the C8 factorial contrasts and shared transport limit."""
import unittest

from sigma.prose_campaign_eight import ARMS, TRANSPORT_BYTES, author_prompt


class LengthRelevanceTests(unittest.TestCase):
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
