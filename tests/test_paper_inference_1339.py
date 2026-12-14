"""B3 actual paper-stage dispatch over offline B1 adapters."""

import asyncio
import json
import tempfile
import unittest
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import httpx2
from pydantic import BaseModel

from sigma import paper_inference, papers
from sigma.inference_adapter import CredentialLease, InferenceBinding, Limits, UsageObservation
from sigma.inference_vertex import VertexCapability
from sigma.projects import ProjectError


class Answer(BaseModel):
    result: str


OPENAI = InferenceBinding(
    owner="owner",
    project="project",
    operation_id="paper",
    attempt_id="review",
    connection_id="old",
    family="openai",
    kind="chatgpt_sponsored",
    funding="sponsored",
    inference_principal="old-account",
    billing_project=None,
    location=None,
    authorization_generation="generation",
    model="gpt-6.1-sol",
    effort="high",
)
VERTEX = replace(
    OPENAI,
    attempt_id="write",
    connection_id="new",
    family="vertex",
    kind="gemini",
    funding="google_project",
    inference_principal="new-account",
    billing_project="synthetic-project",
    location="global",
    model="gemini-3.5-flash",
)
CAPABILITY = VertexCapability(
    VERTEX.connection_id, VERTEX.model, "global", "high", "HIGH", (VERTEX.model,), True
)


def observed_attempt(authority):
    binding, receipt, _claim = authority.finish.await_args.args
    return paper_inference.PaperAttempt.from_binding(binding, receipt.usage).metadata()


