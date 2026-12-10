"""Offline portability acceptance, with explicit baseline/adapter evidence tiers.

Run --baseline against main; --adapter requires the B1/B4 implementations.
Neither tier certifies migrated domain-to-adapter wiring. No live network.
"""

import argparse
import asyncio
import importlib
import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import httpx


def baseline() -> None:
    from inference_acceptance_harness import self_test
    from papers_part2 import test_paper_checkpoint_portability_keeps_saved_sections_and_call_history
    from research_sessions_part4 import (
        test_emailed_project_import_resumes_under_recipient_provider,
        test_resume_saved_pending_pair_after_import,
        test_unknown_provider_attempt_keeps_held_session_cost,
    )

    self_test()
    with TemporaryDirectory(prefix="sigma-portability-") as directory:
        root = Path(directory)
        asyncio.run(
            test_emailed_project_import_resumes_under_recipient_provider(root / "sender.sigma")
        )
        asyncio.run(test_resume_saved_pending_pair_after_import(root / "research.sigma"))
    test_paper_checkpoint_portability_keeps_saved_sections_and_call_history()
    test_unknown_provider_attempt_keeps_held_session_cost()
    print("PASS legacy actual research/import/resume and paper checkpoint baselines")
    print("NOT COVERED: production cross-family research/paper dispatch and export sanitization")


class FixtureAuthority:
    """Independent in-memory test authority; never claim production ledger coverage."""

    def __init__(self, adapter: Any) -> None:
        self.adapter = adapter
        self.credentials: dict[str, tuple[Any, dict[str, str]]] = {}
        self.admissions: dict[str, tuple[Any, str]] = {}
        self.receipts: dict[str, Any] = {}

    async def resolve(self, binding: Any) -> Any:
        from sigma.projects import ProjectError

        current = self.credentials.get(binding.connection_id)
        if current is None or current[0] != binding:
            raise ProjectError("Fixture connection unavailable or stale")
        _, credential = current
        return self.adapter.CredentialLease(binding, credential)

    async def before_dispatch(self, wire: Any, lease: Any, claim: str) -> None:
        from sigma.projects import ProjectError

        expected, _ = self.credentials[wire.binding.connection_id]
        assert expected == lease.binding == wire.binding
        identifier = wire.binding.attempt_id
        if identifier in self.admissions:
            raise ProjectError("Duplicate fixture attempt")
        self.admissions[identifier] = (wire, claim)

    async def finish(self, binding: Any, receipt: Any, claim: str) -> None:
        admitted = self.admissions.get(binding.attempt_id)
        if admitted is None or admitted[1] != claim:
            return
        assert admitted[0].binding == binding
        assert binding.attempt_id not in self.receipts
        self.receipts[binding.attempt_id] = receipt


