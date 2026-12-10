"""Isolated A1 compatibility probe; no real model, credential or network calls.

Run from a configured SIGMA checkout:
    uv run --with 'pydantic-ai-slim[openai,google]==2.79.0' python spikes/pydantic_ai_1333.py direct

This is a candidate probe and baseline wire replay, not production inference.
"""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import ExitStack
from dataclasses import dataclass, fields, replace
from importlib.metadata import version
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
import httpx2
from google.genai.types import HttpRetryOptions, ThinkingLevel
from google.oauth2.credentials import Credentials
from pydantic import ValidationError
from pydantic_ai import ModelRequest, ModelResponse, TextPart
from pydantic_ai.direct import model_request, model_request_stream
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.google import GoogleModel, GoogleModelSettings
from pydantic_ai.output import OutputObjectDefinition
from pydantic_ai.providers.google_cloud import GoogleCloudProvider
from pydantic_ai.usage import RequestUsage

from sigma import agentic, cloud_research, cloud_workspaces, login_activity, personal_inference
from sigma.agentic import Review
from sigma.plan_stream import completed
from sigma.projects import ProjectError

PIN = "2.79.0"
FIXTURE = Review(
    assessment="distinct",
    public_summary="The recorded evidence supports a distinct investigation.",
    mechanism_comparison="The proposed mechanism differs in its evidence requirements.",
    objections=["Verify the assumptions."],
    missing_obligations="Independent observations remain necessary.",
    revision_needed=False,
)


def parameters():
    return ModelRequestParameters(
        output_mode="native",
        output_object=OutputObjectDefinition(
            json_schema=Review.model_json_schema(), name="strategy_challenge"
        ),
    )


def parse(response: ModelResponse) -> Review:
    if response.state != "complete" or response.finish_reason not in (None, "stop"):
        raise ValueError("Nonterminal or unsuccessful response")
    if len(response.parts) != 1 or not isinstance(response.parts[0], TextPart):
        raise ValueError("Expected exactly one structured text part")
    return Review.model_validate_json(response.parts[0].content)


