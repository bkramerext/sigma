"""A/B/E contract checks with a fixed fixture-only Responses endpoint.

Only transport I/O is simulated here. These focused adapter tests are not the
signed-in registered ingress/real ledger acceptance tests for #1461.
"""

import asyncio
import hashlib
import json
import unittest
from collections.abc import Mapping
from dataclasses import asdict, replace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx

from sigma.inference_adapter import (
    AttemptAuthority,
    AttemptReceipt,
    CredentialLease,
    GatewayExchange,
    IncompleteInference,
    InferenceBinding,
    Limits,
    UsageObservation,
    WireAdmission,
    admit_wire,
    dispatch_gateway,
    dispatch_openai,
    openai_usage,
    prepare_openai,
)
from sigma.plan_stream import completed
from sigma.projects import ProjectError
from sigma.provider_pmt import PMTSlot

FIXTURE_URL = "https://synthetic-gateway.invalid/responses"
FIXTURE_TOKEN = "gateway-fixture-token"
LIMITS = Limits(5, 20000, 20000, 100)
BINDING = InferenceBinding(
    owner="owner",
    project="project",
    operation_id="operation",
    attempt_id="attempt",
    connection_id="gateway-connection",
    family="gateway",
    kind="gateway",
    funding="api_key",
    inference_principal="gateway-key-fixture",
    billing_project=None,
    location=None,
    authorization_generation="generation",
    model="vendor-a/model",
    effort="medium",
)


def payload(binding: InferenceBinding) -> dict[str, Any]:
    return {
        "model": binding.model,
        "reasoning": {"effort": binding.effort},
        "input": "fixture evidence",
        "max_output_tokens": LIMITS.output_tokens,
        "stream": True,
    }


class FixtureGatewayAdapter:
    """Test-only adapter; never mounting or calling a real provider."""

    def prepare(
        self, binding: InferenceBinding, payload: Mapping[str, Any], limits: Limits
    ) -> WireAdmission:
        if (
            binding.family != "gateway"
            or payload.get("model") != binding.model
            or payload.get("reasoning") != {"effort": binding.effort}
            or payload.get("stream") is not True
            or payload.keys() != {"model", "reasoning", "input", "max_output_tokens", "stream"}
        ):
            raise ProjectError("Invalid fixture gateway request.")
        allowed = {
            ("vendor-a/model", "medium"),
            ("vendor-a/model", "high"),
            ("vendor-b/model", "high"),
            ("fixture/auto", "medium"),
        }
        if (binding.model, binding.effort) not in allowed:
            raise ProjectError("Unsupported fixture model/effort.")
        body = httpx.Request("POST", FIXTURE_URL, json=payload).content
        return admit_wire(binding, body, limits)

    async def send(
        self,
        wire: WireAdmission,
        *,
        token: str,
        limits: Limits,
        transport: httpx.AsyncBaseTransport | None,
    ) -> GatewayExchange:
        if transport is None:
            raise ProjectError("Fixture cannot send external requests.")
        async with (
            httpx.AsyncClient(
                timeout=limits.timeout_seconds,
                follow_redirects=False,
                trust_env=False,
                transport=transport,
            ) as client,
            client.stream(
                "POST",
                FIXTURE_URL,
                content=wire.body,
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                    "Accept": "text/event-stream",
                    "Accept-Encoding": "identity",
                },
            ) as response,
        ):
            if response.status_code != 200:
                return GatewayExchange(
                    {}, AttemptReceipt("unknown", http_status=response.status_code)
                )
            raw = await completed(
                response,
                max_stream_bytes=limits.max_response_bytes,
                max_text_bytes=limits.max_response_bytes,
                return_incomplete=True,
                incomplete_message="Fixture gateway response did not complete.",
            )
        base = openai_usage(raw)
        details = raw["usage"]["input_tokens_details"]
        write = details.get("cache_write_tokens")
        invalid_write = "cache_write_tokens" in details and (
            type(write) is not int
            or write < 0
            or base.input_tokens is None
            or (base.cached_input_tokens or 0) + write > base.input_tokens
        )
        usage = replace(
            base,
            cache_write_input_tokens=write if not invalid_write else None,
            invalid=base.invalid or invalid_write,
        )
        return GatewayExchange(
            raw,
            AttemptReceipt(
                "terminal",
                usage,
                200,
                observed_served_model=raw.get("model"),
                observed_served_effort=(
                    raw.get("reasoning", {}).get("effort")
                    if isinstance(raw.get("reasoning"), dict)
                    else None
                ),
            ),
        )


def response_stream(
    model: str,
    *,
    effort: str | None = "medium",
    status: str = "completed",
    output_tokens: int = 4,
    text_output: str = "fixture answer",
) -> str:
    raw: dict[str, Any] = {
        "id": "fixture-response",
        "model": model,
        "status": status,
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text_output}],
            }
        ],
        "usage": {
            "input_tokens": 10,
            "output_tokens": output_tokens,
            "input_tokens_details": {"cached_tokens": 2, "cache_write_tokens": 3},
            "output_tokens_details": {"reasoning_tokens": 1},
        },
    }
    if effort is not None:
        raw["reasoning"] = {"effort": effort}
    if status == "incomplete":
        raw["incomplete_details"] = {"reason": "max_output_tokens"}
    created = {
        "type": "response.created",
        "sequence_number": 1,
        "response": {"id": raw["id"]},
    }
    event = {"type": f"response.{status}", "sequence_number": 2, "response": raw}
    return "".join("data: " + json.dumps(item) + "\n\n" for item in (created, event))


