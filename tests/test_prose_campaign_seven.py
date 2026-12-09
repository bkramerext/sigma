"""Provider-free C7 grouping and acceptance accounting."""

import unittest

from sigma.prose_campaign_seven import case_for, summarize


class TransferTests(unittest.TestCase):
    def test_grouped_outcomes_and_unavailable(self):
        win = case_for(16, "direct", 1)
        win["style"].update(outcome="substantial_win", calibration=True)
        win["purpose"].update(accepted=True, calibration=True)
        win["accepted_substantial_win"] = True
        missing = case_for(15, "planned_voice", 1)
        result = summarize([win, missing])
        self.assertEqual(result["overall"]["trials"], 2)
        self.assertEqual(result["overall"]["accepted_substantial_wins"], 1)
        self.assertEqual(result["overall"]["unavailable"], 1)
        self.assertEqual(result["by_paper"]["16"]["direct"]["accepted"], 1)
        self.assertEqual(result["by_paper"]["15"]["planned_voice"]["unavailable"], 1)