async def main():
    assert version("pydantic-ai-slim") == PIN
    messages = [ModelRequest.user_text_prompt("Review the synthetic evidence.")]
    entered = set()
    both_entered = asyncio.Event()

    def connection(label):
        async def respond(_messages, info):
            assert info.model_request_parameters.output_object is not None
            entered.add(label)
            if len(entered) == 2:
                both_entered.set()
            await both_entered.wait()
            return ModelResponse(
                parts=[TextPart(FIXTURE.model_dump_json())],
                model_name=label,
                provider_response_id=f"synthetic-{label}",
                finish_reason="stop",
                usage=RequestUsage(
                    input_tokens=100,
                    output_tokens=40,
                    cache_read_tokens=20,
                    output_reasoning_tokens=10,
                ),
            )

        return FunctionModel(
            respond, model_name=label, profile={"supports_json_schema_output": True}
        )

    async with asyncio.timeout(5):
        first, second = await asyncio.gather(
            *(
                model_request(
                    connection(label),
                    messages,
                    model_request_parameters=parameters(),
                    instrument=False,
                )
                for label in ("personal-fixture", "gemini-fixture")
            )
        )
    assert entered == {"personal-fixture", "gemini-fixture"}
    assert first.provider_response_id != second.provider_response_id
    for response in (first, second):
        assert parse(response) == FIXTURE
        assert response.usage.input_tokens == 100
        assert response.usage.cache_read_tokens == 20
        assert response.usage.output_tokens == 40
        assert response.usage.output_reasoning_tokens == 10

    async def invalid(_messages, _info):
        return ModelResponse(parts=[TextPart('{"revision_needed":"false"}')])

    bad = await model_request(FunctionModel(invalid), messages, instrument=False)
    try:
        parse(bad)
    except ValidationError:
        pass
    else:
        raise AssertionError("Invalid domain output was accepted")

    async def chunks(_messages, _info):
        raw = FIXTURE.model_dump_json()
        yield raw[: len(raw) // 2]
        yield raw[len(raw) // 2 :]

    stream_model = FunctionModel(
        stream_function=chunks, profile={"supports_json_schema_output": True}
    )
    async with model_request_stream(
        stream_model, messages, model_request_parameters=parameters(), instrument=False
    ) as stream:
        events = [event async for event in stream]
        terminal = stream.get()
    assert events
    assert parse(terminal) == FIXTURE

    started = asyncio.Event()
    finalized = asyncio.Event()
    dispatches = 0

    async def slow(_messages, _info):
        nonlocal dispatches
        dispatches += 1
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            finalized.set()
        raise AssertionError("Unreachable")

    async def bounded_request():
        async with asyncio.timeout(0.2):
            await model_request(FunctionModel(slow), messages, instrument=False)

    try:
        await bounded_request()
    except TimeoutError:
        pass
    else:
        raise AssertionError("Deadline did not interrupt model")
    assert started.is_set() and finalized.is_set() and dispatches == 1
    print("PASS: direct mock schema, usage, concurrency, streaming and deadline probes")


@dataclass(frozen=True)
class Scope:
    """Candidate trusted-server scope; never construct from untrusted client claims."""

    owner: str
    session: str
    connection_id: str
    family: str
    kind: str
    funding: str
    inference_principal: str
    billing_project: str | None
    endpoint: str
    model: str
    authorization_generation: str


SOURCE = Scope(
    owner="synthetic-owner",
    session="synthetic-session",
    connection_id="synthetic-personal-connection",
    family="openai",
    kind="chatgpt",
    funding="personal",
    inference_principal="synthetic-personal-account",
    billing_project=None,
    endpoint="private-worker",
    model="gpt-6.1-sol",
    authorization_generation="generation-1",
)
TARGET = replace(
    SOURCE,
    connection_id="synthetic-gemini-connection",
    family="google",
    kind="gemini",
    funding="google-project",
    inference_principal="synthetic-google-account",
    billing_project="synthetic-google-project",
    endpoint="global",
    model="gemini-3.5-flash",
)
OPAQUE = "synthetic-native-state-never-transfer"
PUBLIC = "Synthetic transferable evidence, not a verified conclusion."


def native_history(saved_scope, requested_scope, response):
    if saved_scope != requested_scope:
        raise ValueError("Native continuation scope changed")
    return response


def semantic_history(saved_scope, requested_scope, approved_text):
    # Only approved domain-owned text crosses providers; do not sanitize or
    # forward a native ModelResponse by removing a few known metadata fields.
    if (saved_scope.owner, saved_scope.session) != (
        requested_scope.owner,
        requested_scope.session,
    ):
        raise ValueError("Semantic history scope changed")
    return ModelResponse(parts=[TextPart(approved_text)])


def read_count(raw, name):
    value = raw.get(name)
    if type(value) is int and value >= 0:
        return value
    return None


async def continuation_contract():
    response = ModelResponse(
        parts=[TextPart(PUBLIC)],
        model_name=SOURCE.model,
        provider_response_id=OPAQUE,
        finish_reason="stop",
    )
    assert native_history(SOURCE, SOURCE, response).provider_response_id == OPAQUE
    for field in fields(SOURCE):
        changed = replace(SOURCE, **{field.name: "different"})
        try:
            native_history(SOURCE, changed, response)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Native continuation escaped {field.name}")
    transferred = semantic_history(SOURCE, TARGET, PUBLIC)
    assert transferred.provider_response_id is None
    assert transferred.model_name is None
    assert transferred.parts == [TextPart(PUBLIC)]
    for key in ("owner", "session"):
        try:
            semantic_history(SOURCE, replace(TARGET, **{key: "different"}), PUBLIC)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Semantic history escaped {key}")
    # RequestUsage has zero-valued defaults. Retain a separate observation of
    # provider field presence before normalization; zero is not proof of usage.
    assert RequestUsage().input_tokens == RequestUsage(input_tokens=0).input_tokens
    assert read_count({}, "input_tokens") is None
    assert read_count({"input_tokens": 0}, "input_tokens") == 0
    for invalid in (None, True, -1, "0"):
        assert read_count({"input_tokens": invalid}, "input_tokens") is None
    print("PASS: proposed continuation scope, semantic transfer and usage presence")


async def google_wire():
    """Actual library/SDK serialization with two credential and project bindings."""
    model_id = "gemini-3.5-flash"
    calls = []

    async def request(label, *, reject=False, history=None):
        project = f"synthetic-project-{label}"
        token = f"synthetic-token-{label}"

        async def handler(req):
            assert req.method == "POST"
            assert f"/projects/{project}/locations/global/" in req.url.path
            assert req.url.path.endswith(f"/models/{model_id}:generateContent")
            assert req.headers["authorization"] == f"Bearer {token}"
            body = json.loads(req.content)
            if history is not None:
                assert OPAQUE not in req.content.decode()
                assert SOURCE.model not in req.content.decode()
                assert any(
                    item["role"] == "model"
                    and any(part.get("text") == PUBLIC for part in item["parts"])
                    for item in body["contents"]
                )
            config = body["generationConfig"]
            assert config["responseMimeType"] == "application/json"
            schema = config.get("responseJsonSchema") or config.get("responseSchema")
            assert set(FIXTURE.model_dump()) <= set(schema["properties"])
            thinking = config["thinkingConfig"]
            # The SDK may serialize nested fields in snake_case (python-genai #2031).
            levels = [thinking[k] for k in ("thinkingLevel", "thinking_level") if k in thinking]
            assert levels == ["HIGH"], f"Unexpected synthetic thinking configuration: {thinking}"
            print("Vertex thinking wire field:", next(iter(thinking)))
            assert not {"thinkingBudget", "thinking_budget"} & thinking.keys()
            assert config["maxOutputTokens"] == 8000
            calls.append(label)
            if reject:
                return httpx2.Response(
                    503,
                    json={"error": {"code": 503, "message": "synthetic", "status": "UNAVAILABLE"}},
                )
            return httpx2.Response(
                200,
                json={
                    "responseId": f"response-{label}",
                    "modelVersion": model_id,
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [{"text": FIXTURE.model_dump_json()}],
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

        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(handler), trust_env=False, timeout=120
        ) as client:
            provider = GoogleCloudProvider(
                project=project,
                location="global",
                credentials=Credentials(token=token),
                http_client=client,
                retry_options=HttpRetryOptions(attempts=1),
            )
            model = GoogleModel(model_id, provider=provider)
            settings = GoogleModelSettings(
                max_tokens=8000,
                google_thinking_config={"thinking_level": ThinkingLevel.HIGH},
                max_retries=0,
            )
            async with asyncio.timeout(120):
                return await model_request(
                    model,
                    [
                        *([history] if history is not None else []),
                        ModelRequest.user_text_prompt("Review the synthetic evidence."),
                    ],
                    model_settings=settings,
                    model_request_parameters=parameters(),
                    instrument=False,
                )

    first, second = await asyncio.gather(request("a"), request("b"))
    assert sorted(calls) == ["a", "b"]
    for response in (first, second):
        assert parse(response) == FIXTURE
        assert response.usage.input_tokens == 100
        assert response.usage.cache_read_tokens == 20
        assert response.usage.output_reasoning_tokens == 10
        assert response.usage.output_tokens == 40
    transferred = semantic_history(SOURCE, TARGET, PUBLIC)
    assert parse(await request("history", history=transferred)) == FIXTURE
    assert calls.count("history") == 1
    try:
        await request("reject", reject=True)
    except ModelHTTPError as exc:
        assert exc.status_code == 503
    else:
        raise AssertionError("Provider rejection became success")
    assert calls.count("reject") == 1, "SDK made an unauthorized retry"
    print("PASS: Vertex SDK native schema/thinking, account/project isolation and one attempt")


def legacy_raw(*, malformed=False):
    text = '{"revision_needed":"false"}' if malformed else FIXTURE.model_dump_json()
    return {
        "id": "response-legacy",
        "model": "gpt-6.1-sol",
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
        "usage": {
            "input_tokens": 100,
            "input_tokens_details": {"cached_tokens": 20},
            "output_tokens": 40,
            "output_tokens_details": {"reasoning_tokens": 10},
        },
    }


async def legacy_wire():
    """Replay the actual pre-migration domain call and real ledger state transitions."""
    real_client = httpx.AsyncClient
    project = SimpleNamespace(id="synthetic-sigma-project")
    view = SimpleNamespace(project=project, path="synthetic-path")
    config = {"model": "gpt-6.1-sol", "reasoning_effort": "high"}
    context = {"fixture": "synthetic evidence"}
    personal = {
        "identity": "synthetic-personal",
        "mode": "chatgpt",
        "status": "connected",
        "transport": "personal_worker",
        "worker_binding": "a" * 64,
        "token": "",
    }
    sponsored = {
        "identity": "synthetic-sponsored",
        "mode": "api_key",
        "status": "connected",
        "token": "synthetic-sponsored-token",
    }

    def expected_payload(*, worker):
        payload = {
            "model": config["model"],
            "store": False,
            "reasoning": {"effort": "high"},
            "instructions": agentic.CHALLENGE,
            "input": agentic._bounded_context(context),
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "strategy_challenge",
                    "strict": True,
                    "schema": Review.model_json_schema(),
                }
            },
        }
        if worker:
            payload["stream"] = True
            payload["input"] = [{"role": "user", "content": payload["input"]}]
        else:
            payload["max_output_tokens"] = agentic.MAX_OUTPUT_TOKENS
        return payload

    with ExitStack() as stack:
        stack.enter_context(patch.object(agentic, "inspect_project", return_value=view))
        stack.enter_context(patch.object(cloud_workspaces, "enabled", return_value=True))
        stack.enter_context(patch.object(login_activity, "require_execution_access"))
        auth = stack.enter_context(patch.object(agentic, "auth_context", new_callable=AsyncMock))
        stack.enter_context(patch.object(agentic, "cloud_credential", return_value=True))
        rpc = stack.enter_context(
            patch.object(personal_inference, "respond", new_callable=AsyncMock)
        )
        ledger = Mock()
        for name in (
            "begin_standalone_inference",
            "reserve_call",
            "settle_call",
            "mark_call_unknown",
            "mark_call_not_dispatched",
            "finish_standalone_inference",
        ):
            stack.enter_context(patch.object(cloud_research, name, getattr(ledger, name)))
        ledger.begin_standalone_inference.return_value = "synthetic-job"
        stack.enter_context(patch.object(cloud_research, "billing_enabled", return_value=True))
        http = stack.enter_context(patch.object(agentic.httpx, "AsyncClient"))
        auth.return_value = personal
        rpc.return_value = legacy_raw()
        assert await agentic._invoke("challenge", context, config, personal, view) == FIXTURE
        args, kwargs = rpc.await_args
        assert args == (expected_payload(worker=True),)
        assert kwargs["expected_binding"] == personal["worker_binding"]
        assert kwargs["timeout_seconds"] == agentic.CALL_SECONDS
        assert kwargs["request_id"]
        http.assert_not_called()
        assert not ledger.mock_calls

        rpc.side_effect = ProjectError("synthetic worker failure")
        try:
            await agentic._invoke("challenge", context, config, personal, view)
        except ProjectError:
            pass
        else:
            raise AssertionError("Personal failure silently succeeded")
        http.assert_not_called()
        assert not ledger.mock_calls

        auth.return_value = sponsored
        wire_count = 0
        mode = "good"
        dispatched = asyncio.Event()

        async def handler(req):
            nonlocal wire_count
            wire_count += 1
            assert req.url == "https://api.openai.com/v1/responses"
            assert req.headers["authorization"] == "Bearer synthetic-sponsored-token"
            assert json.loads(req.content) == expected_payload(worker=False)
            assert ledger.reserve_call.called
            if mode == "drop":
                raise httpx.ReadError("synthetic ambiguous loss", request=req)
            if mode == "cancel":
                dispatched.set()
                await asyncio.Event().wait()
            return httpx.Response(200, json=legacy_raw(malformed=mode == "malformed"))

        http.side_effect = lambda **kwargs: real_client(
            transport=httpx.MockTransport(handler), **kwargs
        )
        assert await agentic._invoke("challenge", context, config, sponsored, view) == FIXTURE
        assert [call[0] for call in ledger.mock_calls] == [
            "begin_standalone_inference",
            "reserve_call",
            "settle_call",
            "finish_standalone_inference",
        ]
        assert ledger.settle_call.call_args.kwargs["input_tokens"] == 100
        assert ledger.settle_call.call_args.kwargs["output_tokens"] == 40
        assert ledger.settle_call.call_args.kwargs["estimated_cost_usd"] is not None

        for mode in ("malformed", "drop"):
            ledger.reset_mock()
            before = wire_count
            try:
                await agentic._invoke("challenge", context, config, sponsored, view)
            except ProjectError:
                pass
            else:
                raise AssertionError("Invalid provider result became success")
            assert wire_count == before + 1
            assert ledger.settle_call.called == (mode == "malformed")
            assert ledger.mark_call_unknown.called == (mode == "drop")
            ledger.finish_standalone_inference.assert_called_once()

        ledger.reset_mock()
        mode = "cancel"
        before = wire_count
        task = asyncio.create_task(agentic._invoke("challenge", context, config, sponsored, view))
        async with asyncio.timeout(5):
            await dispatched.wait()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("Cancellation became success")
        assert wire_count == before + 1
        ledger.mark_call_unknown.assert_called_once()
        ledger.settle_call.assert_not_called()
        ledger.finish_standalone_inference.assert_called_once()

    print("PASS: existing Personal/Sponsored wire, no fallback, accounting and cancellation")


async def legacy_stream():
    raw = legacy_raw()
    events = [
        {"type": "response.created", "response": {"id": raw["id"]}},
        {"type": "response.output_text.delta", "delta": FIXTURE.model_dump_json()},
        {"type": "response.completed", "response": raw},
    ]

    def response(items):
        body = "".join(
            f"data: {json.dumps({**event, 'sequence_number': i})}\n\n"
            for i, event in enumerate(items)
        )
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    deltas = []
    assert await completed(response(events), on_text_delta=deltas.append) == raw
    assert deltas == [FIXTURE.model_dump_json()]
    try:
        await completed(response(events[:-1]))
    except ProjectError:
        pass
    else:
        raise AssertionError("Truncated stream accepted without terminal receipt")
    print("PASS: existing SSE terminal receipt, deltas and interrupted stream")


if __name__ == "__main__":
    groups = {
        "direct": main,
        "google": google_wire,
        "legacy-wire": legacy_wire,
        "legacy-stream": legacy_stream,
        "continuation": continuation_contract,
    }
    if len(sys.argv) != 2 or sys.argv[1] not in groups:
        raise SystemExit(f"Select one probe group: {', '.join(groups)}")
    asyncio.run(groups[sys.argv[1]]())
