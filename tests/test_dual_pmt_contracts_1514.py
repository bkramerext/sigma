"""Integrated settings and typed attempt-binding contracts for dual PMT.

The snapshot is synthetic: exercise real SQLite CAS and read_selection with
no credentials, external service or provider request. Physical dispatch,
settlement and domain-specific freshness require separate acceptance.
"""

import hashlib
import hmac
import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from sigma import api, cloud_auth, personal_browser
from sigma.inference_adapter import (
    AttemptReceipt,
    InferenceObservation,
    Limits,
    openai_usage,
    prepare_openai,
)
from sigma.projects import ProjectError
from sigma.provider_accounting import Tariff
from sigma.provider_catalog_cache import CatalogCache
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_personal_evidence import (
    PersonalBoundObservation,
    SignedPersonalObservation,
    VerifiedPersonalBoundSource,
)
from sigma.provider_pmt import PMT, format_pmt, pmt_for_binding, role_slot
from sigma.provider_pricing import reviewed_openai_bounds
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_resolver import AttemptRequest, RouteResolver, binding_for
from sigma.provider_router import ProviderSnapshot, VerifiedSession, read_selection
from sigma.provider_routing import CatalogScope, ConnectionOption, ModelEvidence, ReviewedCapability
from sigma.provider_settings import PMTSlot, ProviderSettings
from sigma.text_views import _matches_conversion_preferences