async def mixed_adapter() -> None:
    # Imports deliberately occur only in this explicit tier. Missing production
    # modules cause a hard failure, not a skip or a fabricated success.
    from inference_acceptance_harness import verify

    from sigma.projects import ProjectError

    adapter = importlib.import_module("sigma.inference_adapter")
    vertex = importlib.import_module("sigma.inference_vertex")
    routing = importlib.import_module("sigma.provider_routing")
    vertex_fixture = importlib.import_module("test_inference_vertex_1337")
    httpx2 = importlib.import_module("httpx2")
    authority = FixtureAuthority(adapter)
    limits = adapter.Limits(10, 20000, 20000, 1000)
    first = adapter.InferenceBinding(
        owner="user-a",
        project="project-a",
        operation_id="session",
        attempt_id="a1",
        connection_id="openai-a",
        family="openai",
        kind="chatgpt_sponsored",
        funding="sponsored",
        inference_principal="user-a",
        billing_project=None,
        location=None,
        authorization_generation="g1",
        model="legacy",
        effort="high",
    )
    second = replace(
        vertex_fixture.BINDING,
        owner=first.owner,
        project=first.project,
        operation_id=first.operation_id,
        attempt_id="a2",
        connection_id="vertex-a",
    )
    third = replace(
        first,
        attempt_id="a3",
        connection_id="openai-b",
        authorization_generation="g3",
        model="gpt-6-luna",
    )
    dispatches: list[str] = []
    history = ["Original evidence"]

    def choose(binding: Any, provider: str, credential: dict[str, str]) -> None:
        # Only the new connection is authorized. The old connection is
        # deliberately unavailable; no automatic fallback is possible.
        authority.credentials.clear()
        authority.credentials[binding.connection_id] = (binding, credential)
        option = routing.ConnectionOption(
            binding.owner, binding.connection_id, provider, "available", True
        )
        selection = routing.resolve_selection(
            owner=binding.owner,
            options=(option,),
            requested=binding.connection_id,
            last_selected={},
            sponsor_eligible=True,
        )
        assert selection.effective == binding.connection_id
        denied = routing.resolve_selection(
            owner=binding.owner,
            options=(option,),
            requested="old-unavailable",
            last_selected={},
            sponsor_eligible=True,
        )
        assert denied.effective is None

    async def openai_call(binding: Any, answer: str, *, lose: bool = False) -> Any:
        token = "fixture-" + binding.connection_id
        choose(
            binding, "chatgpt_sponsored", {"mode": "api_key", "status": "connected", "token": token}
        )
        payload = {
            "model": binding.model,
            "reasoning": {"effort": binding.effort},
            "store": False,
            "input": "\n".join(history),
            "max_output_tokens": 1000,
        }
        prepared = adapter.prepare_openai(binding, payload, limits)

        async def handle(request: httpx.Request) -> httpx.Response:
            admitted, _ = authority.admissions[binding.attempt_id]
            assert request.content == admitted.body
            assert request.headers["authorization"] == "Bearer " + token
            assert request.url.host == "api.openai.com"
            assert json.loads(request.content)["input"] == "\n".join(history)
            assert "previous_response_id" not in json.loads(request.content)
            assert b"OPAQUE-OLD-SENTINEL" not in request.content
            assert b"OPAQUE-VERTEX-SENTINEL" not in request.content
            for previous in ("fixture-openai-a", "fixture-vertex", "fixture-openai-b"):
                assert previous.encode() not in request.content
            dispatches.append(binding.attempt_id)
            if lose:
                raise httpx.ReadError("Synthetic ambiguous loss", request=request)
            return httpx.Response(
                200,
                json={
                    "model": binding.model,
                    "status": "completed",
                    "output": [
                        {"type": "message", "content": [{"type": "output_text", "text": answer}]}
                    ],
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens_details": {"reasoning_tokens": 0},
                    },
                },
            )

        return await adapter.dispatch_openai(
            prepared, limits=limits, authority=authority, transport=httpx.MockTransport(handle)
        )

    raw = await openai_call(first, "Accepted OpenAI finding")
    history.append(raw["output"][0]["content"][0]["text"])
    old_native = vertex.NativeContinuation(
        first.native_scope(),
        tuple(vertex.semantic_messages([vertex.SemanticTurn("model", "OPAQUE-OLD-SENTINEL")])),
    )
    choose(second, "gemini", {"access_token": "fixture-vertex"})
    assert old_native.for_attempt(second) is None
    # Negative control: deliberately pin a NEW attempt to the former provider.
    # Exercise the actual adapter, not just the inventory resolver.
    stale = replace(first, attempt_id="stale-pin")
    stale_payload = {
        "model": stale.model,
        "reasoning": {"effort": stale.effort},
        "store": False,
        "input": history[0],
        "max_output_tokens": 1000,
    }

    async def forbidden(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("Unavailable former connection reached the wire")

    try:
        await adapter.dispatch_openai(
            adapter.prepare_openai(stale, stale_payload, limits),
            limits=limits,
            authority=authority,
            transport=httpx.MockTransport(forbidden),
        )
    except ProjectError:
        pass
    else:
        raise AssertionError("Former unavailable connection was admitted")
    assert stale.attempt_id not in authority.admissions
    assert stale.attempt_id not in authority.receipts
    turns = [
        vertex.SemanticTurn("user", history[0]),
        vertex.SemanticTurn("model", history[1]),
        vertex.SemanticTurn("user", "Continue"),
    ]
    capability = replace(vertex_fixture.CAPABILITY, connection_id=second.connection_id)

    async def handle_vertex(request: Any) -> Any:
        admitted, _ = authority.admissions[second.attempt_id]
        assert admitted.body == request.content
        assert request.headers["authorization"] == "Bearer fixture-vertex"
        assert request.url.host == "aiplatform.googleapis.com"
        assert second.billing_project in request.url.path
        wire = request.content.decode()
        assert all(item in wire for item in history)
        assert "OPAQUE-OLD-SENTINEL" not in wire and "fixture-openai-a" not in wire
        dispatches.append(second.attempt_id)
        return httpx2.Response(
            200,
            json={
                "responseId": "fixture-vertex-receipt",
                "modelVersion": second.model,
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": '{"result":"Accepted Vertex finding"}'}],
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 100,
                    "candidatesTokenCount": 30,
                    "thoughtsTokenCount": 10,
                    "cachedContentTokenCount": 20,
                    "totalTokenCount": 140,
                },
            },
        )

    result = await vertex.dispatch_vertex(
        second,
        capability=capability,
        messages=vertex.semantic_messages(turns),
        schema=vertex_fixture.Answer,
        limits=limits,
        authority=authority,
        transport=httpx2.MockTransport(handle_vertex),
    )
    history.append(result.result)
    vertex_native = vertex.NativeContinuation(
        second.native_scope(),
        tuple(vertex.semantic_messages([vertex.SemanticTurn("model", "OPAQUE-VERTEX-SENTINEL")])),
    )
    assert vertex_native.for_attempt(third) is None
    raw = await openai_call(third, "Accepted return finding")
    history.append(raw["output"][0]["content"][0]["text"])
    assert dispatches == ["a1", "a2", "a3"]
    assert [authority.admissions[key][0].binding for key in dispatches] == [first, second, third]
    assert all(authority.receipts[key].state == "terminal" for key in dispatches)
    assert authority.receipts["a2"].usage.output_tokens == 40
    assert history == [
        "Original evidence",
        "Accepted OpenAI finding",
        "Accepted Vertex finding",
        "Accepted return finding",
    ]

    # A distinct unknown-charge attempt, then try the very same attempt again.
    # The observed physical count and immutable claim/receipt must not change.
    uncertain = replace(first, attempt_id="ambiguous", operation_id="resume")
    try:
        await openai_call(uncertain, "", lose=True)
    except httpx.ReadError:
        pass
    else:
        raise AssertionError("Expected ambiguous transport loss")
    receipt = authority.receipts[uncertain.attempt_id]
    original_claim = authority.admissions[uncertain.attempt_id][1]
    try:
        await openai_call(uncertain, "", lose=True)
    except ProjectError:
        pass
    else:
        raise AssertionError("Ambiguous attempt was replayed")
    assert receipt.state == "unknown"
    assert authority.receipts[uncertain.attempt_id] is receipt
    assert authority.admissions[uncertain.attempt_id][1] == original_claim
    binding = authority.admissions[uncertain.attempt_id][0].binding
    observed = {
        "operation": binding.operation_id,
        "connection": binding.connection_id,
        "provider": binding.family,
        "model": binding.model,
        "principal": binding.inference_principal,
        "project": binding.project,
        "outcome": "interrupted",
        "spend": "unknown_held",
        "accepted": False,
        "dispatches": dispatches.count(binding.attempt_id),
    }
    # The held classification describes fixture-authority state only.
    verify("ambiguous_resume", [observed])
    for changed in (
        {**observed, "dispatches": 2},
        {**observed, "spend": "known"},
        {**observed, "connection": "openai-b"},
    ):
        try:
            verify("ambiguous_resume", [changed])
        except AssertionError:
            pass
        else:
            raise AssertionError("Acceptance oracle admitted mutated evidence")
    print("PASS isolated real OpenAI/Vertex/OpenAI adapters, exact mock wire and claim fencing")
    print("NOT COVERED: migrated domain dispatch, production durable ledger, live providers")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tier", choices=("baseline", "adapter"))
    args = parser.parse_args()
    if args.tier == "baseline":
        baseline()
    else:
        asyncio.run(mixed_adapter())


if __name__ == "__main__":
    main()
