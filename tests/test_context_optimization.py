"""Provider-free tests of the real lossless encoder and measurement contract."""

import json
import random
import unittest
from unittest.mock import patch

from sigma.context_optimization import (
    OptimizationConfig,
    TokenCounter,
    compact_json,
    prepare_context,
)


class ContextOptimizationTests(unittest.TestCase):
    def test_disabled_preserves_exact_bytes(self):
        original = ' { "x": 1, "text": "a b" }\n'
        with patch.object(compact_json, "encode", side_effect=AssertionError("disabled")):
            result = prepare_context(original, OptimizationConfig())
        self.assertEqual(result.text, original)
        self.assertEqual(result.measurement.status, "disabled")
        self.assertIsNone(result.measurement.saved_tokens)

    def test_preserves_numeric_lexemes_and_strings(self):
        original = (
            ' { "i": 1, "f": 1.0, "z": -0, "n": 1.234567890123456789e-200, '
            '"b": true, "text": "a b\\t\\n\\\" c", "π": "∫ x² dx", '
            '"rows": [{"x": null}, {}, {"x": ""}], "empty": [] }\n'
        )
        expected = (
            '{"i":1,"f":1.0,"z":-0,"n":1.234567890123456789e-200,'
            '"b":true,"text":"a b\\t\\n\\\" c","π":"∫ x² dx",'
            '"rows":[{"x":null},{},{"x":""}],"empty":[]}'
        )
        result = prepare_context(original, OptimizationConfig(compact_json=True))
        self.assertEqual(result.text, expected)
        self.assertEqual(result.measurement.status, "applied")
        self.assertLess(result.measurement.final_bytes, result.measurement.baseline_bytes)

    def test_rejects_invalid_or_ambiguous_json(self):
        for original in ('{"a":1,"a":2}', '{"x":NaN}', '{"x":Infinity}', '[1,]', '[1 2]'):
            with self.subTest(original=original):
                result = prepare_context(original, OptimizationConfig(compact_json=True))
                self.assertEqual(result.text, original)
                self.assertEqual(result.measurement.status, "fallback")

    def test_runtime_gate_rejects_changed_value(self):
        with patch.object(compact_json, "_LEXICAL") as lexical:
            lexical.sub.return_value = '{"n":true}'
            result = prepare_context('{"n":1}', OptimizationConfig(compact_json=True))
            self.assertEqual(result.text, '{"n":1}')
            self.assertEqual(result.measurement.status, "fallback")

    def test_seeded_structural_corpus(self):
        rng = random.Random(1109)
        values = [None, True, False, 1, 1.0, -0.0, 2**100, "π\n  x\\\"", "", {}, []]
        for _ in range(200):
            original = json.dumps(
                {"rows": [{"id": i, "value": rng.choice(values)} for i in range(20)]},
                ensure_ascii=False,
                indent=2,
            )
            expected = json.dumps(json.loads(original), ensure_ascii=False, separators=(",", ":"))
            self.assertEqual(compact_json.encode(original), expected)

    def test_measurement_keeps_signed_delta_and_unknown(self):
        original = '{ "x": 1 }'
        tokenizer = TokenCounter(
            "test-counter-not-a-model", lambda text: 10 if text == original else 12
        )
        result = prepare_context(
            original, OptimizationConfig(compact_json=True), tokenizer=tokenizer
        )
        self.assertEqual(result.measurement.saved_tokens, -2)
        broken = TokenCounter("unavailable", lambda text: -1)
        result = prepare_context(original, OptimizationConfig(compact_json=True), tokenizer=broken)
        self.assertIsNone(result.measurement.saved_tokens)
        self.assertEqual(result.measurement.status, "applied")

    def test_snapshot_and_preferences_are_strict(self):
        config = OptimizationConfig.from_preferences({"compact_json": True})
        self.assertEqual(OptimizationConfig.from_snapshot(config.snapshot()), config)
        self.assertEqual(OptimizationConfig.from_preferences({}), OptimizationConfig(version=3))
        legacy = {"version": 1, "compact_json": True}
        self.assertEqual(OptimizationConfig.from_snapshot(legacy).snapshot(), legacy)
        combined = OptimizationConfig.from_preferences({"compact_json": True, "toon": True})
        self.assertTrue(combined.enabled)
        self.assertEqual(combined.preferences(), {"compression": True})
        self.assertEqual(combined.snapshot(), {"version": 3, "compression": True})
        self.assertEqual(OptimizationConfig.from_snapshot(combined.snapshot()), combined)
        for invalid in ({"compact_json": 1}, {"compression": 1}, {"unknown": True}, None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                OptimizationConfig.from_preferences(invalid)
        for invalid in ({"version": True, "compact_json": True}, {"version": 2}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                OptimizationConfig.from_snapshot(invalid)

    def test_unexpected_encoder_failure_preserves_original(self):
        original = '{ "x": 1 }'
        with patch.object(compact_json, "encode", side_effect=RuntimeError("injected")):
            result = prepare_context(original, OptimizationConfig(compact_json=True))
        self.assertEqual(result.text, original)
        self.assertEqual(result.measurement.status, "fallback")

    def test_rejects_nonboolean_config(self):
        with self.assertRaises(ValueError):
            OptimizationConfig(compact_json=1)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