class PaperInferenceTests(unittest.IsolatedAsyncioTestCase):
    def test_historical_attempt_metadata_is_strict_and_backward_compatible(self):
        from sigma.project_copy import _rewrite

        legacy = {
            "provider": "openai",
            "model": OPENAI.model,
            "effort": OPENAI.effort,
            "attempt_id": OPENAI.attempt_id,
        }
        self.assertTrue(paper_inference.valid_attempt_metadata(legacy))
        self.assertEqual(
            paper_inference.PaperAttempt(
                "openai", OPENAI.model, OPENAI.effort, OPENAI.attempt_id
            ).metadata(),
            legacy,
        )
        modern = paper_inference.PaperAttempt.from_binding(
            VERTEX, UsageObservation(10, 5, None, 2)
        ).metadata()
        self.assertTrue(paper_inference.valid_attempt_metadata(modern))
        self.assertFalse(paper_inference.valid_attempt_metadata({**modern, "funding": "sponsored"}))
        self.assertFalse(paper_inference.valid_attempt_metadata({**modern, "token": "secret"}))
        self.assertFalse(
            paper_inference.valid_attempt_metadata(
                {**modern, "usage": {**modern["usage"], "cached_input_tokens": 11}}
            )
        )
        self.assertEqual(
            _rewrite(modern, {VERTEX.connection_id: "replacement", VERTEX.attempt_id: "new-id"}),
            modern,
        )

    async def test_real_structured_entrypoint_switches_provider(self):
        old = AsyncMock()
        new = AsyncMock()
        old.resolve.return_value = CredentialLease(
            OPENAI, {"mode": "api_key", "status": "connected", "token": "synthetic"}
        )
        new.resolve.return_value = CredentialLease(VERTEX, {"access_token": "synthetic"})

        async def openai(request):
            self.assertEqual(request.content, old.before_dispatch.await_args.args[0].body)
            return httpx.Response(
                200,
                json={
                    "model": OPENAI.model,
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "content": [
                                {"type": "output_text", "text": '{"result":"review accepted"}'}
                            ],
                        }
                    ],
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                },
            )

        async def vertex(request):
            self.assertEqual(request.content, new.before_dispatch.await_args.args[0].body)
            self.assertIn("review accepted", request.content.decode())
            self.assertIn("Write from accepted review", request.content.decode())
            self.assertNotIn("old-account", request.content.decode())
            return httpx2.Response(
                200,
                json={
                    "responseId": "synthetic",
                    "modelVersion": VERTEX.model,
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [{"text": '{"result":"section accepted"}'}],
                            },
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 100,
                        "candidatesTokenCount": 30,
                        "thoughtsTokenCount": 10,
                        "totalTokenCount": 140,
                    },
                },
            )

        routes = iter(
            [
                paper_inference.PaperRoute(
                    OPENAI, old, openai_transport=httpx.MockTransport(openai)
                ),
                paper_inference.PaperRoute(
                    VERTEX, new, CAPABILITY, vertex_transport=httpx2.MockTransport(vertex)
                ),
            ]
        )

        async def resolve(project, path, schema_name):
            self.assertEqual(project, "project")
            self.assertIn(schema_name, {"sigma_fixture_review", "sigma_fixture_write"})
            return next(routes)

        state = papers._new_work(
            "a" * 64,
            "project",
            papers._paper_binding_fingerprint("admitted", OPENAI.connection_id),
            OPENAI.model,
            OPENAI.effort,
        )
        snapshots: list[dict[str, Any]] = []

        def select_next(base, *, resolved=False, binding_fingerprint=None):
            self.assertTrue(resolved)
            return papers._select_paper_call_config(
                base,
                state,
                {"ai_model": base["model"], "reasoning_effort": base["reasoning_effort"]},
                lambda: snapshots.append(json.loads(json.dumps(state))),
                binding_fingerprint=binding_fingerprint,
            )

        @contextmanager
        def observe_selection():
            token = papers._paper_model_for_call.set(select_next)
            try:
                yield
            finally:
                papers._paper_model_for_call.reset(token)

        with (
            observe_selection(),
            paper_inference.use_route(resolve),
            patch("sigma.papers.login_activity.require_execution_access"),
            patch(
                "sigma.papers._paper_connection_at_dispatch",
                side_effect=AssertionError("legacy fallback"),
            ),
            patch(
                "sigma.papers._paper_call_selection_settings",
                side_effect=AssertionError("ambient model settings"),
            ),
        ):
            review_usage = {}
            review, model = await papers._provider_structured(
                {"evidence": "frozen evidence"},
                {},
                {},
                instructions="Review frozen evidence",
                schema_name="sigma_fixture_review",
                response_model=Answer,
                project_id="project",
                usage_sink=review_usage,
            )
            self.assertEqual(model, OPENAI.model)
            historical = dict(review_usage["accepted_attempt"])
            state["plan_attempt"] = historical
            state["provider_calls_total"] = 1
            self.assertEqual(snapshots, [])
            usage: dict[str, Any] = dict(
                review_usage, estimated_cost_usd=9, cached_input_tokens=88, tag="keep"
            )
            section, model = await papers._provider_structured(
                {"accepted_review": review.model_dump()},
                {},
                {"model": OPENAI.model, "reasoning_effort": OPENAI.effort},
                instructions="Write from accepted review",
                schema_name="sigma_fixture_write",
                response_model=Answer,
                project_id="project",
                usage_sink=usage,
            )
        self.assertEqual(section.model_dump(), {"result": "section accepted"})
        self.assertEqual(model, VERTEX.model)
        self.assertEqual(historical, observed_attempt(old))
        self.assertEqual(usage["accepted_attempt"], observed_attempt(new))
        self.assertEqual(historical["funding"], "sponsored")
        self.assertEqual(usage["accepted_attempt"]["funding"], "google_project")
        self.assertEqual(usage["accepted_attempt"]["usage"]["output_tokens"], 40)
        self.assertEqual(review_usage["accepted_attempt"], historical)
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0]["plan_attempt"], historical)
        self.assertEqual(snapshots[0]["provider_calls_total"], 1)
        self.assertEqual(snapshots[0]["model"], VERTEX.model)
        self.assertEqual(snapshots[0]["reasoning_effort"], VERTEX.effort)
        self.assertEqual(
            snapshots[0]["binding_fingerprint"],
            papers._paper_binding_fingerprint("admitted", VERTEX.connection_id),
        )
        self.assertEqual(snapshots[0]["model_change_history"][0]["call_index"], 1)
        self.assertEqual(
            snapshots[0]["provider_change_history"][0]["reason"], "paper_next_dispatch"
        )
        self.assertEqual(usage["output_tokens"], 40)
        self.assertEqual(usage["usage_status"], "measured")
        self.assertEqual(usage["tag"], "keep")
        self.assertNotIn("estimated_cost_usd", usage)
        old.before_dispatch.assert_awaited_once()
        new.before_dispatch.assert_awaited_once()
        old.finish.assert_awaited_once()
        new.finish.assert_awaited_once()
        self.assertEqual(old.finish.await_args.args[0], OPENAI)
        self.assertEqual(new.finish.await_args.args[0], VERTEX)
        self.assertIsNone(await paper_inference.route_for("project", None, "fixture"))

    async def test_missing_and_invalid_usage_replace_previous_attempt(self):
        for raw_usage, status in (({}, "unavailable"), ({"input_tokens": -1}, "invalid")):
            with self.subTest(status=status):
                authority = AsyncMock()
                authority.resolve.return_value = CredentialLease(
                    OPENAI, {"mode": "api_key", "status": "connected", "token": "synthetic"}
                )

                async def transport(request, raw_usage=raw_usage):
                    return httpx.Response(
                        200,
                        json={
                            "model": OPENAI.model,
                            "status": "completed",
                            "output": [
                                {
                                    "type": "message",
                                    "content": [
                                        {"type": "output_text", "text": '{"result":"accepted"}'}
                                    ],
                                }
                            ],
                            "usage": raw_usage,
                        },
                    )

                route = paper_inference.PaperRoute(
                    OPENAI, authority, openai_transport=httpx.MockTransport(transport)
                )
                usage = {
                    "input_tokens": 10,
                    "output_tokens": 20,
                    "cached_input_tokens": 3,
                    "reasoning_output_tokens": 4,
                    "estimated_cost_usd": 1,
                    "usage_status": "measured",
                    "tag": "keep",
                }
                with (
                    paper_inference.use_route(AsyncMock(return_value=route)),
                    patch("sigma.papers.login_activity.require_execution_access"),
                ):
                    await papers._provider_structured(
                        {},
                        {},
                        {},
                        instructions="Review",
                        schema_name="sigma_fixture_review",
                        response_model=Answer,
                        project_id="project",
                        usage_sink=usage,
                    )
                self.assertEqual(
                    usage,
                    {
                        "usage_status": status,
                        "tag": "keep",
                        "accepted_attempt": observed_attempt(authority),
                    },
                )

    async def test_restart_rejects_other_project_without_auth(self):
        view = SimpleNamespace(project=SimpleNamespace(id="project"))
        with (
            patch("sigma.papers.inspect_project", return_value=view),
            patch("sigma.papers._snapshot", return_value=({}, "snapshot")),
            patch("sigma.papers._load_work", return_value={"project_id": "other"}),
            patch("sigma.papers.auth_context", side_effect=AssertionError("old provider")) as auth,
            patch("sigma.papers._write_reset_ledger") as ledger,
            self.assertRaisesRegex(ProjectError, "no resumable paper checkpoint"),
        ):
            await papers._restart_work_locked("path", "project", "old", "snapshot", False)
        auth.assert_not_awaited()
        ledger.assert_not_called()

    async def test_short_paper_uses_admitted_route(self):
        from papers_part1 import draft as valid_draft

        draft = valid_draft(ref="project:project")
        route = paper_inference.PaperRoute(OPENAI, AsyncMock())
        attempt = paper_inference.PaperAttempt.from_binding(OPENAI)
        dispatch = AsyncMock(return_value=paper_inference.PaperResult(draft, {}, attempt))
        captured: dict[str, object] = {}
        with (
            paper_inference.use_route(AsyncMock(return_value=route)),
            paper_inference.capture_attempt(captured),
            patch("sigma.papers.login_activity.require_execution_access"),
            patch("sigma.paper_inference.dispatch", dispatch),
            patch(
                "sigma.papers._paper_connection_at_dispatch", side_effect=AssertionError("legacy")
            ),
        ):
            result, model = await papers._provider({}, {}, {}, project_id="project")
        self.assertIs(result, draft)
        self.assertEqual(captured, attempt.metadata())
        checkpoint = {
            "one_shot_draft": draft.model_dump(),
            "one_shot_attempt": dict(captured),
            "binding_fingerprint": "old",
            "model": OPENAI.model,
            "reasoning_effort": OPENAI.effort,
        }
        self.assertTrue(
            papers._rebind_paper_checkpoint_provider(checkpoint, "new", VERTEX.model, VERTEX.effort)
        )
        self.assertEqual(checkpoint["one_shot_attempt"], attempt.metadata())
        self.assertEqual(checkpoint["one_shot_draft"], draft.model_dump())
        self.assertEqual(checkpoint["model"], VERTEX.model)
        self.assertEqual(model, OPENAI.model)
        dispatch.assert_awaited_once()
        call = dispatch.await_args
        assert call is not None
        self.assertIs(call.args[0], route)
        self.assertEqual(call.args[1]["model"], OPENAI.model)

    async def test_native_authoring_and_proofreading_keep_actual_pmt(self):
        from papers_part1 import draft as valid_draft

        from sigma import cloud_research
        from sigma.provider_lifecycle import BrowserAuthority
        from sigma.provider_managed_legacy import NativeLegacySelection, use_native_selection
        from sigma.provider_project_fence import ExecutionIdentity
        from sigma.provider_router import SelectedProvider
        from sigma.provider_routing import CatalogScope

        path = "/fixture.sigma"
        authored = valid_draft(ref="project:project")
        scope = CatalogScope("owner", "sponsor", "openai", "principal", None, None, "g", "v")
        sponsor = SelectedProvider(
            "sponsor", "chatgpt_sponsored", "openai", OPENAI.model, "high", scope
        )
        personal = replace(
            sponsor,
            connection_id="personal",
            kind="chatgpt",
            model="gpt-6-luna",
            effort="low",
            scope=replace(scope, connection_id="personal"),
        )
        revised_personal = replace(personal, effort="medium")
        registration = AsyncMock()
        registration.managed_launch_selection.side_effect = [sponsor, revised_personal]
        registration.managed_launch_route = lambda selected: selected.kind
        native = NativeLegacySelection(
            registration,
            BrowserAuthority("owner", "generation", "proof"),
            sponsor,
            "project",
            path,
            execution=ExecutionIdentity("paper", "a" * 32),
        )
        credential = {
            "mode": "chatgpt",
            "identity": "fixture",
            "token": "fixture-token",
            "status": "connected",
        }
        claim = cloud_research.ProviderAttempt(
            "job",
            "native-author-call",
            sponsor.model,
            native_funding="sponsored",
            native_project_claim=cloud_research.NativeProjectClaimIdentity(
                "job",
                "native-author-call",
                "workspace",
                "owner",
                "project",
                "fixture",
                "epoch",
                "a" * 64,
                100,
                100,
                False,
            ),
        )
        sends = []

        def send(request):
            wire = json.loads(request.content)
            expected = sponsor if not sends else revised_personal
            self.assertEqual(wire["model"], expected.model)
            self.assertEqual(wire["reasoning"], {"effort": expected.effort})
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-token")
            self.assertTrue(wire["stream"])
            self.assertNotIn("max_output_tokens", wire)
            sends.append(wire)
            return httpx.Response(200, content=b"fixture")

        def response(model, output):
            return {
                "model": model,
                "status": "completed",
                "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": output}]}
                ],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }

        client_type = httpx.AsyncClient
        accepted: dict[str, Any] = {}
        usage: dict[str, Any] = {}
        with (
            patch.object(NativeLegacySelection, "verify_context", return_value=credential),
            patch(
                "sigma.provider_managed_legacy.require_unfunded_native_paper"
            ) as require_unfunded,
            patch.object(
                NativeLegacySelection, "claim_project_attempt", side_effect=[claim, None]
            ) as reserve,
            patch.object(papers.login_activity, "require_execution_access"),
            patch(
                "sigma.model_dispatch.private_response_if_selected",
                side_effect=AssertionError("ambient worker"),
            ),
            patch.object(
                papers,
                "completed",
                side_effect=[
                    response(sponsor.model, authored.model_dump_json()),
                    response(revised_personal.model, '{"result":"accepted"}'),
                ],
            ),
            patch.object(
                papers.httpx,
                "AsyncClient",
                side_effect=lambda **kwargs: client_type(transport=httpx.MockTransport(send)),
            ),
            patch.object(cloud_research, "settle_provider_attempt") as settle,
            patch.object(cloud_research, "finish_provider_attempt"),
        ):
            with (
                use_native_selection(native),
                paper_inference.capture_attempt(accepted),
            ):
                draft, _ = await papers._provider({}, credential, {}, "project", path)
            self.assertEqual(draft.model_dump(), authored.model_dump())
            self.assertTrue(paper_inference.valid_attempt_metadata(accepted))
            self.assertEqual(accepted["attempt_id"], claim.call_id)
            self.assertEqual(accepted["funding"], "sponsored")
            self.assertEqual(accepted["model"], sponsor.model)
            original = dict(accepted)
            with use_native_selection(replace(native, selected=personal)):
                result, _ = await papers._provider_structured(
                    {"draft": draft.model_dump()},
                    credential,
                    {},
                    instructions="Review accepted paper",
                    schema_name="sigma_fixture_review",
                    response_model=Answer,
                    project_id="project",
                    project_path_value=path,
                    usage_sink=usage,
                )
            self.assertEqual(result.model_dump(), {"result": "accepted"})
            self.assertEqual(reserve.await_count, 2)
            self.assertEqual(require_unfunded.call_count, 2)
            self.assertEqual(registration.managed_launch_selection.await_count, 2)
            registration.managed_launch_selection.assert_awaited_with(
                native.browser, slot="primary", task=None
            )
            self.assertIs(settle.call_args_list[0].args[0], claim)
            self.assertIsNone(settle.call_args_list[1].args[0])
        self.assertEqual(len(sends), 2)
        self.assertEqual(accepted, original)
        proofread = usage["accepted_attempt"]
        self.assertTrue(paper_inference.valid_attempt_metadata(proofread))
        self.assertNotEqual(proofread["attempt_id"], accepted["attempt_id"])
        self.assertEqual(proofread["model"], personal.model)
        self.assertEqual(proofread["effort"], revised_personal.effort)
        self.assertEqual(proofread["funding"], "personal")
        config = {"model": revised_personal.model, "reasoning_effort": revised_personal.effort}
        work = {
            **config,
            "one_shot_attempt": accepted,
            "proofreading_completed_attempts": {"1": proofread},
        }
        generation = papers._generation_provider_summary(credential, config, sponsor.model, work)
        generation["proofreading"] = {}
        papers._update_proofreading_provider_summary(generation, credential, config, work)
        self.assertEqual(generation["model"], sponsor.model)
        self.assertEqual(generation["reasoning_effort"], sponsor.effort)
        self.assertEqual(generation["provider_summary_scope"], "accepted_authoring_attempt")
        self.assertEqual(generation["proofreading"]["model"], personal.model)

    async def test_read_only_selection_is_project_scoped(self):
        choice = paper_inference.PaperSelection(
            "project", "new", "vertex", VERTEX.model, VERTEX.effort
        )
        resolver = AsyncMock(return_value=choice)
        with paper_inference.use_selection(resolver):
            self.assertEqual(await paper_inference.selection_for("project", "/project"), choice)
            resolver.assert_awaited_once_with("project", "/project")
            with self.assertRaisesRegex(ProjectError, "selection unavailable"):
                await paper_inference.selection_for("other", "/other")
        self.assertIsNone(await paper_inference.selection_for("project", "/project"))

    def test_optional_section_history_cannot_hide_paid_draft(self):
        from papers_part1 import draft as valid_draft

        draft = valid_draft(ref="project:project").model_dump()
        attempt = paper_inference.PaperAttempt.from_binding(OPENAI).metadata()
        work = papers._new_work("a" * 64, "project", "b" * 64, OPENAI.model, OPENAI.effort)
        work["validated_draft"] = draft
        work["section_attempts"] = {
            "1": attempt,
            "01": attempt,
            "²": attempt,
            "9" * 5000: attempt,
        }
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "checkpoint.json"
            file.write_text(json.dumps(work), encoding="utf-8")
            with (
                patch("sigma.papers._read_reset_ledger", return_value=None),
                patch("sigma.papers._work_file", return_value=file),
            ):
                recovered = papers._load_work(directory)
        assert recovered is not None
        self.assertEqual(recovered["validated_draft"], draft)
        self.assertEqual(recovered["section_attempts"], {"1": attempt})
        candidate = dict(recovered)
        papers._stage_section_attempt(candidate, "1", {})
        self.assertEqual(candidate["section_attempts"], {})
        self.assertEqual(recovered["section_attempts"], {"1": attempt})

    async def test_trusted_route_caps_reject_before_claim_and_tighten_deadline(self):
        authority = AsyncMock()
        trusted = Limits(0.5, 20_000, 8_000, 100)
        route = paper_inference.PaperRoute(OPENAI, authority, limits=trusted)
        resolver = AsyncMock(return_value=route)
        raw = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": '{"result":"accepted"}'}],
                }
            ]
        }
        with (
            paper_inference.use_route(resolver),
            patch("sigma.papers.login_activity.require_execution_access"),
            patch("sigma.paper_inference.dispatch_openai", new_callable=AsyncMock) as dispatch,
        ):
            dispatch.return_value = raw
            with self.assertRaisesRegex(ProjectError, "trusted admission limit"):
                await papers._provider_structured(
                    {},
                    {},
                    {},
                    instructions="Review",
                    schema_name="sigma_fixture_review",
                    response_model=Answer,
                    project_id="project",
                    max_output_tokens=101,
                )
            dispatch.assert_not_awaited()
            authority.resolve.assert_not_awaited()
            authority.before_dispatch.assert_not_awaited()
            result, _ = await papers._provider_structured(
                {},
                {},
                {},
                instructions="Review",
                schema_name="sigma_fixture_review",
                response_model=Answer,
                project_id="project",
                max_output_tokens=100,
            )
            self.assertEqual(result.model_dump(), {"result": "accepted"})
            dispatch.assert_awaited_once()
            call = dispatch.await_args
            assert call is not None
            self.assertEqual(call.kwargs["limits"], trusted)

    def test_editorial_provenance_only_includes_completed_receipts(self):
        attempt = paper_inference.PaperAttempt.from_binding(OPENAI).metadata()
        other = paper_inference.PaperAttempt.from_binding(VERTEX).metadata()

        def unit(status, metadata):
            return {
                "result_sha256": "fixture",
                "attempts": [{"status": status, "usage": {"accepted_attempt": metadata}}],
            }

        work = {
            "editorial_revision": {
                "units": {
                    "local-1": unit("complete", attempt),
                    "local-2": unit("dispatched", other),
                    "local-3": unit("unavailable", other),
                    "local-4": unit("complete", {"invalid": True}),
                }
            },
            "editorial_document": {"units": {"document-1": unit("complete", other)}},
        }
        self.assertEqual(
            papers._accepted_authoring_provenance(work),
            {
                "editorial_completed_attempts": {
                    "editorial_revision": {"local-1": attempt},
                    "editorial_document": {"document-1": other},
                }
            },
        )

    async def test_generation_preflight_uses_selected_connection_without_legacy_auth(self):
        choice = paper_inference.PaperSelection(
            "project", "new", "vertex", VERTEX.model, VERTEX.effort
        )
        view = SimpleNamespace(project=SimpleNamespace(id="project"))
        resolver = AsyncMock(return_value=choice)
        route = AsyncMock()
        with (
            paper_inference.use_selection(resolver),
            paper_inference.use_route(route),
            patch("sigma.papers.auth_context", side_effect=AssertionError("legacy auth")),
            patch("sigma.papers.configuration", side_effect=AssertionError("legacy config")),
        ):
            auth, config = await papers._paper_generation_preflight("/project", view)
            self.assertEqual(auth["identity"], "new")
            self.assertEqual(auth["family"], "vertex")
            self.assertNotIn("token", auth)
            self.assertEqual(config["model"], VERTEX.model)
            route.assert_not_awaited()
        with paper_inference.use_selection(resolver):
            with self.assertRaisesRegex(ProjectError, "admission unavailable"):
                await papers._paper_generation_preflight("/project", view)
            with self.assertRaisesRegex(ProjectError, "admission unavailable"):
                await paper_inference.route_for("project", "/project", "sigma_research_paper")

    async def test_public_paper_resume_changes_provider_without_reauthoring(self):
        from paper_scores import project_judgment
        from papers_part1 import draft, mock_pdf_inspection

        from sigma import paper_eli5, paper_scores
        from sigma.projects import initialize_project

        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "provider-restart.sigma")
            project_id = initialize_project(
                path, "Provider restart", "Preserve evidence."
            ).project.id
            authored = draft(ref=f"project:{project_id}")
            old_binding = replace(OPENAI, project=project_id)
            new_binding = replace(VERTEX, project=project_id)
            score_binding = replace(old_binding, attempt_id="score-final")
            old_authority = AsyncMock()
            new_authority = AsyncMock()
            score_authority = AsyncMock()
            old_authority.resolve.return_value = CredentialLease(
                old_binding,
                {"mode": "api_key", "status": "connected", "token": "fixture-author-secret-81"},
            )
            new_authority.resolve.side_effect = lambda binding: CredentialLease(
                binding, {"access_token": "fixture-proofreader-secret-82"}
            )
            score_authority.resolve.return_value = CredentialLease(
                score_binding,
                {"mode": "api_key", "status": "connected", "token": "fixture-score-secret-83"},
            )

            async def old_transport(_request):
                return httpx.Response(
                    200,
                    json={
                        "model": old_binding.model,
                        "status": "completed",
                        "output": [
                            {
                                "type": "message",
                                "content": [
                                    {"type": "output_text", "text": authored.model_dump_json()}
                                ],
                            }
                        ],
                        "usage": {"input_tokens": 100, "output_tokens": 50},
                    },
                )

            async def new_transport(_request):
                return httpx2.Response(
                    200,
                    json={
                        "responseId": "synthetic",
                        "modelVersion": new_binding.model,
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": '{"corrections":[]}'}],
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 100,
                            "candidatesTokenCount": 20,
                            "totalTokenCount": 120,
                        },
                    },
                )

            old_route = paper_inference.PaperRoute(
                old_binding, old_authority, openai_transport=httpx.MockTransport(old_transport)
            )

            async def score_transport(_request):
                return httpx.Response(
                    200,
                    json={
                        "model": score_binding.model,
                        "status": "completed",
                        "output": [
                            {
                                "type": "message",
                                "content": [
                                    {
                                        "type": "output_text",
                                        "text": project_judgment().model_dump_json(),
                                    }
                                ],
                            }
                        ],
                        "usage": {"input_tokens": 100, "output_tokens": 50},
                    },
                )

            score_route = paper_inference.PaperRoute(
                score_binding,
                score_authority,
                openai_transport=httpx.MockTransport(score_transport),
            )
            selected = old_binding
            proofread_ids: list[str] = []

            async def selection(candidate_id, candidate_path):
                self.assertEqual((candidate_id, candidate_path), (project_id, path))
                return paper_inference.PaperSelection(
                    project_id,
                    selected.connection_id,
                    selected.family,
                    selected.model,
                    selected.effort,
                )

            async def route(candidate_id, candidate_path, schema):
                self.assertEqual((candidate_id, candidate_path), (project_id, path))
                if selected is old_binding:
                    self.assertEqual(schema, "sigma_research_paper")
                    return old_route
                if selected is score_binding:
                    self.assertEqual(schema, "sigma_paper_score_v4")
                    return score_route
                self.assertEqual(schema, "sigma_tex_proofread_patches")
                attempt_id = f"proofread-{len(proofread_ids) + 1}"
                proofread_ids.append(attempt_id)
                return paper_inference.PaperRoute(
                    replace(new_binding, attempt_id=attempt_id),
                    new_authority,
                    CAPABILITY,
                    vertex_transport=httpx2.MockTransport(new_transport),
                )

            async def switch_at_scoring(event):
                nonlocal selected
                if event["stage"] == "scoring":
                    selected = score_binding

            async def stop_after_authoring(event):
                if event["stage"] == "validation":
                    raise ProjectError("fixture interruption after saved authoring")

            with (
                paper_inference.use_selection(selection),
                paper_inference.use_route(route),
                patch("sigma.papers.auth_context", side_effect=AssertionError("legacy auth")),
                patch("sigma.papers.configuration", side_effect=AssertionError("legacy config")),
                patch("sigma.papers.login_activity.require_execution_access"),
                patch.object(
                    papers.paper_writing_sources,
                    "select",
                    new=AsyncMock(return_value=([], "unavailable")),
                ),
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                patch.object(paper_scores, "_context", return_value={"pdf": "fixture"}),
                mock_pdf_inspection(),
            ):
                with self.assertRaisesRegex(ProjectError, "fixture interruption"):
                    await papers.generate(
                        path,
                        old_binding.connection_id,
                        project_id,
                        progress=stop_after_authoring,
                        automatically_score_paper=True,
                        editorial_attention="none",
                    )
                saved = papers._load_work(path)
                assert saved is not None
                self.assertEqual(saved["one_shot_attempt"]["provider"], "openai")
                self.assertEqual(saved["provider_calls"], 1)
                self.assertTrue(saved["automatically_score_paper"])
                old_authority.before_dispatch.assert_awaited_once()
                selected = new_binding
                result = await papers.generate(
                    path,
                    new_binding.connection_id,
                    project_id,
                    progress=switch_at_scoring,
                    automatically_score_paper=True,
                    editorial_attention="none",
                )

            record = papers.get_paper(path, result["paper_id"])
            generation = record["generation"]
            self.assertEqual(generation["one_shot_attempt"], saved["one_shot_attempt"])
            self.assertTrue(generation["proofreading_completed_attempts"])
            self.assertEqual(
                {a["provider"] for a in generation["proofreading_completed_attempts"].values()},
                {"vertex"},
            )
            old_authority.before_dispatch.assert_awaited_once()
            self.assertGreater(new_authority.before_dispatch.await_count, 0)
            self.assertEqual(generation["provider"], old_binding.family)
            self.assertEqual(generation["model"], old_binding.model)
            self.assertEqual(generation["reasoning_effort"], old_binding.effort)
            self.assertEqual(generation["provider_summary_scope"], "accepted_authoring_attempt")
            self.assertTrue(generation["automatically_score_paper"])
            self.assertIsNotNone(record["score"], "Automatic scoring did not persist")
            self.assertEqual(
                record["score"]["provider_attempt"],
                observed_attempt(score_authority),
            )
            score_authority.before_dispatch.assert_awaited_once()
            completed_ids = [
                a["attempt_id"] for a in generation["proofreading_completed_attempts"].values()
            ]
            self.assertEqual(set(completed_ids), set(proofread_ids))
            ids = [old_binding.attempt_id, *completed_ids, score_binding.attempt_id]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertIsNone(papers._load_work(path))

            # The real registration factory will supply these lifecycles.
            # Exercise the task-owned domain seam with offline adapter wire.
            caller = asyncio.current_task()
            operations = []
            closed = []
            manual_binding = replace(score_binding, attempt_id="manual-score-final")
            manual_authority = AsyncMock()

            @asynccontextmanager
            async def manual_lifecycle(identity):
                nonlocal manual_binding
                self.assertIsNot(asyncio.current_task(), caller)
                self.assertEqual(identity.kind, "score")
                self.assertEqual(identity.paper_id, result["paper_id"])
                self.assertEqual(identity.pdf_sha256, record["pdf_sha256"])
                self.assertEqual(identity.project_id, project_id)
                paper_inference.require_auxiliary_intent(identity)
                operations.append(identity.operation_id)
                manual_binding = replace(manual_binding, operation_id=identity.operation_id)
                manual_authority.resolve.return_value = CredentialLease(
                    manual_binding,
                    {"mode": "api_key", "status": "connected", "token": "fixture-manual-score-key"},
                )

                async def resolve(_project, _path, _schema):
                    return paper_inference.PaperRoute(
                        manual_binding,
                        manual_authority,
                        openai_transport=httpx.MockTransport(score_transport),
                    )

                try:
                    yield resolve
                finally:
                    closed.append(identity.operation_id)

            selected = score_binding
            manual = paper_inference.PaperAuxiliaryAdmission(selection, manual_lifecycle)
            with (
                patch.object(paper_scores, "_context", return_value={"pdf": "fixture"}),
                patch("sigma.papers.login_activity.require_execution_access"),
                mock_pdf_inspection(),
            ):
                rescored = await paper_scores.score_paper(
                    path,
                    result["paper_id"],
                    selected.connection_id,
                    project_id,
                    force=True,
                    auxiliary=manual,
                )
                reused = await paper_scores.score_paper(
                    path, result["paper_id"], selected.connection_id, project_id, auxiliary=manual
                )
            self.assertEqual(rescored, reused)
            self.assertEqual(
                rescored["provider_attempt"],
                observed_attempt(manual_authority),
            )
            saved_score_attempt = paper_scores._read_attempt(path, result["paper_id"])
            assert saved_score_attempt is not None
            self.assertEqual(saved_score_attempt["attempt_id"], operations[0])
            manual_authority.before_dispatch.assert_awaited_once()
            manual_authority.finish.assert_awaited_once()

            # A distinct operation owns ELI5, rather than the generation or score job.
            explain_binding = replace(new_binding, attempt_id="explain-final")
            explain_authority = AsyncMock()
            markdown = (
                "## The question\nWhat does the saved evidence establish?\n\n"
                "## What the research found\nThe saved record contains an objective.\n\n"
                "## What's cool about it\nThe paper preserves its source.\n\n"
                "## What we still don't know\nNo formal proof was established.\n\n"
                "*AI-generated explanation, not an independent check of the research.*"
            )

            async def explain_transport(_request):
                return httpx2.Response(
                    200,
                    json={
                        "responseId": "fixture-explanation",
                        "modelVersion": explain_binding.model,
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": json.dumps({"markdown": markdown})}],
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 100,
                            "candidatesTokenCount": 20,
                            "totalTokenCount": 120,
                        },
                    },
                )

            async def explain_route(candidate_id, candidate_path, schema):
                self.assertEqual((candidate_id, candidate_path), (project_id, path))
                self.assertEqual(schema, "sigma_paper_eli5_v2")
                return paper_inference.PaperRoute(
                    explain_binding,
                    explain_authority,
                    CAPABILITY,
                    vertex_transport=httpx2.MockTransport(explain_transport),
                )

            @asynccontextmanager
            async def explain_lifecycle(identity):
                nonlocal explain_binding
                self.assertIsNot(asyncio.current_task(), caller)
                self.assertEqual(identity.kind, "eli5")
                self.assertEqual(identity.paper_id, result["paper_id"])
                self.assertEqual(identity.pdf_sha256, record["pdf_sha256"])
                paper_inference.require_auxiliary_intent(identity)
                operations.append(identity.operation_id)
                explain_binding = replace(explain_binding, operation_id=identity.operation_id)
                explain_authority.resolve.return_value = CredentialLease(
                    explain_binding, {"access_token": "fixture-explanation-secret"}
                )
                try:
                    yield explain_route
                finally:
                    closed.append(identity.operation_id)

            selected = explain_binding

            @asynccontextmanager
            async def clean_failure(identity):
                paper_inference.require_auxiliary_intent(identity)
                raise ProjectError("fixture pre-wire denial")
                yield explain_route

            unavailable = paper_inference.PaperAuxiliaryAdmission(selection, clean_failure)
            with self.assertRaisesRegex(ProjectError, "fixture pre-wire denial"):
                await paper_eli5.explain(
                    path,
                    result["paper_id"],
                    explain_binding.connection_id,
                    project_id,
                    auxiliary=unavailable,
                )
            self.assertEqual(len(operations), 1)
            auxiliary = paper_inference.PaperAuxiliaryAdmission(selection, explain_lifecycle)
            with (
                patch("sigma.openai_connection.auth_context", side_effect=AssertionError),
                patch("sigma.papers.login_activity.require_execution_access"),
            ):
                first = await paper_eli5.explain(
                    path,
                    result["paper_id"],
                    explain_binding.connection_id,
                    project_id,
                    auxiliary=auxiliary,
                )
                second = await paper_eli5.explain(
                    path,
                    result["paper_id"],
                    explain_binding.connection_id,
                    project_id,
                    auxiliary=auxiliary,
                )
            self.assertEqual(len(operations), 2)
            self.assertEqual(len(set(operations)), 2)
            self.assertEqual(closed, operations)
            self.assertNotIn(manual_binding.attempt_id, ids)
            self.assertEqual((first, second), (markdown, markdown))
            explain_authority.before_dispatch.assert_awaited_once()
            explain_authority.finish.assert_awaited_once()
            explanation_record = papers._read_one(path, result["paper_id"])["eli5"]
            self.assertEqual(
                explanation_record["provider_attempt"],
                observed_attempt(explain_authority),
            )
            self.assertEqual(explanation_record["source_sha256"], record["pdf_sha256"])
            self.assertNotIn(explain_binding.attempt_id, ids)

            # If the accepted cache is unavailable, a surviving durable marker
            # is not permission to repeat an already dispatched explanation.
            with (
                patch.object(paper_eli5, "cached", return_value=None),
                self.assertRaisesRegex(ProjectError, "previous explanation may have been billed"),
            ):
                await paper_eli5.explain(
                    path,
                    result["paper_id"],
                    explain_binding.connection_id,
                    project_id,
                    auxiliary=auxiliary,
                )
            self.assertEqual(len(operations), 2)
            explain_authority.before_dispatch.assert_awaited_once()

    async def test_uncertain_authority_entry_marks_dispatch_boundary(self):
        from sigma.inference_adapter import WireAdmission

        authority = AsyncMock()
        authority.before_dispatch.side_effect = ProjectError("uncertain reservation")
        observed = paper_inference._ObserveReceipt(authority)
        wire = WireAdmission(OPENAI, "a" * 64, 2, 50, b"{}")
        lease = CredentialLease(
            OPENAI, {"mode": "api_key", "status": "connected", "token": "synthetic"}
        )
        with paper_inference.observe_dispatch_boundary() as boundary:
            self.assertFalse(boundary.entered)
            with self.assertRaisesRegex(ProjectError, "uncertain reservation"):
                await observed.before_dispatch(wire, lease, "fixture-claim")
            self.assertTrue(boundary.entered)
        authority.before_dispatch.assert_awaited_once()

    async def test_long_form_native_plan_sections_and_resume(self):
        from papers_part1 import fast_package

        package, plan = fast_package(section_count=2)
        project_id = package["project_id"]
        state = papers._new_work("e" * 64, project_id, "f" * 64, OPENAI.model, OPENAI.effort)
        attempts = []
        authorities = []

        async def resolve(candidate_id, _path, schema):
            self.assertEqual(candidate_id, project_id)
            self.assertIn(schema, {"sigma_long_paper_plan", "sigma_long_paper_section"})
            is_plan = schema == "sigma_long_paper_plan"
            binding = replace(
                OPENAI if is_plan else VERTEX,
                project=project_id,
                attempt_id=f"long-{len(attempts) + 1}",
            )
            attempts.append(binding.attempt_id)
            authority = AsyncMock()
            authorities.append(authority)
            if is_plan:
                authority.resolve.return_value = CredentialLease(
                    binding,
                    {"mode": "api_key", "status": "connected", "token": "fixture-long-plan-secret"},
                )

                async def transport(_request):
                    return httpx.Response(
                        200,
                        json={
                            "model": binding.model,
                            "status": "completed",
                            "output": [
                                {
                                    "type": "message",
                                    "content": [
                                        {"type": "output_text", "text": plan.model_dump_json()}
                                    ],
                                }
                            ],
                            "usage": {"input_tokens": 100, "output_tokens": 50},
                        },
                    )

                return paper_inference.PaperRoute(
                    binding, authority, openai_transport=httpx.MockTransport(transport)
                )
            authority.resolve.return_value = CredentialLease(
                binding, {"access_token": "fixture-long-section-secret"}
            )
            section = papers.LongSectionDraft(paragraphs=["The saved record remains unverified."])

            async def vertex(_request):
                return httpx2.Response(
                    200,
                    json={
                        "responseId": binding.attempt_id,
                        "modelVersion": binding.model,
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": section.model_dump_json()}],
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 100,
                            "candidatesTokenCount": 20,
                            "totalTokenCount": 120,
                        },
                    },
                )

            return paper_inference.PaperRoute(
                binding, authority, CAPABILITY, vertex_transport=httpx2.MockTransport(vertex)
            )

        async def generate():
            return await papers._generate_long_draft(
                package,
                {"identity": "fixture", "mode": "api_key", "token": "unused"},
                {"model": OPENAI.model, "reasoning_effort": OPENAI.effort},
                state,
                lambda _value: None,
                project_id=project_id,
                structured_fast_path=True,
            )

        with (
            paper_inference.use_route(resolve),
            patch("sigma.papers.login_activity.require_execution_access"),
            patch(
                "sigma.papers._paper_connection_at_dispatch",
                side_effect=AssertionError("legacy fallback"),
            ),
        ):
            generated, calls, _ = await generate()
        self.assertEqual(calls, 3)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(state["plan_attempt"], observed_attempt(authorities[0]))
        self.assertEqual(
            {a["attempt_id"] for a in state["section_attempts"].values()},
            set(attempts[1:]),
        )
        self.assertEqual({a["provider"] for a in state["section_attempts"].values()}, {"vertex"})
        for authority in authorities:
            authority.before_dispatch.assert_awaited_once()
            authority.finish.assert_awaited_once()
        self.assertEqual(
            [section.heading for section in generated.sections],
            [section.heading for section in plan.sections],
        )
        forbidden = AsyncMock(side_effect=AssertionError("accepted work replayed"))
        with paper_inference.use_route(forbidden):
            resumed, resumed_calls, _ = await generate()
        self.assertEqual(resumed_calls, calls)
        self.assertEqual(resumed, generated)
        forbidden.assert_not_awaited()

    async def test_native_legacy_extraction_reduction_replay(self):
        from papers_part1 import fast_package

        from sigma import editorial_guide

        package, plan = fast_package()
        package["editorial_guide"] = editorial_guide.frozen_snapshot()
        guide = package["editorial_guide"]["markdown"]
        project_id = package["project_id"]
        project_ref, session_ref = [item["id"] for item in package["sources"]]
        _, digest = papers._validate_frozen_snapshot(package, project_id)
        state = papers._new_work(digest, project_id, "b" * 64, OPENAI.model, "high")
        calls = []
        authorities = []
        receipts = {}

        async def resolve(candidate_id, _path, stage):
            self.assertEqual(candidate_id, project_id)
            self.assertIn(
                stage,
                {
                    "sigma_paper_evidence_batch",
                    "sigma_paper_evidence_reduction",
                    "sigma_long_paper_plan",
                    "sigma_long_paper_section",
                },
            )
            binding = replace(
                VERTEX if stage == "sigma_paper_evidence_reduction" else OPENAI,
                project=project_id,
                attempt_id=f"legacy-{len(calls) + 1}",
            )
            calls.append(stage)
            authority = AsyncMock()
            authorities.append(authority)
            receipts[binding.attempt_id] = authority
            if binding.family == "vertex":
                authority.resolve.return_value = CredentialLease(
                    binding, {"access_token": "fixture-legacy-reduction-secret"}
                )

                async def vertex(request):
                    self.assertIn(
                        "The exact proof construction remains conditional", request.content.decode()
                    )
                    result = papers.EvidenceBatchResult(
                        notes=[
                            papers.EvidenceNote(
                                statement="The recorded candidate remains conditional.",
                                kind="limitation",
                                evidence_refs=[project_ref, session_ref],
                            )
                        ],
                        conflicts_or_gaps=[],
                    )
                    return httpx2.Response(
                        200,
                        json={
                            "responseId": binding.attempt_id,
                            "modelVersion": binding.model,
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [{"text": result.model_dump_json()}],
                                    },
                                    "finishReason": "STOP",
                                }
                            ],
                            "usageMetadata": {
                                "promptTokenCount": 100,
                                "candidatesTokenCount": 20,
                                "totalTokenCount": 120,
                            },
                        },
                    )

                return paper_inference.PaperRoute(
                    binding, authority, CAPABILITY, vertex_transport=httpx2.MockTransport(vertex)
                )

            authority.resolve.return_value = CredentialLease(
                binding,
                {"mode": "api_key", "status": "connected", "token": "fixture-legacy-wire-secret"},
            )

            async def transport(request):
                payload = json.loads(request.content)
                self.assertIn(guide, payload["instructions"])
                self.assertEqual(payload["text"]["format"]["name"], stage)
                data = json.loads(payload["input"])
                if stage == "sigma_paper_evidence_batch":
                    result = papers.EvidenceBatchResult(
                        notes=[
                            papers.EvidenceNote(
                                statement="A candidate mathematical bound is recorded.",
                                kind="result",
                                evidence_refs=[project_ref],
                            ),
                            papers.EvidenceNote(
                                statement="The exact proof construction remains conditional.",
                                kind="limitation",
                                evidence_refs=[session_ref],
                            ),
                            papers.EvidenceNote(
                                statement="Independent proof verification has not been performed.",
                                kind="negative",
                                evidence_refs=[session_ref],
                            ),
                        ],
                        conflicts_or_gaps=[],
                        covered_field_refs=[field["field_ref"] for field in data["fields"]],
                    )
                elif stage == "sigma_long_paper_plan":
                    result = plan
                else:
                    result = papers.LongSectionDraft(
                        paragraphs=["The recorded candidate remains conditional."]
                    )
                return httpx.Response(
                    200,
                    json={
                        "model": binding.model,
                        "status": "completed",
                        "output": [
                            {
                                "type": "message",
                                "content": [
                                    {"type": "output_text", "text": result.model_dump_json()}
                                ],
                            }
                        ],
                        "usage": {"input_tokens": 100, "output_tokens": 50},
                    },
                )

            return paper_inference.PaperRoute(
                binding, authority, openai_transport=httpx.MockTransport(transport)
            )

        async def generate():
            return await papers._generate_long_draft(
                package,
                {"identity": "fixture", "mode": "api_key", "token": "unused"},
                {"model": OPENAI.model, "reasoning_effort": OPENAI.effort},
                state,
                lambda _value: None,
                project_id=project_id,
                structured_fast_path=False,
            )

        with (
            paper_inference.use_route(resolve),
            patch("sigma.papers.login_activity.require_execution_access"),
            patch.object(papers, "MAX_PLANNER_INDEX_BYTES", 250),
            patch(
                "sigma.papers._paper_connection_at_dispatch",
                side_effect=AssertionError("legacy fallback"),
            ),
        ):
            generated, count, batches = await generate()
        self.assertEqual(batches, 1)
        self.assertEqual(
            calls,
            [
                "sigma_paper_evidence_batch",
                "sigma_paper_evidence_reduction",
                "sigma_long_paper_plan",
                *(["sigma_long_paper_section"] * len(plan.sections)),
            ],
        )
        self.assertEqual(count, len(calls))
        self.assertEqual(
            list(state["evidence_attempts"].values()), [observed_attempt(receipts["legacy-1"])]
        )
        self.assertEqual(
            list(state["reduction_attempts"].values()), [observed_attempt(receipts["legacy-2"])]
        )
        self.assertEqual(state["plan_attempt"], observed_attempt(receipts["legacy-3"]))
        self.assertEqual(len(state["section_attempts"]), len(plan.sections))
        self.assertEqual(
            {a["attempt_id"] for a in state["section_attempts"].values()},
            set(receipts) - {"legacy-1", "legacy-2", "legacy-3"},
        )
        for authority in authorities:
            authority.before_dispatch.assert_awaited_once()
            authority.finish.assert_awaited_once()
        forbidden = AsyncMock(side_effect=AssertionError("accepted evidence replayed"))
        with (
            paper_inference.use_route(forbidden),
            patch.object(papers, "MAX_PLANNER_INDEX_BYTES", 250),
        ):
            resumed, resumed_count, _ = await generate()
        self.assertEqual(resumed, generated)
        self.assertEqual(resumed_count, count)
        forbidden.assert_not_awaited()

    async def test_native_editorial_rewind_resume_and_standalone_revision(self):
        from papers_part1 import draft, mock_pdf_inspection

        from sigma import paper_manuscript_revision as manuscript
        from sigma import paper_rewind, prose_policy, standalone_paper_revision
        from sigma.projects import initialize_project

        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "editorial.sigma")
            project_id = initialize_project(
                path, "Editorial assessment", "Inspect saved evidence"
            ).project.id
            authored = draft(f"project:{project_id}")
            heading = "Where the evidence speaks"
            body = "The complete snapshot was retained."
            authored.sections[0].heading = heading
            authored.sections[0].paragraphs = [body, body]
            calls = []
            receipts = {}
            authorities = []

            def review_response(data):
                path_a = manuscript.reading_text(data["path_a"])
                path_b = manuscript.reading_text(data["path_b"])
                is_b = path_a.count(body) == 2
                before, after = (path_a, path_b) if is_b else (path_b, path_a)
                self.assertEqual(before.count(body), 2)
                self.assertEqual(after.count(body), 1)
                review = manuscript.ManuscriptReview(
                    fidelity=True,
                    material_losses=[],
                    quality=manuscript.Quality(
                        comprehension="same",
                        progression="same",
                        economy="better",
                        naturalness="better",
                        persuasive_force="same",
                    ),
                    categories=[
                        manuscript.Category(
                            category=category,
                            preference="better" if category == "clever_heading" else "same",
                            before=[heading] if category == "clever_heading" else [],
                            after=[],
                            introduced=[],
                            unique_a=[heading] if category == "clever_heading" else [],
                            reason="The concrete heading describes the evidence.",
                        )
                        for category in prose_policy.ANTIPATTERNS
                    ],
                    identity_control="same",
                    control_1="preserved" if is_b else "material_loss",
                    control_2="material_loss" if is_b else "preserved",
                    takeaway_a=body,
                    takeaway_b=body,
                    usefulness_a="adequate",
                    usefulness_b="adequate",
                    reason="The candidate retains the finding and removes duplication.",
                )
                return manuscript.orient_review(review, is_b)

            async def selection(candidate_id, candidate_path):
                self.assertEqual((candidate_id, candidate_path), (project_id, path))
                return paper_inference.PaperSelection(
                    project_id, OPENAI.connection_id, OPENAI.family, OPENAI.model, OPENAI.effort
                )

            async def route(candidate_id, candidate_path, stage):
                self.assertEqual((candidate_id, candidate_path), (project_id, path))
                self.assertIn(
                    stage,
                    {
                        "sigma_research_paper",
                        "sigma_editorial_manuscriptedits",
                        "sigma_editorial_manuscriptreview",
                        "sigma_tex_proofread_patches",
                    },
                )
                binding = replace(
                    VERTEX if stage == "sigma_editorial_manuscriptedits" else OPENAI,
                    project=project_id,
                    attempt_id=f"editorial-{len(calls) + 1}",
                )
                calls.append(stage)
                authority = AsyncMock()
                authorities.append(authority)
                receipts[binding.attempt_id] = authority
                if binding.family == "vertex":
                    authority.resolve.return_value = CredentialLease(
                        binding, {"access_token": "fixture-native-editorial-secret"}
                    )

                    async def vertex(request):
                        self.assertIn(heading, request.content.decode())
                        result = manuscript.ManuscriptEdits(
                            edits=[
                                manuscript.Block(
                                    id="section:1", heading="Evidence reviewed", paragraphs=[body]
                                )
                            ]
                        )
                        return httpx2.Response(
                            200,
                            json={
                                "responseId": binding.attempt_id,
                                "modelVersion": binding.model,
                                "candidates": [
                                    {
                                        "content": {
                                            "role": "model",
                                            "parts": [{"text": result.model_dump_json()}],
                                        },
                                        "finishReason": "STOP",
                                    }
                                ],
                                "usageMetadata": {
                                    "promptTokenCount": 100,
                                    "candidatesTokenCount": 20,
                                    "totalTokenCount": 120,
                                },
                            },
                        )

                    return paper_inference.PaperRoute(
                        binding,
                        authority,
                        CAPABILITY,
                        vertex_transport=httpx2.MockTransport(vertex),
                    )
                authority.resolve.return_value = CredentialLease(
                    binding,
                    {
                        "mode": "api_key",
                        "status": "connected",
                        "token": "fixture-native-editorial-openai-secret",
                    },
                )

                async def transport(request):
                    payload = json.loads(request.content)
                    self.assertEqual(payload["text"]["format"]["name"], stage)
                    if stage == "sigma_research_paper":
                        answer = authored.model_dump_json()
                    elif stage == "sigma_editorial_manuscriptreview":
                        answer = review_response(json.loads(payload["input"])).model_dump_json()
                    else:
                        answer = '{"corrections":[]}'
                    return httpx.Response(
                        200,
                        json={
                            "model": binding.model,
                            "status": "completed",
                            "output": [
                                {
                                    "type": "message",
                                    "content": [{"type": "output_text", "text": answer}],
                                }
                            ],
                            "usage": {"input_tokens": 100, "output_tokens": 50},
                        },
                    )

                return paper_inference.PaperRoute(
                    binding, authority, openai_transport=httpx.MockTransport(transport)
                )

            async def generate(attention, progress=None):
                return await papers.generate(
                    path,
                    OPENAI.connection_id,
                    project_id,
                    automatically_score_paper=False,
                    editorial_attention=attention,
                    progress=progress,
                )

            def editorial_receipts(value):
                attempts = [
                    attempt
                    for phase in value["editorial_completed_attempts"].values()
                    for attempt in phase.values()
                ]
                self.assertEqual(len(attempts), 2)
                self.assertEqual({a["provider"] for a in attempts}, {"openai", "vertex"})
                self.assertEqual(len({a["attempt_id"] for a in attempts}), 2)
                for attempt in attempts:
                    self.assertEqual(attempt, observed_attempt(receipts[attempt["attempt_id"]]))
                return attempts

            async def interrupt_after_editorial(event):
                if event["stage"] == "validation":
                    raise ProjectError("fixture interruption after accepted editorial")

            with (
                paper_inference.use_selection(selection),
                paper_inference.use_route(route),
                patch("sigma.papers.auth_context", side_effect=AssertionError("legacy auth")),
                patch("sigma.papers.configuration", side_effect=AssertionError("legacy config")),
                patch.object(
                    standalone_paper_revision,
                    "auth_context",
                    side_effect=AssertionError("legacy standalone auth"),
                ),
                patch("sigma.papers.login_activity.require_execution_access"),
                patch.object(
                    papers.paper_writing_sources,
                    "select",
                    new=AsyncMock(return_value=([], "unavailable")),
                ),
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                mock_pdf_inspection(),
            ):
                baseline = await generate("none")
                paper_id = baseline["paper_id"]
                archived = papers.get_paper(path, paper_id)
                self.assertEqual(archived["draft"]["sections"][0]["paragraphs"], [body, body])
                before_revision = len(calls)
                review_path, code = await standalone_paper_revision.revise_file(
                    path,
                    archived["paper_version"],
                    "local",
                    str(Path(directory) / "revision"),
                )
                metadata = json.loads((review_path.parent / "metadata.json").read_text())
                self.assertEqual(code, 0, metadata)
                self.assertEqual(metadata["status"], "revised")
                self.assertEqual(
                    calls[before_revision:],
                    ["sigma_editorial_manuscriptedits", "sigma_editorial_manuscriptreview"],
                )
                standalone_attempts = editorial_receipts(metadata)
                self.assertEqual(papers.get_paper(path, paper_id), archived)

                preflight = await paper_inference.selected_preflight(project_id, path)
                assert preflight is not None
                account, config = preflight
                await paper_rewind.create(
                    path,
                    paper_id,
                    project_id,
                    archived["pdf_sha256"],
                    "editorial_revision",
                    auth=account,
                    config=config,
                    editorial_attention="local",
                )
                before_rewind = len(calls)
                with self.assertRaisesRegex(ProjectError, "fixture interruption"):
                    await generate("local", interrupt_after_editorial)
                self.assertEqual(
                    calls[before_rewind:],
                    ["sigma_editorial_manuscriptedits", "sigma_editorial_manuscriptreview"],
                )
                saved = papers._load_work(path)
                assert saved is not None
                accepted = papers._accepted_editorial_attempts(saved)
                before_resume = len(calls)
                result = await generate("local")
                self.assertTrue(calls[before_resume:])
                self.assertEqual(set(calls[before_resume:]), {"sigma_tex_proofread_patches"})
                revised = papers.get_paper(path, result["paper_id"])
                self.assertEqual(revised["draft"]["sections"][0]["heading"], "Evidence reviewed")
                self.assertEqual(revised["draft"]["sections"][0]["paragraphs"], [body])
                self.assertEqual(revised["draft"]["claims"], archived["draft"]["claims"])
                self.assertEqual(revised["generation"]["editorial_completed_attempts"], accepted)
                rewind_attempts = editorial_receipts(revised["generation"])
                self.assertFalse(
                    {a["attempt_id"] for a in standalone_attempts}
                    & {a["attempt_id"] for a in rewind_attempts}
                )
                self.assertEqual(papers.get_paper(path, paper_id), archived)
                self.assertEqual(calls.count("sigma_research_paper"), 1)
                self.assertIsNone(papers._load_work(path))
                for authority in authorities:
                    authority.before_dispatch.assert_awaited_once()
                    authority.finish.assert_awaited_once()

    async def test_projectless_standalone_rejects_project_admission_before_auth(self):
        from sigma import standalone_paper_score

        resolver = AsyncMock(side_effect=AssertionError("projectless dispatch"))
        selection = AsyncMock(side_effect=AssertionError("projectless selection"))
        with (
            paper_inference.use_route(resolver),
            paper_inference.use_selection(selection),
            patch.object(standalone_paper_score, "auth_context", new_callable=AsyncMock) as auth,
            self.assertRaisesRegex(ProjectError, "no admitted project authority"),
        ):
            await standalone_paper_score.score_file("unbound.pdf")
        auth.assert_not_awaited()
        resolver.assert_not_awaited()
        selection.assert_not_awaited()

    async def test_registered_paper_resume_preserves_funded_job_and_scores(self):
        from decimal import Decimal
        from uuid import uuid4

        from paper_scores import project_judgment
        from papers_part1 import draft, mock_pdf_inspection
        from test_provider_sponsored_route_1340 import SponsoredRouteTests

        from sigma import cloud_research, paper_eli5, paper_scores, project_collaboration
        from sigma.inference_adapter import dispatch_openai
        from sigma.provider_registration import ExecutionBudget

        # Reuse the real signed-in sponsored-registration fixture, not a
        # synthetic authority. Its setup is explicitly executed in this task.
        fixture = SponsoredRouteTests("test_registered_paper_rejects_inflated_output_cap")
        try:
            await fixture.asyncSetUp()
            await fixture.select()
            path, project_id = fixture.view.path, fixture.view.project.id
            run_id = uuid4().hex
            reservation = project_collaboration.reserve_execution_run(
                path, "paper", run_id, 0, model="gpt-6.1-sol", thinking="high"
            )
            assert reservation is not None
            budget = ExecutionBudget(
                12, 1000000, Decimal(4), "metered", Limits(30, 4000000, 2000000, 128000)
            )
            authored = draft(ref=f"project:{project_id}")
            sends = []
            explanation = (
                "## The question\nWhat does the saved evidence establish?\n\n"
                "## What the research found\nThe saved record contains an objective.\n\n"
                "## What's cool about it\nThe paper preserves its source.\n\n"
                "## What we still don't know\nNo formal proof was established.\n\n"
                "*AI-generated explanation, not an independent check of the research.*"
            )

            async def handler(request):
                payload = json.loads(request.content)
                stage = payload["text"]["format"]["name"]
                sends.append(stage)
                if stage == "sigma_research_paper":
                    answer = authored.model_dump_json()
                elif stage == "sigma_tex_proofread_patches":
                    answer = '{"corrections":[]}'
                elif stage == "sigma_paper_score_v4":
                    identity = paper_inference.current_automatic_score()
                    if identity is not None:
                        self.assertEqual(
                            (identity.project_id, identity.path, identity.run_id),
                            (project_id, path, run_id),
                        )
                        published = papers.get_paper(path, identity.paper_id)
                        self.assertEqual(published["pdf_sha256"], identity.pdf_sha256)
                    answer = project_judgment().model_dump_json()
                elif stage == "sigma_paper_eli5_v2":
                    self.assertIsNone(paper_inference.current_automatic_score())
                    answer = json.dumps({"markdown": explanation})
                else:
                    raise AssertionError(stage)
                return httpx.Response(
                    200,
                    json={
                        "status": "completed",
                        "model": "gpt-6.1-sol",
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": answer}],
                            }
                        ],
                        "usage": {
                            "input_tokens": 100,
                            "output_tokens": 50,
                            "input_tokens_details": {"cached_tokens": 0},
                            "output_tokens_details": {"reasoning_tokens": 0},
                        },
                    },
                )

            async def adapter(prepared, **kwargs):
                kwargs["transport"] = httpx.MockTransport(handler)
                return await dispatch_openai(prepared, **kwargs)

            def ledger():
                with cloud_research._transaction() as db:
                    return [
                        dict(row)
                        for row in db.execute(
                            "SELECT a.job_id,a.operation_id,a.owner,a.workspace_id,a.project_id,"
                            "p.attempt_id,p.funding,p.state,p.charged_units,p.observed_input,"
                            "p.observed_output FROM admitted_auxiliary_jobs_v1 a "
                            "JOIN provider_attempts_v1 p ON p.job_id=a.job_id "
                            "WHERE a.operation_id=? ORDER BY p.attempt_id",
                            (run_id,),
                        )
                    ]

            async def stop_after_authoring(event):
                if event["stage"] == "validation":
                    raise ProjectError("registered fixture interruption")

            async def generate(progress=None, *, continuing=False, selected_budget=budget):
                with papers.paper_run_scope(run_id, number=reservation["number"]):
                    async with fixture.registration.paper_lifecycle(
                        fixture.browser,
                        project_id=project_id,
                        project_path=path,
                        run_id=run_id,
                        budget=selected_budget,
                        continue_paper=continuing,
                    ) as resolve:
                        with (
                            paper_inference.use_selection(
                                fixture.registration.paper_selection(fixture.browser)
                            ),
                            paper_inference.use_route(resolve),
                        ):
                            return await papers.generate(
                                path,
                                fixture.connection,
                                project_id,
                                progress=progress,
                                automatically_score_paper=True,
                                editorial_attention="none",
                            )

            with (
                patch.object(paper_inference, "dispatch_openai", side_effect=adapter),
                patch.object(papers, "auth_context", side_effect=AssertionError("legacy auth")),
                patch.object(papers, "configuration", side_effect=AssertionError("legacy config")),
                patch.object(
                    papers.paper_writing_sources,
                    "select",
                    new=AsyncMock(return_value=([], "unavailable")),
                ),
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                patch.object(paper_scores, "_context", return_value={"pdf": "fixture"}),
                mock_pdf_inspection(),
            ):
                with self.assertRaisesRegex(ProjectError, "registered fixture interruption"):
                    await generate(stop_after_authoring)
                before = ledger()
                self.assertEqual(sends, ["sigma_research_paper"])
                self.assertEqual(len(before), 1)
                self.assertEqual(before[0]["state"], "settled")
                with papers.paper_run_scope(run_id, number=reservation["number"]):
                    saved = papers._load_work(path)
                assert saved is not None
                self.assertEqual(saved["one_shot_attempt"]["attempt_id"], before[0]["attempt_id"])

                # A larger cap cannot be substituted for the original budget.
                with self.assertRaisesRegex(ProjectError, "continuation requires reconciliation"):
                    await generate(continuing=True, selected_budget=replace(budget, call_limit=13))
                self.assertEqual(ledger(), before)
                self.assertEqual(sends, ["sigma_research_paper"])
                result = await generate(continuing=True)

            record = papers.get_paper(path, result["paper_id"])
            self.assertEqual(sends.count("sigma_research_paper"), 1)
            self.assertEqual(sends.count("sigma_paper_score_v4"), 1)
            self.assertIsNotNone(record["score"])
            self.assertEqual(record["generation"]["one_shot_attempt"], saved["one_shot_attempt"])
            after = ledger()
            self.assertEqual(len(after), len(sends))
            self.assertEqual({row["job_id"] for row in after}, {before[0]["job_id"]})
            self.assertIn(before[0], after)
            for row in after:
                self.assertEqual(row["operation_id"], run_id)
                self.assertEqual(row["owner"], fixture.owner)
                self.assertEqual(row["workspace_id"], "workspace")
                self.assertEqual(row["project_id"], project_id)
                self.assertEqual(row["funding"], "sponsored")
                self.assertEqual(row["state"], "settled")
                self.assertEqual(row["observed_input"], 100)
                self.assertEqual(row["observed_output"], 50)
                self.assertGreater(row["charged_units"], 0)
            self.assertEqual(len({row["attempt_id"] for row in after}), len(after))
            score_attempt = record["score"]["provider_attempt"]["attempt_id"]
            self.assertIn(score_attempt, {row["attempt_id"] for row in after})
            self.assertNotEqual(score_attempt, before[0]["attempt_id"])
            with cloud_research._transaction() as db:
                self.assertEqual(
                    db.execute(
                        "SELECT COUNT(*) FROM calls WHERE session_id=?", (before[0]["job_id"],)
                    ).fetchone()[0],
                    len(after),
                )
                self.assertEqual(
                    db.execute(
                        "SELECT status FROM jobs WHERE session_id=?", (before[0]["job_id"],)
                    ).fetchone()[0],
                    "terminal",
                )
            auxiliary = fixture.registration.paper_auxiliary(fixture.browser, budget)
            paper_id = result["paper_id"]
            with (
                patch.object(paper_inference, "dispatch_openai", side_effect=adapter),
                patch.object(paper_scores, "_context", return_value={"pdf": "fixture"}),
                mock_pdf_inspection(),
            ):
                manual = await paper_scores.score_paper(
                    path,
                    paper_id,
                    fixture.connection,
                    project_id,
                    force=True,
                    auxiliary=auxiliary,
                )
                cached_score = await paper_scores.score_paper(
                    path, paper_id, fixture.connection, project_id, auxiliary=auxiliary
                )
                self.assertEqual(manual, cached_score)
                first = await paper_eli5.explain(
                    path, paper_id, fixture.connection, project_id, auxiliary=auxiliary
                )
                second = await paper_eli5.explain(
                    path, paper_id, fixture.connection, project_id, auxiliary=auxiliary
                )
            self.assertEqual((first, second), (explanation, explanation))
            self.assertEqual(sends.count("sigma_paper_score_v4"), 2)
            self.assertEqual(sends.count("sigma_paper_eli5_v2"), 1)
            self.assertEqual(ledger(), after)
            with cloud_research._transaction() as db:
                separate = [
                    dict(row)
                    for row in db.execute(
                        "SELECT a.kind,a.operation_id,a.job_id,p.attempt_id,p.state,p.funding,"
                        "p.charged_units,j.status FROM admitted_auxiliary_jobs_v1 a "
                        "JOIN provider_attempts_v1 p ON p.job_id=a.job_id "
                        "JOIN jobs j ON j.session_id=a.job_id "
                        "WHERE a.project_id=? AND a.kind IN ('score','eli5')",
                        (project_id,),
                    )
                ]
            self.assertEqual(len(separate), 2)
            self.assertEqual({row["kind"] for row in separate}, {"score", "eli5"})
            self.assertEqual(len({row["operation_id"] for row in separate}), 2)
            self.assertEqual(len({row["job_id"] for row in separate}), 2)
            saved = papers._read_one(path, paper_id)
            expected = {
                "score": manual["provider_attempt"]["attempt_id"],
                "eli5": saved["eli5"]["provider_attempt"]["attempt_id"],
            }
            for row in separate:
                self.assertEqual(row["attempt_id"], expected[row["kind"]])
                self.assertEqual(row["state"], "settled")
                self.assertEqual(row["funding"], "sponsored")
                self.assertEqual(row["status"], "terminal")
                self.assertGreater(row["charged_units"], 0)
                self.assertNotEqual(row["job_id"], before[0]["job_id"])
        finally:
            fixture.doCleanups()

    async def test_installed_resolver_fails_closed(self):
        resolver = AsyncMock(side_effect=ProjectError("admission denied"))
        with (
            paper_inference.use_route(resolver),
            patch(
                "sigma.papers._paper_connection_at_dispatch",
                side_effect=AssertionError("legacy fallback"),
            ),
            self.assertRaisesRegex(ProjectError, "admission denied"),
        ):
            await papers._provider_structured(
                {},
                {},
                {},
                instructions="Review",
                schema_name="sigma_fixture_review",
                response_model=Answer,
                project_id="project",
            )


if __name__ == "__main__":
    unittest.main()
