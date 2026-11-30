"""Provider-free transport isolation and liability tests."""

import json
import unittest
from hashlib import sha256
from unittest.mock import AsyncMock, patch

from sigma import research_curation_transport as transport
from sigma.projects import ProjectError


class TransportTests(unittest.IsolatedAsyncioTestCase):
    def test_streaming_holds_full_ceiling_and_binding_is_immutable(self):
        prices = {"input": 0.1, "cache_write": 0.125, "output": 0.5}
        api = transport.liability(
            2000,
            requested_output_bound=1024,
            provider_output_bound=128000,
            mode="api_key",
            prices=prices,
        )
        stream = transport.liability(
            2000,
            requested_output_bound=1024,
            provider_output_bound=128000,
            mode="chatgpt",
            prices=prices,
        )
        self.assertEqual(api.output_bound, 1024)
        self.assertEqual(stream.output_bound, 128000)
        self.assertGreater(stream.cost_hold, api.cost_hold)
        self.assertEqual(stream.token_hold, 138192)
        binding = {
            "identity": "fixture",
            "mode": "chatgpt",
            "status": "connected",
            "transport": "personal_worker",
            "worker_binding": "binding",
            "token": "",
        }
        digest = sha256(b"fixture").hexdigest()
        self.assertTrue(transport.same_binding(binding, binding, identity_hash=digest))
        for change in (
            {"mode": "api_key"},
            {"transport": "sponsored"},
            {"worker_binding": "different"},
            {"identity": "different"},
            {"status": "disconnected"},
        ):
            self.assertFalse(
                transport.same_binding(binding, {**binding, **change}, identity_hash=digest)
            )

    async def test_personal_failure_does_not_fall_back_to_direct_http(self):
        binding = {
            "identity": "fixture",
            "mode": "chatgpt",
            "status": "connected",
            "transport": "personal_worker",
            "worker_binding": "binding",
            "token": "",
        }
        payload = {"model": "fixture-model", "stream": True}
        encoded = json.dumps(payload).encode()
        with (
            patch.object(
                transport.model_dispatch,
                "private_response_if_selected",
                new=AsyncMock(side_effect=ProjectError("worker unavailable")),
            ) as worker,
            patch.object(transport.httpx, "AsyncClient") as direct,
        ):
            with self.assertRaises(ProjectError):
                await transport.dispatch(binding, payload, encoded, request_id="fixture", timeout=1)
            worker.assert_awaited_once()
            direct.assert_not_called()

    async def test_personal_transport_uses_worker_request_identity(self):
        binding = {
            "identity": "fixture",
            "mode": "chatgpt",
            "status": "connected",
            "transport": "personal_worker",
            "worker_binding": "binding",
            "token": "",
        }
        payload = {"model": "fixture-model", "stream": True}
        identifier = "a" * 64
        with (
            patch.object(
                transport.model_dispatch,
                "private_response_if_selected",
                new=AsyncMock(return_value={"status": "completed"}),
            ) as worker,
            patch.object(transport.httpx, "AsyncClient") as direct,
        ):
            result, rejected = await transport.dispatch(
                binding, payload, json.dumps(payload).encode(), request_id=identifier, timeout=1
            )
            self.assertEqual(result, {"status": "completed"})
            self.assertFalse(rejected)
            assert worker.await_args is not None
            self.assertEqual(worker.await_args.kwargs["request_id"], identifier[:32])
            direct.assert_not_called()


if __name__ == "__main__":
    unittest.main()
