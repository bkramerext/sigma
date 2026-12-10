"""Isolated A1 compatibility probe; no real model, credential or network calls.

Run from a configured SIGMA checkout:
    uv run --with 'pydantic-ai-slim[openai,google]==2.79.0' python spikes/pydantic_ai_1333.py

This is a candidate probe, not production inference or a wire-parity test.
"""

from __future__ import annotations

import asyncio
from importlib.metadata import version

from pydantic import ValidationError
from pydantic_ai import ModelRequest, ModelResponse, TextPart
from pydantic_ai.direct import model_request, model_request_stream
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.output import OutputObjectDefinition
from pydantic_ai.usage import RequestUsage

from sigma.agentic import Review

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


if __name__ == "__main__":
    asyncio.run(main())