class GatewayAdapterTests(unittest.IsolatedAsyncioTestCase):
    def authority(self, binding: InferenceBinding = BINDING) -> AsyncMock:
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(
            binding, {"mode": "gateway", "status": "connected", "token": FIXTURE_TOKEN}
        )
        authority.gateway_candidate_efforts = (
            ("vendor-a/model", "medium"),
            ("vendor-b/model", "high"),
        )
        return authority

    def test_exact_identity_and_legacy_wire(self):
        legacy = replace(
            BINDING,
            family="openai",
            kind="api_key",
            inference_principal="direct-key",
            model="gpt-6.1-sol",
        )
        direct_payload = {**payload(legacy), "store": False}
        prepared = prepare_openai(legacy, direct_payload, LIMITS)
        body = httpx.Request(
            "POST", "https://api.openai.com/v1/responses", json=direct_payload
        ).content
        self.assertEqual(prepared.admission.body, body)
        self.assertEqual(prepared.admission.body_sha256, hashlib.sha256(body).hexdigest())
        self.assertIsNone(openai_usage({}).cache_write_input_tokens)
        self.assertEqual(UsageObservation(1, 2, 0, 0, True).invalid, True)
        self.assertFalse(BINDING.permits_served_model("vendor-b/model"))
        for changes in (
            {"kind": "api_key"},
            {"funding": "personal"},
            {"billing_project": "google"},
            {"openai_mode": "api_key"},
            {"reasoning_mode": "pro"},
            {"candidate_models": ("vendor-a/model",)},
            {
                "candidate_models": ("vendor-a/model", "vendor-a/model"),
                "default_candidate_model": "vendor-a/model",
            },
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(BINDING, **changes)
        candidates = replace(
            BINDING,
            model="fixture/auto",
            candidate_models=("vendor-a/model", "vendor-b/model"),
            default_candidate_model="vendor-a/model",
        )
        reopened = InferenceBinding(**json.loads(json.dumps(asdict(candidates))))
        self.assertEqual(reopened, candidates)
        self.assertTrue(reopened.permits_served_model("vendor-b/model"))
        self.assertFalse(reopened.permits_served_model("vendor-b/other"))
        with self.assertRaises(ValueError):
            replace(
                legacy,
                candidate_models=("vendor-a/model",),
                default_candidate_model="vendor-a/model",
            )

    async def test_two_vendors_exact_wire_claim_before_one_send(self):
        for model, effort in (("vendor-a/model", "medium"), ("vendor-b/model", "high")):
            with self.subTest(model=model):
                binding = replace(BINDING, model=model, effort=effort)
                authority = self.authority(binding)
                sends = []
                content = payload(binding)
                expected = FixtureGatewayAdapter().prepare(binding, content, LIMITS)

                def handler(
                    request: httpx.Request,
                    local_authority=authority,
                    local_expected=expected,
                    local_sends=sends,
                    local_model=model,
                    local_effort=effort,
                ) -> httpx.Response:
                    local_authority.before_dispatch.assert_awaited_once()
                    self.assertEqual(
                        local_authority.before_dispatch.await_args.args[0], local_expected
                    )
                    self.assertEqual(str(request.url), FIXTURE_URL)
                    self.assertEqual(request.headers["Authorization"], "Bearer " + FIXTURE_TOKEN)
                    self.assertEqual(request.content, local_expected.body)
                    local_sends.append(request)
                    return httpx.Response(
                        200,
                        headers={"Content-Type": "text/event-stream"},
                        text=response_stream(local_model, effort=local_effort),
                    )

                result = await dispatch_gateway(
                    FixtureGatewayAdapter(),
                    binding,
                    content,
                    limits=LIMITS,
                    authority=authority,
                    transport=httpx.MockTransport(handler),
                )
                self.assertEqual(result["model"], model)
                self.assertEqual(len(sends), 1)
                authority.finish.assert_awaited_once()
                self.assertEqual(authority.finish.await_args.args[0], binding)
                receipt = authority.finish.await_args.args[1]
                self.assertEqual(receipt.observed_served_model, model)
                self.assertEqual(receipt.observed_served_effort, effort)
                self.assertEqual(receipt.usage, UsageObservation(10, 4, 2, 1, False, 3))
                self.assertEqual(
                    authority.finish.await_args.args[2],
                    authority.before_dispatch.await_args.args[2],
                )

    async def test_outside_set_and_incomplete_are_never_accepted(self):
        binding = replace(
            BINDING,
            model="fixture/auto",
            candidate_models=("vendor-a/model", "vendor-b/model"),
            default_candidate_model="vendor-a/model",
        )
        for model, effort, status, terminal in (
            ("vendor-c/model", "medium", "completed", "unknown"),
            ("vendor-a/model", "medium", "incomplete", "terminal"),
            ("vendor-a/model", "high", "completed", "unknown"),
            ("vendor-a/model", None, "completed", "unknown"),
        ):
            authority = self.authority(binding)
            result = httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                text=response_stream(model, effort=effort, status=status),
            )
            with self.assertRaises(IncompleteInference if status == "incomplete" else ProjectError):
                await dispatch_gateway(
                    FixtureGatewayAdapter(),
                    binding,
                    payload(binding),
                    limits=LIMITS,
                    authority=authority,
                    transport=httpx.MockTransport(lambda _, saved=result: saved),
                )
            receipt = authority.finish.await_args.args[1]
            self.assertEqual(receipt.state, terminal)
            self.assertEqual(receipt.observed_served_model, model)

    async def test_named_model_rejects_unattested_or_different_reviewed_effort(self):
        binding = replace(
            BINDING,
            candidate_models=("vendor-a/model",),
            default_candidate_model="vendor-a/model",
        )
        for observed in ("high", None):
            authority = self.authority(binding)
            authority.gateway_candidate_efforts = (
                ("vendor-a/model", "medium"),
                ("vendor-a/model", "high"),
            )
            response = httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                text=response_stream(binding.model, effort=observed),
            )
            with self.assertRaises(ProjectError):
                await dispatch_gateway(
                    FixtureGatewayAdapter(),
                    binding,
                    payload(binding),
                    limits=LIMITS,
                    authority=authority,
                    transport=httpx.MockTransport(lambda _, saved=response: saved),
                )
            receipt = authority.finish.await_args.args[1]
            self.assertEqual(receipt.state, "unknown")
            self.assertEqual(receipt.observed_served_effort, observed)

    async def test_no_send_before_claim_and_cancel_keeps_unknown(self):
        authority = self.authority()
        authority.before_dispatch.side_effect = ProjectError("stale")
        sends = []

        def denied(request):
            sends.append(request)
            raise AssertionError("unexpected network request")

        with self.assertRaises(ProjectError):
            await dispatch_gateway(
                FixtureGatewayAdapter(),
                BINDING,
                payload(BINDING),
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(denied),
            )
        self.assertEqual(sends, [])
        self.assertEqual(authority.finish.await_args.args[1].state, "unknown")

        authority = self.authority()
        entered = asyncio.Event()

        async def blocked(request):
            sends.append(request)
            entered.set()
            await asyncio.Event().wait()
            raise AssertionError("cancel must interrupt the request")

        task = asyncio.create_task(
            dispatch_gateway(
                FixtureGatewayAdapter(),
                BINDING,
                payload(BINDING),
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(blocked),
            )
        )
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(len(sends), 1)
        authority.finish.assert_awaited_once()
        self.assertEqual(authority.finish.await_args.args[1].state, "unknown")

    async def test_wrong_lease_missing_bound_and_redirect_do_not_escape(self):
        authority = self.authority()
        authority.resolve.return_value = CredentialLease(
            BINDING, {"mode": "api_key", "status": "connected", "token": FIXTURE_TOKEN}
        )
        with self.assertRaises(ProjectError):
            await dispatch_gateway(
                FixtureGatewayAdapter(),
                BINDING,
                payload(BINDING),
                limits=LIMITS,
                authority=authority,
            )
        authority.before_dispatch.assert_not_awaited()
        authority = self.authority()
        with self.assertRaises(ProjectError):
            await dispatch_gateway(
                FixtureGatewayAdapter(),
                BINDING,
                {**payload(BINDING), "max_output_tokens": None},
                limits=LIMITS,
                authority=authority,
            )
        authority.before_dispatch.assert_not_awaited()
        sends = []

        def redirect(request: httpx.Request) -> httpx.Response:
            sends.append(str(request.url))
            return httpx.Response(307, headers={"Location": "https://other.invalid/redirect"})

        with self.assertRaises(ProjectError):
            await dispatch_gateway(
                FixtureGatewayAdapter(),
                BINDING,
                payload(BINDING),
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(redirect),
            )
        self.assertEqual(sends, [FIXTURE_URL])
        self.assertEqual(authority.finish.await_args.args[1].state, "unknown")

    async def test_candidate_success_preserves_requested_intent_and_cap_excess_denied(self):
        binding = replace(
            BINDING,
            model="fixture/auto",
            candidate_models=("vendor-a/model", "vendor-b/model"),
            default_candidate_model="vendor-a/model",
        )
        for output_tokens in (5, LIMITS.output_tokens + 1):
            authority = self.authority(binding)
            transport = httpx.MockTransport(
                lambda _, count=output_tokens: httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    text=response_stream("vendor-b/model", effort="high", output_tokens=count),
                )
            )
            if output_tokens > LIMITS.output_tokens:
                with self.assertRaises(ProjectError):
                    await dispatch_gateway(
                        FixtureGatewayAdapter(),
                        binding,
                        payload(binding),
                        limits=LIMITS,
                        authority=authority,
                        transport=transport,
                    )
            else:
                result = await dispatch_gateway(
                    FixtureGatewayAdapter(),
                    binding,
                    payload(binding),
                    limits=LIMITS,
                    authority=authority,
                    transport=transport,
                )
                self.assertEqual(result["model"], "vendor-b/model")
            self.assertEqual(authority.finish.await_args.args[0].model, "fixture/auto")
            receipt = authority.finish.await_args.args[1]
            self.assertEqual(receipt.observed_served_model, "vendor-b/model")
            self.assertEqual(receipt.observed_served_effort, "high")
            # Preserve real over-cap usage, not a clamped fabricated receipt.
            self.assertEqual(receipt.usage.output_tokens, output_tokens)

    async def test_nonterminal_stream_keeps_original_unknown_and_no_text(self):
        authority = self.authority()
        deltas: list[str] = []
        partial = response_stream(BINDING.model).split("\n\n", 1)[0] + "\n\n"
        with self.assertRaises(ProjectError):
            await dispatch_gateway(
                FixtureGatewayAdapter(),
                BINDING,
                payload(BINDING),
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(
                    lambda _: httpx.Response(
                        200, headers={"Content-Type": "text/event-stream"}, text=partial
                    )
                ),
                on_text_delta=deltas.append,
            )
        self.assertEqual(deltas, [])
        authority.finish.assert_awaited_once()
        self.assertEqual(authority.finish.await_args.args[1].state, "unknown")


class RegisteredGatewayPathTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def make_registration(adapter=None, *, token=FIXTURE_TOKEN):
        from contextlib import asynccontextmanager
        from decimal import Decimal

        from sigma.provider_accounting import CandidateTariff, CandidateTariffs, Tariff
        from sigma.provider_gateway import GatewayProviderRegistration
        from sigma.provider_routing import ReviewedCapability

        principal = "fixture-gateway-principal"
        generation = "gateway-credential-generation-1"
        tariffs = CandidateTariffs(
            "fixture-tariffs-v1",
            (
                CandidateTariff(
                    "vendor-a/model",
                    "medium",
                    Tariff(
                        "fixture-a-v1",
                        Decimal(1),
                        Decimal(2),
                        Decimal("0.5"),
                        Decimal(2),
                        Decimal("1.5"),
                    ),
                ),
                CandidateTariff(
                    "vendor-b/model",
                    "high",
                    Tariff(
                        "fixture-b-v1",
                        Decimal("1.2"),
                        Decimal("2.2"),
                        Decimal("0.6"),
                        Decimal("2.2"),
                        Decimal("1.8"),
                    ),
                ),
            ),
        )

        @asynccontextmanager
        async def credential_fence(_browser):
            yield {
                "mode": "gateway",
                "status": "connected",
                "token": token,
                "inference_principal": principal,
                "authorization_generation": generation,
            }

        return GatewayProviderRegistration(
            adapter or FixtureGatewayAdapter(),
            tariffs,
            credential_fence,
            principal,
            generation,
            "vendor-a/model",
            model="fixture/auto",
            effort="medium",
            expose_routing_alias=True,
            named_capabilities=(
                ReviewedCapability(
                    "vendor-a/model", "Vendor A", (("medium", "Medium"),), True, True
                ),
                ReviewedCapability("vendor-b/model", "Vendor B", (("high", "High"),), True, True),
            ),
        )

    async def test_explicit_provider_settings_resolve_registered_candidate_binding(self):
        from decimal import Decimal
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from sigma.provider_lifecycle import BrowserAuthority
        from sigma.provider_resolver import AttemptRequest, binding_for
        from sigma.provider_router import ProviderSnapshot, VerifiedSession, read_selection
        from sigma.provider_settings import ProviderSettings

        browser = BrowserAuthority("owner", "browser-generation", "proof")
        registration = self.make_registration()
        option = registration.option(browser)
        scope = registration.scope(browser)
        models = registration.catalog(scope)

        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def fence(session, connection_id):
            selected = connection_id == option.connection_id
            yield ProviderSnapshot(
                session.owner,
                session.generation,
                (option,),
                False,
                False,
                None,
                scope if selected else None,
                models if selected else (),
                "gateway" if selected else None,
                registration.catalog_current if selected else None,
                connection_scopes=(scope,),
            )

        with TemporaryDirectory() as directory:
            store = ProviderSettings(
                Path(directory) / "provider-settings.sqlite3", explicit_only=True
            )
            initial = store.initialize(browser.owner)
            selected = store.mutate(
                browser.owner,
                browser.generation,
                "select-gateway-fixture-operation-0001",
                action="select",
                expected_revision=initial.revision,
                connection_id=option.connection_id,
                verified_connections={option.connection_id: "gateway"},
            )
            self.assertEqual(selected["status"], "applied")
            preference = store.mutate(
                browser.owner,
                browser.generation,
                "preference-gateway-fixture-operation-01",
                action="preference",
                expected_revision="0",
                connection_id=option.connection_id,
                verified_connections={option.connection_id: "gateway"},
                model_id=registration.model,
                thinking_id=registration.effort,
                transport_mode="gateway",
                current_scope=scope,
                capability=models[0][0],
                evidence=models[0][1],
                expected_selection_revision=selected["revision"],
            )
            self.assertEqual(preference["status"], "applied")
            resolved = await read_selection(
                store, fence, VerifiedSession(browser.owner, browser.generation)
            )
            request = AttemptRequest(
                "project",
                "/not-used-by-binding-test",
                "operation",
                "operation",
                4,
                100000,
                Decimal("1.0"),
                "metered",
                attempt_id="attempt",
            )
            binding = binding_for(browser, resolved, request, gateway_registration=registration)
            self.assertEqual(binding.family, "gateway")
            self.assertEqual(binding.kind, "gateway")
            self.assertEqual(binding.funding, "api_key")
            self.assertEqual(binding.model, "fixture/auto")
            self.assertEqual(binding.candidate_models, ("vendor-a/model", "vendor-b/model"))
            self.assertEqual(binding.default_candidate_model, "vendor-a/model")
            for model, effort in (("vendor-a/model", "medium"), ("vendor-b/model", "high")):
                capability, evidence = next(row for row in models if row[0].model_id == model)
                old = store.preference(browser.owner, option.connection_id)
                current = store.selection(browser.owner)
                changed = store.mutate(
                    browser.owner,
                    browser.generation,
                    str(uuid4()),
                    action="preference",
                    expected_revision=old.revision,
                    connection_id=option.connection_id,
                    verified_connections={option.connection_id: "gateway"},
                    model_id=model,
                    thinking_id=effort,
                    transport_mode="gateway",
                    current_scope=scope,
                    capability=capability,
                    evidence=evidence,
                    expected_selection_revision=current.revision,
                )
                self.assertEqual(changed["status"], "applied")
                resolved = await read_selection(
                    store, fence, VerifiedSession(browser.owner, browser.generation)
                )
                named = binding_for(browser, resolved, request, gateway_registration=registration)
                self.assertEqual(named.connection_id, binding.connection_id)
                self.assertEqual(named.inference_principal, binding.inference_principal)
                self.assertEqual(named.model, model)
                self.assertEqual(named.candidate_models, (model,))
                self.assertEqual(named.default_candidate_model, model)
                self.assertFalse(
                    named.permits_served_model(
                        "vendor-b/model" if model == "vendor-a/model" else "vendor-a/model"
                    )
                )
                self.assertEqual(len(registration.tariffs_for(model, effort).candidates), 1)
                with self.assertRaises(ProjectError):
                    registration.tariffs_for(model, "unsupported")

    async def test_registered_dispatch_claims_then_uses_only_the_injected_adapter(self):
        from contextlib import nullcontext
        from decimal import Decimal
        from types import SimpleNamespace
        from unittest.mock import patch

        from sigma.provider_admission import AdmissionPolicy
        from sigma.provider_gateway import GatewayAttemptAuthority
        from sigma.provider_lifecycle import BrowserAuthority

        browser = BrowserAuthority("owner", "browser-generation", "proof")
        registration = self.make_registration()
        binding = InferenceBinding(
            owner=browser.owner,
            project="project",
            operation_id="operation",
            attempt_id="attempt",
            connection_id=registration.connection_id(browser.owner),
            family="gateway",
            kind="gateway",
            funding="api_key",
            inference_principal=registration.inference_principal,
            billing_project=None,
            location=None,
            authorization_generation=registration.authorization_generation,
            model=registration.model,
            effort=registration.effort,
            candidate_models=registration.candidate_models,
            default_candidate_model=registration.default_candidate_model,
        )
        policy = AdmissionPolicy(
            "operation",
            "workspace",
            50000,
            LIMITS.output_tokens,
            4,
            100000,
            Decimal(10),
            registration.tariffs,
            True,
            cost_scope="metered",
            session_generation="browser-generation",
        )
        live = SimpleNamespace(
            principal=SimpleNamespace(subject="owner", email="owner@example.test")
        )
        reserved = []
        finished = []

        def reserve(*args, **kwargs):
            reserved.append((args, kwargs))

        def finish(*args, **kwargs):
            finished.append((args, kwargs))

        authority = GatewayAttemptAuthority(
            browser,
            registration,
            lambda _wire, _principal: policy,
            project_fence=lambda: nullcontext(),
            selection_fence=lambda _service, _live: nullcontext(),
        )
        content = payload(binding)
        prepared = prepare_openai(binding, content, LIMITS)
        sends = []

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(len(reserved), 1, "durable admission must precede gateway send")
            self.assertEqual(str(request.url), FIXTURE_URL)
            self.assertEqual(request.headers["Authorization"], "Bearer " + FIXTURE_TOKEN)
            sends.append(request)
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                text=response_stream("vendor-a/model"),
            )

        with (
            patch(
                "sigma.provider_gateway.role_fence", side_effect=lambda _browser: nullcontext(live)
            ),
            patch("sigma.provider_gateway.locked_quota", return_value=object()),
            patch("sigma.provider_gateway.reserve_intent", side_effect=reserve),
            patch("sigma.provider_gateway.finish_intent", side_effect=finish),
        ):
            result = await dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(handler),
            )

        self.assertEqual(result["model"], "vendor-a/model")
        self.assertEqual(len(sends), 1)
        self.assertEqual(len(reserved), 1)
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0][0][0], binding)
        self.assertEqual(finished[0][0][1].observed_served_model, "vendor-a/model")

    async def test_registered_credential_rotation_fails_before_send(self):
        from contextlib import asynccontextmanager, nullcontext
        from decimal import Decimal
        from unittest.mock import patch

        from sigma.provider_admission import AdmissionPolicy
        from sigma.provider_gateway import GatewayAttemptAuthority
        from sigma.provider_lifecycle import BrowserAuthority

        browser = BrowserAuthority("owner", "browser-generation", "proof")
        registration = self.make_registration()
        binding = InferenceBinding(
            "owner",
            "project",
            "operation",
            "attempt",
            registration.connection_id("owner"),
            "gateway",
            "gateway",
            "api_key",
            registration.inference_principal,
            None,
            None,
            registration.authorization_generation,
            registration.model,
            registration.effort,
            candidate_models=registration.candidate_models,
            default_candidate_model=registration.default_candidate_model,
        )
        policy = AdmissionPolicy(
            "operation",
            "workspace",
            50000,
            LIMITS.output_tokens,
            4,
            100000,
            Decimal(10),
            registration.tariffs,
            True,
            cost_scope="metered",
            session_generation="browser-generation",
        )
        fence_calls = 0

        @asynccontextmanager
        async def rotating(_browser):
            nonlocal fence_calls
            fence_calls += 1
            yield {
                "mode": "gateway",
                "status": "connected",
                "token": FIXTURE_TOKEN if fence_calls == 1 else "rotated-token",
                "inference_principal": registration.inference_principal,
                "authorization_generation": registration.authorization_generation,
            }

        registration = __import__("dataclasses").replace(registration, credential_fence=rotating)
        authority = GatewayAttemptAuthority(
            browser,
            registration,
            lambda _wire, _principal: policy,
            project_fence=lambda: nullcontext(),
            selection_fence=lambda _service, _live: nullcontext(),
        )
        prepared = prepare_openai(binding, payload(binding), LIMITS)
        sends = []
        from sigma.inference_adapter import dispatch_openai

        with patch("sigma.provider_gateway.finish_intent") as finish:
            with self.assertRaises(ProjectError):
                await dispatch_openai(
                    prepared,
                    limits=LIMITS,
                    authority=authority,
                    transport=httpx.MockTransport(
                        lambda request: (sends.append(request), httpx.Response(500))[1]
                    ),
                )
            self.assertEqual(sends, [])
            finish.assert_called_once()
            self.assertEqual(finish.call_args.args[1].state, "unknown")

    async def test_auxiliary_credential_guard_forwards_registered_gateway_adapter(self):
        from sigma.research_auxiliary_ingress import _CredentialGuard

        adapter = FixtureGatewayAdapter()
        inner = AsyncMock()
        inner.gateway_adapter = adapter
        guard = _CredentialGuard(cast(AttemptAuthority, inner), {})
        self.assertIs(guard.gateway_adapter, adapter)


