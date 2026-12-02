"""Official-codec round trips and fail-safe mixed context candidate tests."""

import json
import unittest
from unittest.mock import patch

from sigma.context_optimization import mixed, toon


class ToonCandidateTests(unittest.TestCase):
    def test_eligibility(self):
        self.assertTrue(toon.eligible([{"a": 1, "b": None}, {"a": 2, "b": True}]))
        for value in ([], [{"x": 1}], [{"a": 1}, {"b": 2}], [{"a": []}, {"a": []}]):
            self.assertFalse(toon.eligible(value))

    def test_optional_dependency_is_not_loaded_on_disabled_path(self):
        with patch.object(toon, "codec", side_effect=AssertionError("disabled")):
            result = mixed.prepare_candidate('{"x": 1}', compact=False, use_toon=False)
        self.assertEqual(result.text, '{"x": 1}')

    def test_missing_dependency_retains_compact_json(self):
        with patch.object(toon, "codec", side_effect=ImportError("missing")):
            result = mixed.prepare_candidate('{"x": 1}', compact=True, use_toon=True)
        self.assertEqual(result.text, '{"x":1}')
        self.assertEqual(result.status, "toon_unavailable")

    def test_typed_comparison_rejects_bool_int_substitution(self):
        class BrokenCodec:
            @staticmethod
            def dumps(value):
                return "encoded"

            @staticmethod
            def loads(value, *, strict):
                return {"rows": [{"a": True}, {"a": 2}]}

        with self.assertRaises(ValueError):
            toon.encode_block("rows", [{"a": 1}, {"a": 2}], BrokenCodec())

    def test_real_codec_mixed_round_trip(self):
        try:
            module = toon.codec()
        except ImportError:
            self.skipTest("Install toon-format==1.2.0 to exercise the real optional codec")
        original = {
            "proof": "∫ x² dx\n  Preserve whitespace, braces and quotes: \"{}\"",
            "records": [
                {
                    "obligation_identifier": f"id-{n}",
                    "evidence_availability_status": "verified",
                    "research_assumption_status": "open",
                    "long_repeated_property_name": n,
                }
                for n in range(100)
            ],
            "irregular": [{"a": 1}, {"b": [2, 3]}],
        }
        source = json.dumps(original, ensure_ascii=False)
        for compact in (False, True):
            with self.subTest(compact=compact):
                result = mixed.prepare_candidate(source, compact=compact, use_toon=True)
                self.assertEqual(result.status, "toon_applied")
                self.assertEqual(result.blocks, ("records",))
                self.assertEqual(mixed.decode(result.text, module), original)
                self.assertLess(len(result.text.encode()), len(source.encode()))

    def test_mixed_decoder_rejects_duplicate_field(self):
        value = mixed.HEADER + '{"json_context":{"a":1},"toon_blocks":{"a":"anything"}}'
        with self.assertRaises(ValueError):
            mixed.decode(value, None)


if __name__ == "__main__":
    unittest.main()