class DualPMTContracts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = ProviderSettings(Path(temporary.name) / "settings.sqlite", explicit_only=True)
        self.browser = BrowserAuthority("owner", "generation", "synthetic-proof")
        self.session = VerifiedSession(self.browser.owner, self.browser.generation)
        self.store.initialize(self.browser.owner)
        self.cache = CatalogCache()
        self.connection = "sponsored"
        self.scope = CatalogScope(
            "owner", self.connection, "openai", "principal", None, None, "auth", "capability"
        )
        self.vertex_scope = CatalogScope(
            "owner",
            "vertex",
            "vertex",
            "google-principal",
            "billing",
            "global",
            "auth",
            "capability",
        )
        self.options = (
            ConnectionOption("owner", self.connection, "chatgpt_sponsored", "available", True),
            ConnectionOption("owner", "vertex", "gemini", "available", True),
        )
        self.models = {
            self.connection: tuple(
                self.row(self.scope, model)
                for model in ("gpt-6.1-sol", "gpt-6-luna", "gpt-6-astra")
            ),
            "vertex": tuple(
                self.row(self.vertex_scope, model)
                for model in ("gemini-4-neon", "gemini-3.5-flash")
            ),
        }
        self.select("primary", self.connection)
        self.preference("primary", self.connection, "gpt-6.1-sol", "high")

    @staticmethod
    def row(scope, model):
        return (
            ReviewedCapability(model, model, (("medium", "Medium"), ("high", "High")), True, True),
            ModelEvidence(scope, model, True, True, "available"),
        )

    def select(self, slot, connection, *, enabled=True):
        receipt = self.store.mutate(
            self.browser.owner,
            self.browser.generation,
            uuid4().hex,
            action="select",
            expected_revision=self.store.selection(self.browser.owner, slot=slot).revision,
            connection_id=connection,
            verified_connections={option.connection_id: option.kind for option in self.options},
            slot=slot,
            model_selection_enabled=enabled,
        )
        self.assertEqual(receipt["status"], "applied", receipt)

    def preference(self, slot, connection, model, effort):
        scope = self.scope if connection == self.connection else self.vertex_scope
        capability, evidence = next(
            item for item in self.models[connection] if item[0].model_id == model
        )
        receipt = self.store.mutate(
            self.browser.owner,
            self.browser.generation,
            uuid4().hex,
            action="preference",
            expected_revision=self.store.preference(
                self.browser.owner, connection, slot=slot
            ).revision,
            connection_id=connection,
            verified_connections={option.connection_id: option.kind for option in self.options},
            model_id=model,
            thinking_id=effort,
            current_scope=scope,
            capability=capability,
            evidence=evidence,
            slot=slot,
        )
        self.assertEqual(receipt["status"], "applied", receipt)

    @asynccontextmanager
    async def snapshot(self, session, connection):
        self.assertEqual(session, self.session)
        scope = (
            None
            if connection is None
            else self.scope
            if connection == self.connection
            else self.vertex_scope
        )

        async def load():
            assert connection is not None
            return self.models[connection]

        rows = await self.cache.get(scope, load) if scope is not None else ()

        def catalog_current():
            return scope is not None and self.cache.is_current(scope, rows)

        yield ProviderSnapshot(
            owner=self.browser.owner,
            session_generation=self.browser.generation,
            options=self.options,
            sponsor_eligible=True,
            force_sponsored=False,
            legacy_explicit_kind=None,
            scope=scope,
            models=rows,
            catalog_current=catalog_current if scope is not None else None,
            transport_mode=(
                None
                if connection is None
                else ("chatgpt" if self.options[0].kind == "chatgpt" else "api_key")
                if connection == self.connection
                else "gemini"
            ),
        )

    async def resolve(self, *, slot: PMTSlot = "primary", task=None):
        return await read_selection(self.store, self.snapshot, self.session, slot=slot, task=task)

    def binding(self, selected, *, slot: PMTSlot = "primary", task=None):
        request = AttemptRequest(
            "project",
            "project.sigma",
            "job",
            "operation",
            4,
            100_000,
            Decimal(5),
            "all_provider",
            attempt_id=uuid4().hex,
            slot=slot,
            task=task,
        )
        return binding_for(self.browser, selected, request)

    async def test_derived_binding_uses_actual_model_but_cas_uses_saved_pair(self):
        primary = await self.resolve()
        derived = await self.resolve(task="paper_eli5")
        self.assertEqual(primary.pmt, PMT("openai", "gpt-6.1-sol", "high", True))
        self.assertEqual(derived.pmt, PMT("openai", "gpt-6-luna", "medium", True))
        self.assertEqual(derived.preference_pair, ("gpt-6.1-sol", "high"))
        self.assertEqual(derived.scope, primary.scope)
        self.assertEqual(derived.connection_id, primary.connection_id)
        self.assertEqual(derived.selection_revision, primary.selection_revision)
        self.assertEqual(derived.preference_revision, primary.preference_revision)
        with derived.dispatch_fence(self.store, self.browser.owner):
            physical = self.binding(derived, task="paper_eli5")
        self.assertEqual(physical.funding, "sponsored")
        self.assertEqual(physical.connection_id, primary.connection_id)
        self.assertEqual(physical.authorization_generation, primary.scope.authorization_generation)
        self.assertEqual(format_pmt(pmt_for_binding(physical)), "ChatGPT:Luna:Medium")
        self.preference("primary", self.connection, "gpt-6-astra", "high")
        with self.assertRaises(ValueError), derived.dispatch_fence(self.store, self.browser.owner):
            self.fail("stale saved preference admitted a derived attempt")
        self.assertEqual(format_pmt(pmt_for_binding(physical)), "ChatGPT:Luna:Medium")
        self.assertEqual((await self.resolve(task="paper_eli5")).model, "gpt-6.1-sol")

    async def test_secondary_absence_guard_and_explicit_unavailable(self):
        fallback = await self.resolve(slot=role_slot("skeptic"))
        self.assertTrue(fallback.require_secondary_absent)
        self.assertEqual(fallback.slot, "primary")
        self.assertEqual(fallback.requested_slot, "secondary")
        with fallback.dispatch_fence(self.store, self.browser.owner):
            pass
        self.select("secondary", "vertex")
        self.preference("secondary", "vertex", "gemini-4-neon", "high")
        with self.assertRaises(ValueError), fallback.dispatch_fence(self.store, self.browser.owner):
            self.fail("stale absent-secondary fallback admitted an attempt")
        secondary = await self.resolve(slot=role_slot("supervisor"))
        self.assertEqual(secondary.slot, "secondary")
        self.assertFalse(secondary.require_secondary_absent)
        physical = self.binding(secondary, slot="secondary")
        self.assertEqual(physical.funding, "google_project")
        self.assertEqual(physical.billing_project, "billing")
        self.assertEqual(format_pmt(pmt_for_binding(physical)), "Gemini:Neon:High")
        self.options = (
            self.options[0],
            replace(self.options[1], health="unavailable"),
        )
        with self.assertRaises(ValueError):
            await self.resolve(slot="secondary")
        self.assertEqual((await self.resolve()).connection_id, self.connection)

    async def test_same_connection_independent_slots_and_master(self):
        self.select("secondary", self.connection)
        self.preference("secondary", self.connection, "gpt-6-astra", "medium")
        primary = await self.resolve()
        secondary = await self.resolve(slot="secondary")
        self.assertEqual(primary.connection_id, secondary.connection_id)
        self.assertEqual(primary.pmt, PMT("openai", "gpt-6.1-sol", "high", True))
        self.assertEqual(secondary.pmt, PMT("openai", "gpt-6-astra", "medium", True))
        with secondary.dispatch_fence(self.store, self.browser.owner):
            pass
        self.select("primary", None, enabled=False)
        for slot in ("primary", "secondary"):
            with self.assertRaises(ValueError):
                await self.resolve(slot=slot)
        for selected in (primary, secondary):
            with (
                self.assertRaises(ValueError),
                selected.dispatch_fence(self.store, self.browser.owner),
            ):
                self.fail("browse-only setting admitted an attempt")

    async def test_effective_wire_tariff_and_representation_contract(self):
        derived = await self.resolve(task="text_conversion")
        physical = self.binding(derived, task="text_conversion")
        limits = Limits(30, 100_000, 100_000, 4000)
        payload = {
            "model": physical.model,
            "reasoning": {"effort": physical.effort},
            "input": "Convert the authored paragraph to Markdown.",
            "max_output_tokens": 4000,
            "store": False,
        }
        wire = prepare_openai(physical, payload, limits).admission
        self.assertEqual(json.loads(wire.body), payload)
        self.assertEqual(wire.body_sha256, hashlib.sha256(wire.body).hexdigest())
        self.assertEqual(wire.binding.model, "gpt-6-luna")
        self.assertEqual(wire.binding.effort, "medium")
        tariff = reviewed_openai_bounds(wire).tariff
        assert isinstance(tariff, Tariff)
        self.assertEqual(tariff.output_rate, Decimal("0.5"))
        with self.assertRaises(ProjectError):
            prepare_openai(physical, {**payload, "model": "gpt-6.1-sol"}, limits)
        with self.assertRaises(ProjectError):
            prepare_openai(physical, {**payload, "reasoning": {"effort": "high"}}, limits)
        # Synthetic terminal observation: exercise immutable metadata and
        # the actual usage parser, not a provider dispatch or ledger settlement.
        usage = openai_usage(
            {
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 40,
                    "input_tokens_details": {"cached_tokens": 20},
                    "output_tokens_details": {"reasoning_tokens": 10},
                }
            }
        )
        observation = InferenceObservation(
            physical,
            uuid4().hex,
            wire.body_sha256,
            wire.body_bytes,
            AttemptReceipt("terminal", usage, 200),
            None,
            None,
        )
        self.assertEqual(observation.binding.funding, "sponsored")
        self.assertEqual(observation.receipt.usage.output_tokens, 40)
        actual = pmt_for_binding(observation.binding)
        version = {
            "provenance": {
                "provider": actual.provider,
                "model": actual.model,
                "reasoning_effort": actual.thinking,
            }
        }
        self.assertTrue(
            _matches_conversion_preferences(
                version,
                {
                    "provider": actual.provider,
                    "ai_model": actual.model,
                    "reasoning_effort": actual.thinking,
                },
            )
        )
        configured = (await self.resolve()).pmt
        self.assertFalse(
            _matches_conversion_preferences(
                version,
                {
                    "provider": configured.provider,
                    "ai_model": configured.model,
                    "reasoning_effort": configured.thinking,
                },
            )
        )
        self.preference("primary", self.connection, "gpt-6-astra", "high")
        self.assertEqual(format_pmt(pmt_for_binding(observation.binding)), "ChatGPT:Luna:Medium")

    async def test_paper_auxiliary_preflight_uses_effective_task_not_scoring(self):
        async def selection(project_id, path, *, task=None):
            self.assertEqual((project_id, path), ("project", "project.sigma"))
            return await self.resolve(task=task)

        resolver = Mock()
        resolver.selection = AsyncMock(side_effect=selection)
        registration = Mock()

        async def research_selection(browser, project_id, path, **kwargs):
            return await resolver.selection(project_id, path, **kwargs)

        registration.research_selection = research_selection
        registration._resolver.return_value = resolver
        registration.paper_selection.side_effect = lambda browser, **kwargs: (
            ProviderRegistration.paper_selection(registration, browser, **kwargs)
        )
        budget = ExecutionBudget(
            1, 100_000, Decimal(5), "all_provider", Limits(30, 100_000, 100_000, 4000)
        )
        for task in ("paper_eli5", "paper_preview_markdown", None):
            admitted = ProviderRegistration.paper_auxiliary(
                registration, self.browser, budget, task=task
            )
            _, config = await admitted.preflight("project", "project.sigma", self.connection)
            self.assertEqual(
                (config["model"], config["reasoning_effort"]),
                ("gpt-6-luna", "medium") if task else ("gpt-6.1-sol", "high"),
            )
            selection_result = await api._registered_research_selection(
                registration, self.browser, "project", "project.sigma", task=task
            )
            self.assertEqual(selection_result.model, config["model"])
            self.assertEqual(selection_result.effort, config["reasoning_effort"])

        self.assertFalse(
            _matches_conversion_preferences(
                {
                    "provenance": {
                        "provider": "openai",
                        "model": "gpt-6-luna",
                        "reasoning_effort": "medium",
                    }
                },
                {},
            )
        )

    async def test_personal_auxiliary_requires_original_and_candidate_project_grants(self):
        self.connection = "personal"
        self.scope = replace(
            self.scope,
            connection_id=self.connection,
            inference_principal="cloud_personal_chatgpt:fixture",
            capability_revision="openai-reviewed-2026-10-23",
        )
        self.options = (
            ConnectionOption("owner", self.connection, "chatgpt", "available", True),
            self.options[1],
        )
        self.models[self.connection] = tuple(
            self.row(self.scope, model) for model in ("gpt-6-astra", "gpt-6.1-sol", "gpt-6-luna")
        )
        self.select("primary", self.connection)
        self.preference("primary", self.connection, "gpt-6-astra", "high")

        key = b"synthetic-test-key-not-a-real-secret"
        signed = []
        for project, model, effort in (
            ("project-a", "gpt-6-astra", "high"),
            ("project-a", "gpt-6-luna", "medium"),
            ("project-b", "gpt-6.1-sol", "medium"),
            ("project-c", "gpt-6-astra", "high"),
        ):
            observation = PersonalBoundObservation(
                self.scope.owner,
                project,
                self.scope.connection_id,
                self.scope.inference_principal,
                self.scope.authorization_generation,
                model,
                effort,
                4000,
                100,
                200,
                uuid4().hex,
                "bounded_direct_subscription_generation",
            )
            signed.append(
                SignedPersonalObservation(
                    observation, hmac.new(key, observation.canonical(), hashlib.sha256).hexdigest()
                )
            )
        source = VerifiedPersonalBoundSource(
            verifier_key=key, observations=tuple(signed), clock=lambda: 150
        )
        resolver = RouteResolver(
            self.browser, self.store, self.snapshot, Mock(), personal_source=source
        )
        derived = await resolver._selection_for_scope("project-a", task="paper_eli5")
        self.assertEqual(derived.pmt, PMT("openai", "gpt-6-luna", "medium"))
        self.assertEqual(derived.preference_pair, ("gpt-6-astra", "high"))
        retained = await resolver._selection_for_scope("project-c", task="paper_eli5")
        self.assertEqual(retained.pmt, PMT("openai", "gpt-6-astra", "high"))
        with self.assertRaises(ProjectError):
            await resolver._selection_for_scope("project-b", task="paper_eli5")
        substantive = await resolver._selection_for_scope("project-a")
        self.assertEqual(substantive.pmt, PMT("openai", "gpt-6-astra", "high"))

    async def test_managed_native_personal_auxiliary_does_not_require_registered_bound(self):
        self.connection = "personal"
        self.scope = replace(
            self.scope,
            connection_id=self.connection,
            inference_principal="cloud_personal_chatgpt:fixture",
            capability_revision="openai-reviewed-2026-10-23",
        )
        self.options = (
            ConnectionOption("owner", self.connection, "chatgpt", "available", True),
            self.options[1],
        )
        self.models[self.connection] = tuple(
            self.row(self.scope, model) for model in ("gpt-6.1-sol", "gpt-6-luna")
        )
        self.select("primary", self.connection)
        self.preference("primary", self.connection, "gpt-6.1-sol", "high")
        with tempfile.TemporaryDirectory() as directory:
            registration = ProviderRegistration(
                Path(directory), bounded_vertex_admission=True, managed_local_candidate=True
            )
            registration.store = self.store
            request = Mock()
            request.app.state.local_provider_connector = True
            view = Mock(path="project.sigma")
            view.project.id = "project"
            cases: tuple[
                tuple[Literal["eli5", "preview", "text_conversion", "score"], str | None], ...
            ] = (
                ("eli5", "paper_eli5"),
                ("preview", "paper_preview_markdown"),
                ("text_conversion", "text_conversion"),
                ("score", None),
            )
            with (
                patch.object(registration, "_managed_snapshot_fence", return_value=self.snapshot),
                patch.object(cloud_auth, "config", return_value=Mock(local=True)),
                patch.object(personal_browser, "enabled", return_value=False),
                patch.object(api, "inspect_project", return_value=view),
            ):
                for kind, task in cases:
                    with self.subTest(kind=kind):
                        native = await api._managed_native_project_authority(
                            request,
                            (registration, self.browser),
                            path="project.sigma",
                            project_id="project",
                            expected_binding=self.connection,
                            kind=kind,
                            run_id="operation",
                        )
                        assert native is not None
                        selected = native.selected
                        self.assertEqual(selected.task, task)
                        expected = (
                            PMT("openai", "gpt-6-luna", "medium")
                            if task
                            else PMT("openai", "gpt-6.1-sol", "high")
                        )
                        self.assertEqual(selected.pmt, expected)
                        self.assertEqual(selected.preference_pair, ("gpt-6.1-sol", "high"))
                        self.assertEqual(selected.scope, self.scope)
                        self.assertEqual(selected.connection_id, self.connection)
                        self.assertEqual(
                            registration.managed_launch_route(selected), "native_personal"
                        )
                        with selected.dispatch_fence(self.store, self.browser.owner):
                            pass
                request.app.state.managed_legacy_project_claim.assert_not_called()
        resolver = RouteResolver(self.browser, self.store, self.snapshot, Mock())
        with self.assertRaises(ProjectError):
            await resolver._selection_for_scope("project-a", task="paper_eli5")

    async def test_registered_personal_auxiliary_requires_original_project_grant(self):
        self.connection = "personal"
        self.scope = replace(
            self.scope,
            connection_id=self.connection,
            inference_principal="cloud_personal_chatgpt:fixture",
            capability_revision="openai-reviewed-2026-10-23",
        )
        self.options = (
            ConnectionOption("owner", self.connection, "chatgpt", "available", True),
            self.options[1],
        )
        self.models[self.connection] = tuple(
            self.row(self.scope, model) for model in ("gpt-6-astra", "gpt-6.1-sol", "gpt-6-luna")
        )
        self.select("primary", self.connection)
        self.preference("primary", self.connection, "gpt-6-astra", "high")

        key = b"synthetic-test-key-not-a-real-secret"
        signed = []
        for project, model, effort in (
            ("project-a", "gpt-6-astra", "high"),
            ("project-a", "gpt-6-luna", "medium"),
            ("project-b", "gpt-6.1-sol", "medium"),
            ("project-c", "gpt-6-astra", "high"),
        ):
            observation = PersonalBoundObservation(
                self.scope.owner,
                project,
                self.scope.connection_id,
                self.scope.inference_principal,
                self.scope.authorization_generation,
                model,
                effort,
                4000,
                100,
                200,
                uuid4().hex,
                "bounded_direct_subscription_generation",
            )
            signed.append(
                SignedPersonalObservation(
                    observation,
                    hmac.new(key, observation.canonical(), hashlib.sha256).hexdigest(),
                )
            )
        source = VerifiedPersonalBoundSource(
            verifier_key=key, observations=tuple(signed), clock=lambda: 150
        )
        resolver = RouteResolver(
            self.browser, self.store, self.snapshot, Mock(), personal_source=source
        )
        derived = await resolver._selection_for_scope("project-a", task="paper_eli5")
        self.assertEqual(derived.pmt, PMT("openai", "gpt-6-luna", "medium"))
        self.assertEqual(derived.preference_pair, ("gpt-6-astra", "high"))
        retained = await resolver._selection_for_scope("project-c", task="paper_eli5")
        self.assertEqual(retained.pmt, PMT("openai", "gpt-6-astra", "high"))
        # This project is granted the cheaper candidate but not the saved pair:
        # the resolver must reject before derivation rather than treating the
        # candidate grant as permission to substitute the Primary preference.
        with self.assertRaises(ProjectError):
            await resolver._selection_for_scope("project-b", task="paper_eli5")
        substantive = await resolver._selection_for_scope("project-a")
        self.assertEqual(substantive.pmt, PMT("openai", "gpt-6-astra", "high"))