class RegisteredGatewayCompositionTests(unittest.IsolatedAsyncioTestCase):
    fixture: Any

    async def asyncSetUp(self):
        from test_provider_sponsored_route_1340 import SponsoredRouteTests

        self.fixture = SponsoredRouteTests("test_registered_router_and_research_claim")
        self.addCleanup(self.fixture.doCleanups)
        await self.fixture.asyncSetUp()

    async def test_provider_registration_research_route_claims_and_settles_mocked_gateway(self):
        await self._registered_route("fixture/auto", "medium", "vendor-a/model")

    async def test_registered_named_vendor_a_claim_and_settlement(self):
        await self._registered_route("vendor-a/model", "medium", "vendor-a/model")

    async def test_registered_named_vendor_a_high_claim_and_settlement(self):
        await self._registered_route("vendor-a/model", "high", "vendor-a/model")

    async def test_registered_named_vendor_b_claim_and_settlement(self):
        await self._registered_route("vendor-b/model", "high", "vendor-b/model")

    async def test_registered_named_secondary_claim_and_settlement(self):
        await self._registered_route("vendor-a/model", "medium", "vendor-a/model", slot="secondary")

    async def _registered_route(
        self, model: str, effort: str, served: str, *, slot: PMTSlot = "primary"
    ):
        from contextlib import asynccontextmanager
        from decimal import Decimal
        from pathlib import Path

        from sigma.cloud_research import CloudResearchUnavailable, _transaction
        from sigma.provider_accounting import CandidateTariff, CandidateTariffs, Tariff
        from sigma.provider_gateway import GatewayProviderRegistration
        from sigma.provider_registration import ProviderRegistration
        from sigma.provider_router import _authorized, _inventory
        from sigma.provider_routing import ReviewedCapability

        principal = "registered-gateway-fixture-principal"
        generation = "registered-gateway-fixture-generation"
        active_gateway: GatewayProviderRegistration | None = None
        changes_on_fence: list[GatewayProviderRegistration | None] = []

        @asynccontextmanager
        async def credential_fence(_browser):
            nonlocal active_gateway
            if changes_on_fence:
                active_gateway = changes_on_fence.pop(0)
            yield {
                "mode": "gateway",
                "status": "connected",
                "token": FIXTURE_TOKEN,
                "inference_principal": principal,
                "authorization_generation": generation,
            }

        tariffs = CandidateTariffs(
            "registered-gateway-fixture-tariffs-v1",
            (
                CandidateTariff(
                    "vendor-a/model",
                    "medium",
                    Tariff(
                        "registered-gateway-vendor-a-v1",
                        Decimal(1),
                        Decimal(2),
                        Decimal("0.5"),
                        Decimal(2),
                        Decimal("1.5"),
                    ),
                ),
                CandidateTariff(
                    "vendor-a/model",
                    "high",
                    Tariff(
                        "registered-gateway-vendor-a-high-v1",
                        Decimal("1.3"),
                        Decimal("2.3"),
                        Decimal("0.7"),
                        Decimal("2.3"),
                        Decimal("1.8"),
                    ),
                ),
                CandidateTariff(
                    "vendor-b/model",
                    "high",
                    Tariff(
                        "registered-gateway-vendor-b-v1",
                        Decimal("1.2"),
                        Decimal("2.2"),
                        Decimal("0.6"),
                        Decimal("2.2"),
                        Decimal("1.8"),
                    ),
                ),
            ),
        )
        adapter = FixtureGatewayAdapter()
        gateway = GatewayProviderRegistration(
            adapter,
            tariffs,
            credential_fence,
            principal,
            generation,
            "vendor-a/model",
            model="fixture/auto",
            effort="medium",
            expose_routing_alias=model == "fixture/auto",
            reviewed_input_capacity=20000,
            reviewed_input_bound=lambda _wire: 10000,
            named_capabilities=(
                ReviewedCapability(
                    "vendor-a/model",
                    "Vendor A",
                    (("medium", "Medium"), ("high", "High")),
                    True,
                    True,
                ),
                ReviewedCapability("vendor-b/model", "Vendor B", (("high", "High"),), True, True),
            ),
        )
        active_gateway = gateway
        self.registration = ProviderRegistration(
            Path(self.fixture.view.path).parent,
            gateway_registration=lambda browser: (
                active_gateway if browser.owner == self.fixture.owner else None
            ),
        )
        self.assertIsNone(
            self.registration._gateway_for(replace(self.fixture.browser, owner="other-owner"))
        )
        self.store = self.registration.store
        self.snapshot = self.registration.snapshot_fence(self.fixture.browser)
        self.connection = gateway.connection_id(self.fixture.owner)
        current = self.store.initialize(self.fixture.owner)

        async with self.snapshot(self.fixture.session, self.connection) as snapshot:
            _inventory(self.store, self.fixture.session, snapshot)
            self.assertEqual(_authorized(snapshot)[self.connection], "gateway")
            self.assertEqual(snapshot.scope, gateway.scope(self.fixture.browser))
            self.assertEqual(
                {cap.model_id for cap, _ in snapshot.models},
                {"fixture/auto", "vendor-a/model", "vendor-b/model"}
                if model == "fixture/auto"
                else {"vendor-a/model", "vendor-b/model"},
            )
            capability, evidence = next(row for row in snapshot.models if row[0].model_id == model)
            selected = self.store.mutate(
                self.fixture.owner,
                self.fixture.browser.generation,
                str(uuid4()),
                action="select",
                expected_revision=current.revision,
                connection_id=self.connection,
                verified_connections=_authorized(snapshot),
                slot=slot,
            )
            self.assertEqual(selected["status"], "applied")
            preference = self.store.mutate(
                self.fixture.owner,
                self.fixture.browser.generation,
                str(uuid4()),
                action="preference",
                expected_revision="0",
                connection_id=self.connection,
                verified_connections=_authorized(snapshot),
                model_id=model,
                thinking_id=effort,
                transport_mode="gateway",
                current_scope=snapshot.scope,
                capability=capability,
                evidence=evidence,
                expected_selection_revision=selected["revision"],
                slot=slot,
            )
            self.assertEqual(preference["status"], "applied")

        selected_provider = await self.registration.research_selection(
            self.fixture.browser, self.fixture.view.project.id, self.fixture.view.path, slot=slot
        )
        self.assertEqual(selected_provider.kind, "gateway")
        self.assertEqual(selected_provider.slot, slot)
        self.assertEqual(selected_provider.transport_mode, "gateway")
        self.assertEqual(selected_provider.scope, gateway.scope(self.fixture.browser))

        request = replace(self.fixture.request, attempt_id=str(uuid4()), slot=slot)
        route = await self.registration._resolver(self.fixture.browser).route(
            request, require_intent=lambda _binding: None
        )
        self.assertEqual(route.binding.family, "gateway")
        self.assertEqual(route.binding.funding, "api_key")
        self.assertEqual(route.binding.model, model)
        self.assertEqual(route.binding.effort, effort)
        self.assertEqual(
            route.binding.candidate_models,
            gateway.candidate_models if model == gateway.model else (model,),
        )
        self.assertIs(getattr(route.authority, "gateway_adapter", None), adapter)

        content = {
            "model": route.binding.model,
            "reasoning": {"effort": route.binding.effort},
            "input": "A bounded, offline scientific research fixture.",
            "max_output_tokens": LIMITS.output_tokens,
            "stream": True,
        }
        prepared = prepare_openai(route.binding, content, LIMITS)
        sent = []

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(str(request.url), FIXTURE_URL)
            self.assertEqual(request.headers["Authorization"], "Bearer " + FIXTURE_TOKEN)
            self.assertEqual(json.loads(request.content)["model"], model)
            self.assertEqual(json.loads(request.content)["reasoning"], {"effort": effort})
            with _transaction() as db:
                held = db.execute(
                    "SELECT input_bound FROM provider_attempts_v1 WHERE attempt_id=? AND state='intent'",
                    (route.binding.attempt_id,),
                ).fetchone()
            self.assertEqual(held[0], 10000, "the reviewed input bound must be held before send")
            sent.append(request)
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                text=response_stream(served, effort=effort),
            )

        result = await dispatch_openai(
            prepared,
            limits=LIMITS,
            authority=route.authority,
            transport=httpx.MockTransport(handler),
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["model"], served)
        self.assertEqual(len(sent), 1)
        with _transaction() as db:
            settled = db.execute(
                "SELECT p.state,p.observed_input,p.observed_output,"
                "g.observed_served_model,g.observed_served_effort "
                "FROM provider_attempts_v1 p "
                "JOIN provider_receipt_gateway_evidence_v1 g "
                "ON g.attempt_id=p.attempt_id AND g.digest=p.receipt_digest "
                "WHERE p.attempt_id=?",
                (route.binding.attempt_id,),
            ).fetchone()
        self.assertEqual(
            tuple(settled),
            ("settled", 10, 4, served, effort),
        )

        def attempt_evidence(attempt_id: str) -> tuple[Any, ...]:
            with _transaction() as db:
                row = db.execute(
                    "SELECT state,claim_id,binding_digest,held_units,charged_units,"
                    "receipt_digest,conflict FROM provider_attempts_v1 WHERE attempt_id=?",
                    (attempt_id,),
                ).fetchone()
                assert row is not None
                return tuple(row)

        original = attempt_evidence(route.binding.attempt_id)

        # A subsequent registered attempt has a distinct claim and preserves
        # the first settlement. An out-of-set response is not accepted or
        # eligible for a second physical dispatch of the same attempt.
        second_request = replace(request, attempt_id=str(uuid4()))
        second = await self.registration._resolver(self.fixture.browser).route(
            second_request, require_intent=lambda _binding: None
        )
        second_wire = prepare_openai(second.binding, content, LIMITS)
        unknown_sends = []

        def unknown_handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(str(request.url), FIXTURE_URL)
            with _transaction() as db:
                held = db.execute(
                    "SELECT state,held_units FROM provider_attempts_v1 WHERE attempt_id=?",
                    (second.binding.attempt_id,),
                ).fetchone()
            self.assertEqual(held[0], "intent")
            self.assertGreater(held[1], 0)
            unknown_sends.append(request)
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                text=(
                    response_stream("vendor-a/model", effort="medium")
                    if (model, effort) == ("vendor-a/model", "high")
                    else response_stream("vendor-c/unregistered")
                ),
            )

        transport = httpx.MockTransport(unknown_handler)
        with self.assertRaises(ProjectError):
            await dispatch_openai(
                second_wire, limits=LIMITS, authority=second.authority, transport=transport
            )

        unknown = attempt_evidence(second.binding.attempt_id)
        self.assertEqual(original[0], "settled")
        self.assertEqual(unknown[0], "unknown")
        self.assertGreater(unknown[3], 0)
        self.assertIsNone(unknown[4])
        # An out-of-set served model is contradictory ledger evidence. An
        # in-set model with unapproved effort remains unknown but is not an
        # identity contradiction. Neither permits a second physical send.
        self.assertEqual(unknown[6], int((model, effort) != ("vendor-a/model", "high")))
        with self.assertRaisesRegex(CloudResearchUnavailable, "already claimed"):
            await dispatch_openai(
                second_wire, limits=LIMITS, authority=second.authority, transport=transport
            )
        self.assertEqual(len(unknown_sends), 1)
        self.assertEqual(attempt_evidence(second.binding.attempt_id), unknown)
        self.assertEqual(attempt_evidence(route.binding.attempt_id), original)

        # Remove or revise the registration on the second credential-fence entry,
        # after lease resolution but before reservation. No credential, slot or
        # preference revision changes; the registration itself must be fenced.
        replacements = (
            None,
            replace(gateway, tariffs=replace(tariffs, revision="revised-tariffs")),
            replace(gateway, reviewed_input_capacity=30000),
        )
        for replacement in replacements:
            active_gateway = gateway
            stale_request = replace(request, attempt_id=str(uuid4()))
            stale = await self.registration._resolver(self.fixture.browser).route(
                stale_request, require_intent=lambda _binding: None
            )
            stale_wire = prepare_openai(stale.binding, content, LIMITS)
            changes_on_fence.extend((gateway, replacement))
            with self.assertRaisesRegex(ProjectError, "Gateway registration changed"):
                await dispatch_openai(
                    stale_wire,
                    limits=LIMITS,
                    authority=stale.authority,
                    transport=httpx.MockTransport(handler),
                )
            self.assertEqual(changes_on_fence, [])
            self.assertEqual(len(sent), 1)
            with _transaction() as db:
                row = db.execute(
                    "SELECT attempt_id FROM provider_attempts_v1 WHERE attempt_id=?",
                    (stale.binding.attempt_id,),
                ).fetchone()
            self.assertIsNone(row)
            self.assertEqual(attempt_evidence(route.binding.attempt_id), original)


