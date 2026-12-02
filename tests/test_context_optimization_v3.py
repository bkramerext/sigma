"""Provider-free v3 compression regression tests."""

import asyncio
import hashlib
import json
import unittest
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from sigma import research_metrics
from sigma.context_optimization import (
    OptimizationConfig,
    background,
    diagnostics,
    headroom_codec,
    pipeline,
    structural,
    tokenization,
    wire_context,
)


def count(text: str) -> int:
    # Deterministic test-only cost function, not a model tokenizer.
    return len(text)


def example() -> str:
    return json.dumps(
        {
            "cycle": 1,
            "prior_artifacts": [
                {"description": "Repeated research evidence. " * 40, "sequence": i}
                for i in range(20)
            ],
            "$s": "literal marker",
            "$r": 3,
            "~0": True,
            "$h": "ordinary field",
        },
        ensure_ascii=False,
    )


class V3Tests(unittest.TestCase):
    def test_structural_roundtrip_and_marker_collision(self):
        original = example()
        encoded = structural.encode(original, count)
        self.assertLess(count(encoded), count(original))
        self.assertEqual(structural.decode(structural.parse(encoded)), json.loads(original))
        pipeline.verify(original, pipeline.HEADER + encoded)

    def test_structural_preserves_precision_or_reverts(self):
        original = '{"a":1.234567890123456789e-200,"b":-0,"c":true}'
        try:
            encoded = structural.encode(original, count)
        except ValueError:
            return
        self.assertEqual(encoded, original)

    def test_order_repair_with_conflicting_orders(self):
        original = [{"z": 1, "a": "x"}, {"a": "y", "z": 2}]
        restored = [{"a": "x", "z": 1}, {"a": "y", "z": 2}]
        order = headroom_codec._order_metadata(original, restored)
        fixed = headroom_codec._restore_order(restored, order)
        self.assertEqual(structural.compact(fixed), structural.compact(original))

    def test_order_repair_rejects_extra_fields(self):
        with self.assertRaises(ValueError):
            headroom_codec._restore_order(
                [{"a": 1}],
                {"orders": [["a"]], "exceptions": [[[0], ["a", "b"]]]},
            )

    def test_stage_failure_preserves_structural_savings(self):
        original = example()
        with patch.object(headroom_codec, "encode", side_effect=RuntimeError("unavailable")):
            prepared = pipeline.prepare(original, count, measure=True)
        self.assertEqual(prepared.metadata["stage_statuses"]["headroom"], "fallback")
        self.assertEqual(prepared.metadata["stage_statuses"]["structural"], "applied")
        self.assertEqual(prepared.metadata["stage_statuses"]["json"], "not_attempted")
        pipeline.verify(original, prepared.text)

    def test_json_fallback_and_none(self):
        original = '{"a": 1}'
        with (
            patch.object(structural, "encode", side_effect=ValueError("rejected")),
            patch.object(headroom_codec, "encode", side_effect=ValueError("rejected")),
        ):
            prepared = pipeline.prepare(original, count, measure=True)
            self.assertEqual(prepared.text, '{"a":1}')
            self.assertEqual(prepared.metadata["stage_statuses"]["json"], "applied")
            no_savings = pipeline.prepare('{"a":1}', count, measure=True)
            self.assertEqual(no_savings.text, '{"a":1}')
            self.assertFalse(no_savings.metadata["stages"])

    def test_missing_tokenizer_never_attempts_encoder(self):
        original = example()
        with patch.object(structural, "encode", side_effect=AssertionError("unexpected")) as s:
            result = pipeline.prepare(original, None, measure=True)
        s.assert_not_called()
        self.assertEqual(result.text, original)
        self.assertIsNone(result.metadata["saved_tokens"])

    def test_disabled_and_quote_do_not_encode(self):
        original = example()
        for enabled, measure in ((False, True), (True, False)):
            with patch.object(structural, "encode") as s:
                result, _ = wire_context.prepare_input(
                    original,
                    OptimizationConfig(version=3, compression=enabled),
                    model="test",
                    measure=measure,
                )
                s.assert_not_called()
            self.assertEqual(result, original)

    def test_disabled_verifier_rejects_compressed_wire(self):
        original = example()
        with self.assertRaises(ValueError):
            wire_context.verify_context(
                original,
                pipeline.HEADER + structural.encode(original, count),
                OptimizationConfig(version=3),
            )

    def test_decoder_reference_type_and_expansion_limit(self):
        envelope = {
            "codec": structural.CODEC,
            "instructions": structural.INSTRUCTIONS,
            "layers": ["S"],
            "data": {"kind": "S", "marker": "$s", "values": ["a" * 1000], "data": [{"$s": True}]},
        }
        with self.assertRaises(ValueError):
            structural.decode(envelope)
        envelope["data"]["data"] = [{"$s": 0}] * 1100
        with self.assertRaises(ValueError):
            structural.decode(envelope)

    def test_common_decoder_contains_optional_failures(self):
        from sigma.context_optimization import mixed, toon

        for header, target, method in (
            (mixed.HEADER, toon, "codec"),
            (pipeline.HEADER, pipeline, "decode"),
        ):
            with (
                self.subTest(header=header),
                patch.object(target, method, side_effect=RuntimeError("decoder unavailable")),
                self.assertRaises(ValueError),
            ):
                wire_context.decode_context(header + "{}")

    def test_local_vocabulary_missing_corrupt_and_recovered_without_fetch(self):
        raw = b"YQ== 0\n"
        fake = SimpleNamespace(
            __version__=tokenization.PINNED_VERSION,
            Encoding=lambda **kwargs: SimpleNamespace(encode_ordinary=lambda value: list(value)),
        )
        tokenization._local_counter.cache_clear()
        self.addCleanup(tokenization._local_counter.cache_clear)
        with (
            TemporaryDirectory() as directory,
            patch.dict("os.environ", {"TIKTOKEN_CACHE_DIR": directory}),
            patch.object(tokenization, "import_module", return_value=fake),
            patch.object(tokenization, "VOCAB_SHA256", hashlib.sha256(raw).hexdigest()),
            patch("socket.socket.connect", side_effect=AssertionError("network prohibited")),
            patch("socket.getaddrinfo", side_effect=AssertionError("DNS prohibited")),
        ):
            self.assertIsNone(tokenization.counter_for_model("gpt-6-luna"))
            path = tokenization._vocab_path()
            path.write_bytes(b"corrupt")
            self.assertIsNone(tokenization.counter_for_model("gpt-6-luna"))
            path.write_bytes(raw)
            counter = tokenization.counter_for_model("gpt-6-luna")
            self.assertIsNotNone(counter)
            assert counter is not None
            self.assertEqual(counter.count("abc"), 3)

    def test_real_headroom_rejects_expansion_before_materialization(self):
        from importlib.util import find_spec

        if find_spec("headroom") is None:
            self.skipTest("optional real decoder is not installed")
        _, module = headroom_codec._modules()
        # One repeated dictionary value would exceed one megabyte if expanded.
        wire = "[2000]{value:string} __dict:1\n@value=" + json.dumps(["x" * 1000])
        wire += "\n" + "0\n" * 2000
        with (
            patch.object(
                module, "expand_compacted", side_effect=AssertionError("expanded")
            ) as expand,
            self.assertRaisesRegex(ValueError, "expanded size limit"),
        ):
            headroom_codec._safe_expand(wire, module)
        expand.assert_not_called()

    def test_plain_measurement_cache_is_metadata_bound_and_isolated(self):
        original = example()
        config = OptimizationConfig.for_new_session()
        _, meta = wire_context.prepare_input(
            original, config, model="gpt-6.1-sol", measure=False
        )
        body = {"input": original}
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        digest = hashlib.sha256(raw).hexdigest()
        audit = {
            "request_body": body,
            "request_body_sha256": digest,
            "request_body_bytes": len(raw),
            "reserved_request_sha256": digest,
            "context_optimization": {
                **meta,
                "version": 1,
                "config": config.snapshot(),
                "scope": "context_text",
                "baseline_request_sha256": digest,
                "baseline_request_bytes": len(raw),
                "final_request_bytes": len(raw),
            },
        }
        with (
            patch.dict(research_metrics._measurement_cache, clear=True),
            patch.object(
                diagnostics, "verified_measurement", wraps=diagnostics.verified_measurement
            ) as verify,
        ):
            first = research_metrics._measurement_for_verified_wire(config, audit)
            self.assertIsNotNone(first)
            assert first is not None
            first["stage_statuses"]["structural"] = "corrupt"
            second = research_metrics._measurement_for_verified_wire(config, audit)
            assert second is not None
            self.assertNotEqual(first, second)
            self.assertEqual(verify.call_count, 1)
            audit["reserved_request_sha256"] = "0" * 64
            self.assertIsNone(research_metrics._measurement_for_verified_wire(config, audit))
            self.assertEqual(verify.call_count, 2)
            audit["reserved_request_sha256"] = digest
            audit["context_optimization"]["baseline_request_bytes"] += 1
            self.assertIsNone(research_metrics._measurement_for_verified_wire(config, audit))
            self.assertEqual(verify.call_count, 3)

    def test_stage_accounting_reconstructs_actual_intermediate(self):
        original = example()
        with patch.object(headroom_codec, "encode", side_effect=ValueError("unavailable")):
            prepared = pipeline.prepare(original, count, measure=True)
        config = OptimizationConfig(version=3, compression=True)
        base_body = {"input": original}
        body = {"input": prepared.text}

        def wire(value):
            return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()

        sha = hashlib.sha256(wire(body)).hexdigest()
        meta = {
            **prepared.metadata,
            "version": 1,
            "config": config.snapshot(),
            "scope": "context_text",
            "baseline_request_sha256": hashlib.sha256(wire(base_body)).hexdigest(),
            "baseline_request_bytes": len(wire(base_body)),
            "final_request_bytes": len(wire(body)),
        }
        audit = {
            "request_body": body,
            "request_body_sha256": sha,
            "request_body_bytes": len(wire(body)),
            "reserved_request_sha256": sha,
            "context_optimization": meta,
        }
        row = diagnostics.verified_measurement(config, audit)
        self.assertIsNotNone(row)
        assert row is not None
        self.assertTrue(row["stage_accounting_verified"])
        self.assertEqual(sum(s["saved_bytes"] for s in row["stages"]), row["saved_context_bytes"])
        summary = diagnostics.summarize(
            config,
            [{"role": "investigator", "context_optimization": row}],
            complete=True,
        )
        self.assertEqual(summary["stages"]["structural"]["applied_attempts"], 1)
        self.assertIsNone(summary["saved_tokens"])
        meta["stages"][0]["after_bytes"] += 1
        corrupt = diagnostics.verified_measurement(config, audit)
        assert corrupt is not None
        self.assertFalse(corrupt["stage_accounting_verified"])


class BoundedPreparationTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_and_cancellation_keep_live_worker_slots(self):
        loop = asyncio.get_running_loop()
        entered = [asyncio.Event(), asyncio.Event()]
        release = Event()
        finished = [asyncio.Event(), asyncio.Event()]

        def blocked(index):
            loop.call_soon_threadsafe(entered[index].set)
            try:
                release.wait(5)
                return index
            finally:
                loop.call_soon_threadsafe(finished[index].set)

        with patch.object(background, "PREPARATION_TIMEOUT_SECONDS", 0.5):
            first = asyncio.create_task(background.prepare_bounded(lambda: blocked(0)))
            second = asyncio.create_task(background.prepare_bounded(lambda: blocked(1)))
            try:
                await asyncio.wait_for(asyncio.gather(*(event.wait() for event in entered)), 2)
                second.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await second
                self.assertIsNone(await first)
                # Both callers have gone away; both threads are still alive.
                self.assertIsNone(await background.prepare_bounded(lambda: "unexpected"))
            finally:
                release.set()
                await asyncio.wait_for(asyncio.gather(*(event.wait() for event in finished)), 5)
        # Done callbacks release slots after the callable exits, not at timeout.
        value = None
        for _ in range(100):
            value = await background.prepare_bounded(lambda: "available")
            if value == "available":
                break
            await asyncio.sleep(0.01)
        self.assertEqual(value, "available")


if __name__ == "__main__":
    unittest.main()
