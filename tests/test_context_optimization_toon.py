"""Official-codec round trips and fail-safe mixed context candidate tests."""

import json
import runpy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sigma.context_optimization import TokenCounter, mixed, toon


class ToonCandidateTests(unittest.TestCase):
    def test_eligibility(self):
        self.assertTrue(toon.eligible([{"a": 1, "b": None}, {"a": 2, "b": True}]))
        self.assertTrue(toon.eligible([{"a": [{"ref": "s1"}]}, {"a": [{"ref": "s2"}]}]))
        for value in (
            [],
            [{"x": 1}],
            [{"a": 1}, {"b": 2}],
            [{"a": (1,)}, {"a": (2,)}],
            [{"a": float("nan")}, {"a": 1}],
        ):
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

    def test_rejects_non_json_decoder_types(self):
        for value in ((1, 2), {1: "x"}, {"nested": (1,)}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                toon._typed_signature(value)

    def test_optional_initialization_failure_is_contained(self):
        with patch.object(toon, "import_module", side_effect=RuntimeError("internal detail")):
            result = mixed.prepare_candidate('{"x": 1}', compact=True, use_toon=True)
        self.assertEqual(result.text, '{"x":1}')
        self.assertEqual(result.status, "toon_initialization_failed")
        with patch.object(toon, "import_module", return_value=object()):
            result = mixed.prepare_candidate('{"x": 1}', compact=True, use_toon=True)
        self.assertEqual(result.status, "toon_version_mismatch")

    def test_original_numeric_lexeme_and_control_are_preserved(self):
        for source in ('{"x": -0}', '{"x": 1e0}', '{"x": 0.1234567890123456789}'):
            with self.subTest(source=source), patch.object(toon, "codec", return_value=object()):
                result = mixed.prepare_candidate(source, compact=False, use_toon=True)
                self.assertEqual(result.text, source)
                self.assertEqual(result.status, "toon_numeric_precision")
        source = '{\n  "x": 1\n}'
        with patch.object(toon, "codec", return_value=object()):
            result = mixed.prepare_candidate(source, compact=False, use_toon=True)
        self.assertEqual(result.text, source)
        self.assertEqual(result.status, "toon_noncanonical_control")

    def test_mixed_decoder_rejects_codec_domain_and_shape(self):
        class InvalidCodec:
            def __init__(self, result):
                self.result = result

            def loads(self, value, *, strict):
                return self.result

        frame = mixed.HEADER + (
            '{"json_context":{},"toon_blocks":{"rows":"encoded"},"key_order":["rows"]}'
        )
        for value in (
            {"rows": ({"x": 1}, {"x": 2})},
            {"rows": [{1: "x"}, {1: "y"}]},
            {"rows": [{"x": float("inf")}, {"x": 2}]},
            {"rows": [{"x": 1}]},
            {"rows": [{"x": 1}, {"y": 2}]},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                mixed.decode(frame, InvalidCodec(value))

    def test_actual_json_stage_survives_unavailable_toon(self):
        from sigma.context_optimization import compact_json

        original = '{"x": 1, "y": 2}'
        real_encode = compact_json.encode
        with (
            patch.object(
                compact_json, "encode", side_effect=[ValueError("transient"), real_encode(original)]
            ),
            patch.object(toon, "codec", side_effect=ImportError("absent")),
        ):
            standalone = mixed.prepare_candidate(original, compact=True, use_toon=False)
            combined = mixed.prepare_candidate(original, compact=True, use_toon=True)
        self.assertEqual(standalone.json_measurement.status, "fallback")
        self.assertEqual(combined.json_measurement.status, "applied")
        self.assertEqual(combined.toon_status, "toon_unavailable")
        self.assertGreater(
            combined.json_measurement.baseline_bytes - combined.json_measurement.final_bytes, 0
        )
        self.assertEqual(combined.json_measurement.final_bytes, len(combined.text.encode("utf-8")))

    def test_unknown_candidate_measurement_is_not_no_benefit(self):
        original = json.dumps({"rows": [{"x": 1}, {"x": 2}]})

        def count(text):
            if "encoded" in text:
                raise RuntimeError("unavailable")
            return len(text)

        with (
            patch.object(toon, "codec", return_value=object()),
            patch.object(toon, "encode_block", return_value="encoded"),
        ):
            result = mixed.prepare_candidate(
                original, compact=False, use_toon=True, tokenizer=TokenCounter("test", count)
            )
        self.assertEqual(result.text, original)
        self.assertEqual(result.toon_status, "toon_token_count_unavailable")
        self.assertEqual(result.block_counts["token_count_unavailable"], 1)
        self.assertEqual(result.block_counts["no_marginal_benefit"], 0)

    def test_benchmark_uses_matched_coverage_and_actual_stage_deltas(self):
        from sigma.context_optimization import compact_json

        benchmark = runpy.run_path(
            str(Path(__file__).resolve().parents[1] / "scripts/benchmark_context_optimization.py")
        )["benchmark"]
        first = '{"x": 1, "y": 2}'
        second = '{"x": 3, "y": 4}'
        first_compact = compact_json.encode(first)
        second_compact = compact_json.encode(second)

        def count(text):
            if text == second_compact:
                raise RuntimeError("unmeasured")
            return len(text)

        with TemporaryDirectory() as directory:
            path = Path(directory) / "requests.jsonl"
            path.write_text(
                "\n".join(json.dumps({"body": {"input": value}}) for value in (first, second)),
                encoding="utf-8",
            )
            with (
                patch.object(
                    compact_json,
                    "encode",
                    side_effect=[
                        ValueError("transient"),
                        first_compact,
                        second_compact,
                        second_compact,
                    ],
                ),
                patch.object(toon, "codec", side_effect=ImportError("absent")),
            ):
                report = benchmark(path, TokenCounter("test", count))
        arms = report["configurations"]
        baseline = arms["000-baseline"]
        combined = arms["110-json-toon"]
        self.assertEqual(baseline["measured_requests"], 2)
        self.assertEqual(combined["measured_requests"], 1)
        self.assertEqual(report["comparative_token_coverage"]["matched_requests"], 1)
        self.assertEqual(baseline["matched_baseline_tokens"], combined["matched_baseline_tokens"])
        self.assertEqual(arms["100-json"]["rows"][0]["json_status"], "fallback")
        row = combined["rows"][0]
        self.assertGreater(row["json_stage_saved_tokens"], 0)
        self.assertEqual(row["toon_stage_saved_tokens"], 0)
        self.assertEqual(
            combined["matched_json_stage_saved_tokens"]
            + combined["matched_toon_stage_saved_tokens"],
            combined["matched_saved_tokens"],
        )

    def test_real_codec_mixed_round_trip(self):
        try:
            module = toon.codec()
        except toon.CodecUnavailable as exc:
            if str(exc) != "toon_unavailable":
                raise
            self.skipTest("Install toon-format==1.2.0 to exercise the real optional codec")
        original = {
            "proof": '∫ x² dx\n  Preserve whitespace, braces and quotes: "{}"',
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

    def test_real_codec_nested_record_round_trip(self):
        try:
            module = toon.codec()
        except toon.CodecUnavailable as exc:
            if str(exc) != "toon_unavailable":
                raise
            self.skipTest("Install toon-format==1.2.0 to exercise the real optional codec")
        rows = [
            {
                "id": f"obligation-{i}",
                "source_refs": [
                    {"source_id": "s1", "excerpt": "α  β\nline two"},
                    {"source_id": "s2", "excerpt": "x² + y² = z²"},
                ],
                "status": "open",
            }
            for i in range(4)
        ]
        encoded = toon.encode_block("obligation_ledger", rows, module)
        self.assertEqual(module.loads(encoded, strict=True), {"obligation_ledger": rows})

    def test_mixed_decoder_rejects_duplicate_field(self):
        value = mixed.HEADER + (
            '{"json_context":{"a":1},"toon_blocks":{"a":"anything"},"key_order":["a"]}'
        )
        with self.assertRaises(ValueError):
            mixed.decode(value, None)


if __name__ == "__main__":
    unittest.main()