class ProposalFixtureGatewayAdapter(FixtureGatewayAdapter):
    def prepare(
        self, binding: InferenceBinding, payload: Mapping[str, Any], limits: Limits
    ) -> WireAdmission:
        if (
            binding.family != "gateway"
            or payload.get("model") != binding.model
            or payload.get("reasoning") != {"effort": binding.effort}
            or payload.get("store") is not False
            or payload.get("stream") is not True
            or type(payload.get("max_output_tokens")) is not int
            or not isinstance(payload.get("instructions"), str)
            or not isinstance(payload.get("input"), str)
            or not isinstance(payload.get("text"), dict)
        ):
            raise ProjectError("Invalid fixture structured gateway request.")
        body = httpx.Request("POST", FIXTURE_URL, json=dict(payload)).content
        return admit_wire(binding, body, limits)


class RegisteredGatewayIngressTests(unittest.IsolatedAsyncioTestCase):
    async def _dispatch(self, binding: InferenceBinding, output_text: str):
        from unittest.mock import patch

        from pydantic import BaseModel, ConfigDict

        from sigma.inference_adapter import dispatch_openai
        from sigma.strategy_inference_ingress import (
            AdmittedAgenticRoute,
            AdmittedProposalRoute,
            infer_agentic_step,
            infer_proposal_text,
        )

        class FixtureAnswer(BaseModel):
            model_config = ConfigDict(extra="forbid", strict=True)
            answer: str

        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(
            binding, {"mode": "gateway", "status": "connected", "token": FIXTURE_TOKEN}
        )
        adapter = ProposalFixtureGatewayAdapter()
        authority.gateway_adapter = adapter
        authority.gateway_candidate_efforts = (
            ("vendor-a/model", "medium"),
            ("vendor-b/model", "high"),
        )
        sends = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            self.assertEqual(str(request.url), FIXTURE_URL)
            self.assertEqual(request.headers["Authorization"], "Bearer " + FIXTURE_TOKEN)
            self.assertTrue(body["stream"])
            self.assertEqual(body["model"], binding.model)
            sends.append(request)
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                text=response_stream("vendor-a/model", effort="medium", text_output=output_text),
            )

        async def dispatch(prepared, *, limits, authority, on_observation=None, **kwargs):
            return await dispatch_openai(
                prepared,
                limits=limits,
                authority=authority,
                transport=httpx.MockTransport(handler),
                on_observation=on_observation,
            )

        schema = FixtureAnswer.model_json_schema()
        with (
            patch(
                "sigma.strategy_inference_ingress.dispatch_proposal_openai", side_effect=dispatch
            ),
            patch("sigma.strategy_inference_ingress.dispatch_agentic_openai", side_effect=dispatch),
        ):
            proposal_route = AdmittedProposalRoute(binding, authority, LIMITS)
            proposal_text, proposal_observation = await infer_proposal_text(
                proposal_route,
                instructions="Return exactly one JSON answer.",
                context="A scientific test context.",
                schema_name="fixture_proposal",
                schema=schema,
                limits=LIMITS,
            )
            agentic_route = AdmittedAgenticRoute(binding, authority, limits=LIMITS)
            agentic_result, agentic_observation = await infer_agentic_step(
                agentic_route,
                instructions="Return exactly one JSON answer.",
                context="A scientific test context.",
                schema_type=FixtureAnswer,
                schema_name="fixture_agentic",
                limits=LIMITS,
            )

        self.assertEqual(len(sends), 2)
        self.assertEqual(json.loads(proposal_text), {"answer": "gateway candidate"})
        self.assertEqual(agentic_result.answer, "gateway candidate")
        for observation in (proposal_observation, agentic_observation):
            self.assertEqual(observation.binding, binding)
            self.assertEqual(observation.receipt.state, "terminal")
            self.assertEqual(observation.receipt.observed_served_model, "vendor-a/model")
            self.assertEqual(observation.receipt.observed_served_effort, "medium")

    async def test_proposal_and_agentic_ingress_use_gateway_adapter_and_verified_candidate(self):
        binding = replace(
            BINDING,
            model="fixture/auto",
            candidate_models=("vendor-a/model", "vendor-b/model"),
            default_candidate_model="vendor-a/model",
        )
        await self._dispatch(binding, json.dumps({"answer": "gateway candidate"}))

    def test_paper_attempt_retains_routing_alias_and_exact_served_candidate(self):
        from sigma.paper_inference import PaperAttempt, valid_attempt_metadata

        binding = replace(
            BINDING,
            model="fixture/auto",
            candidate_models=("vendor-a/model", "vendor-b/model"),
            default_candidate_model="vendor-a/model",
        )
        usage = UsageObservation(10, 4, 2, 1, False, 3)
        receipt = AttemptReceipt(
            "terminal",
            usage,
            200,
            observed_served_model="vendor-b/model",
            observed_served_effort="high",
        )
        attempt = PaperAttempt.from_binding(binding, usage, receipt=receipt)
        metadata = attempt.metadata()
        self.assertEqual(metadata["model"], "fixture/auto")
        self.assertEqual(metadata["effort"], "medium")
        self.assertEqual(metadata["observed_served_model"], "vendor-b/model")
        self.assertEqual(metadata["observed_served_effort"], "high")
        self.assertTrue(valid_attempt_metadata(metadata))
        overlapping = {**metadata, "usage": {**metadata["usage"], "cache_write_input_tokens": 9}}
        self.assertFalse(valid_attempt_metadata(overlapping))
