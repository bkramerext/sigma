"""Exercise mixed physical claims against the real offline SQLite ledger."""

import asyncio
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from sigma import cloud_research, cloud_workspaces
from sigma.inference_adapter import (
    AttemptReceipt,
    InferenceBinding,
    Limits,
    UsageObservation,
    admit_wire,
    prepare_openai,
)
from sigma.projects import ProjectError
from sigma.provider_accounting import Tariff
from sigma.provider_admission import (
    AdmissionPolicy,
    FencedQuota,
    _freeze_input_cap,
    _schema,
    finish_intent,
    reserve_intent,
)
from sigma.provider_job_lifecycle import FundedResearchJobs
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_native_session_allowance import NativeSessionAllowanceAuthority
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_research_auxiliary import ResearchAuxiliaryIntent
from sigma.provider_research_auxiliary import _schema as auxiliary_schema
from sigma.provider_resolver import AdmittedRoute, AttemptRequest, RouteResolver, binding_for
from sigma.provider_router import SelectedProvider
from sigma.provider_routing import CatalogScope
from sigma.provider_settings import ProviderSettings
from sigma.provider_settlement_proof import _read as read_proof
from sigma.research_role_scheduler import RoleIdentity


def test_native_registered_native_claims_keep_original_job_and_unknown_hold(
    tmp_path: Path, monkeypatch
) -> None:
    workspace = cloud_workspaces.Workspace(
        "workspace", "hash", tmp_path, "owner@example.invalid", "owner"
    )
    quota = FencedQuota(workspace, True, False, None, None, 20000000, None, True)
    monkeypatch.setattr(cloud_research, "_database", lambda: tmp_path / "ledger.sqlite")
    monkeypatch.setattr(cloud_research, "_ledger_workspace", lambda: workspace)
    limits = Limits(60, 20000, 20000, 1024)
    dollars = Decimal(10)
    budget = ExecutionBudget(6, 2000000, dollars, "metered", limits)
    browser = BrowserAuthority("owner", "generation", "proof")
    selected = SelectedProvider(
        "personal",
        "chatgpt",
        "openai",
        "gpt-6.1-sol",
        "high",
        CatalogScope("owner", "personal", "openai", "principal", None, None, "g", "v"),
        transport_mode="chatgpt",
    )
    native = NativeSessionAllowanceAuthority(
        browser, Mock(spec=ProviderSettings), selected, "path", budget, lambda _binding: None
    )
    binding = InferenceBinding(
        "owner",
        "project",
        "run",
        "11111111111111111111111111111111",
        "personal",
        "openai",
        "chatgpt",
        "personal",
        "principal",
        None,
        None,
        "g",
        "gpt-6.1-sol",
        "high",
    )
    vertex = InferenceBinding(
        "owner",
        "project",
        "run",
        "vertex-1",
        "vertex",
        "vertex",
        "gemini",
        "google_project",
        "google",
        "billing",
        "global",
        "g",
        "gemini-test",
        "high",
    )
    payload = {
        "model": binding.model,
        "store": False,
        "reasoning": {"effort": binding.effort},
        "stream": True,
        "input": [{"role": "user", "content": "fixture"}],
    }
    with cloud_research._transaction() as db:
        _schema(db)
        FundedResearchJobs._schema(db)
        db.execute(
            "INSERT INTO jobs(session_id,workspace_id,project_id,idempotency_key,status,"
            "created_at,updated_at,project_relpath,process_epoch,session_slot,job_kind)"
            "VALUES('run','workspace','project','key','running','now','now','locator',?,1,'research')",
            (cloud_research._PROCESS_EPOCH,),
        )
        db.execute(
            "INSERT INTO admitted_research_jobs_v1 VALUES "
            "('run','owner','workspace','project','locator','key')"
        )
        db.execute(
            "INSERT INTO provider_job_caps_v1 "
            "(workspace_id,job_id,cost_scope,cost_limit_units,call_limit,token_limit) "
            "VALUES('workspace','run','metered',?,6,2000000)",
            (cloud_research._ceiling_units(dollars),),
        )
        _freeze_input_cap(db, "workspace", "run", None, creating=True)
        auxiliary_schema(db)
        db.execute(
            "INSERT INTO admitted_research_auxiliary_intents_v1 VALUES(?,?,?,?,?,?,?,?,?,?,1)",
            (
                binding.attempt_id,
                "run",
                "owner",
                "workspace",
                "project",
                "locator",
                "reference-compiler-1",
                "reference_compiler",
                "a" * 64,
                cloud_research._PROCESS_EPOCH,
            ),
        )

    wire = prepare_openai(binding, payload, limits, native_allowance=True).admission
    # The original job has ample headroom, but another job may have consumed
    # the user's live allowance. Recheck this before the first physical claim.
    exhausted = replace(quota, unlimited_admin=False, user_token_budget=1)
    with pytest.raises(ProjectError, match="Native Personal user token allowance exhausted"):
        native._reserve(wire, "claim-denied", exhausted, "locator")
    with cloud_research._transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 0
    native._reserve(wire, "claim-1", quota, "locator")
    receipt = AttemptReceipt("terminal", UsageObservation(20, 10, 0, 0), 200)
    asyncio.run(native.finish(binding, receipt, "claim-1"))
    # Re-delivery of the same terminal receipt is idempotent: it cannot create
    # another call projection or consume the original allowance a second time.
    asyncio.run(native.finish(binding, receipt, "claim-1"))
    with cloud_research._transaction() as db:
        settled = db.execute(
            "SELECT state,receipt_sha,receipt_json FROM native_session_attempts_v1 "
            "WHERE attempt_id='11111111111111111111111111111111'"
        ).fetchone()
        assert settled["state"] == "settled"
        assert settled["receipt_sha"] is not None
        # Exact legacy native bytes must still authenticate after adding
        # optional gateway metadata to the shared receipt dataclass.
        assert settled["receipt_json"] == json.dumps(
            {
                "state": "terminal",
                "usage": {
                    "input_tokens": 20,
                    "output_tokens": 10,
                    "cached_input_tokens": 0,
                    "reasoning_output_tokens": 0,
                    "invalid": False,
                },
                "http_status": 200,
                "observed_effective_mode": None,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        assert (
            db.execute(
                "SELECT COUNT(*) FROM calls WHERE call_id='11111111111111111111111111111111'"
            ).fetchone()[0]
            == 1
        )
    intent = ResearchAuxiliaryIntent(
        "path",
        "project",
        "run",
        "reference-compiler-1",
        binding.attempt_id,
        "reference_compiler",
        "a" * 64,
    )

    def read_case(
        db: sqlite3.Connection,
        *,
        claim_id: str = "claim-1",
        owner: str = "owner",
        auxiliary: ResearchAuxiliaryIntent | None = intent,
    ):
        return read_proof(
            db,
            workspace_id="workspace",
            owner=owner,
            locator="locator",
            project_id="project",
            session_id="run",
            attempt_id=binding.attempt_id,
            claim_id=claim_id,
            wire_sha256=wire.body_sha256,
            family="openai",
            model=binding.model,
            effort=binding.effort,
            cap=("metered", cloud_research._ceiling_units(dollars), 6, 2000000),
            auxiliary=auxiliary,
        )

    with cloud_research._transaction() as db:
        assert (
            db.execute(
                "SELECT 1 FROM provider_attempts_v1 WHERE attempt_id=?", (binding.attempt_id,)
            ).fetchone()
            is None
        )
        before = tuple(db.execute("SELECT * FROM calls").fetchone())
        proof = read_case(db)
        assert proof is not None
        assert proof.usage == receipt.usage
        assert proof.funding == "personal"
        assert proof.charged_units is None
        assert read_case(db, claim_id="wrong") is None
        assert read_case(db, owner="wrong") is None
        assert read_case(db, auxiliary=None) is None
        assert read_case(db, auxiliary=replace(intent, context_sha256="b" * 64)) is None
        assert tuple(db.execute("SELECT * FROM calls").fetchone()) == before
    tariff = Tariff("fixture", Decimal(1), Decimal(1), Decimal(1), Decimal(1))
    policy = AdmissionPolicy(
        "run",
        "workspace",
        100,
        limits.output_tokens,
        6,
        2000000,
        dollars,
        tariff,
        True,
        "metered",
        "generation",
        "locator",
        "research",
    )
    reserve_intent(admit_wire(vertex, b"{}", limits), "claim-2", policy, quota=quota)
    finish_intent(vertex, receipt, "claim-2")
    # Change the entire role pair after settling the original physical attempts.
    # Resolve the next role through the production registration boundary.
    registration = ProviderRegistration(
        tmp_path, bounded_vertex_admission=True, managed_local_candidate=True
    )
    selections = {
        "primary": SelectedProvider(
            vertex.connection_id,
            "gemini",
            "vertex",
            vertex.model,
            "medium",
            CatalogScope("owner", "vertex", "vertex", "google", "billing", "global", "g", "v"),
            transport_mode="gemini",
        ),
        "secondary": replace(selected, effort="medium", slot="secondary"),
    }

    async def selection(*_args, slot="primary"):
        return selections[slot]

    async def registered_route(request: AttemptRequest, **_kwargs):
        return AdmittedRoute(binding_for(browser, selections[request.slot], request), Mock())

    resolver = Mock(spec=RouteResolver)
    resolver.route = AsyncMock(side_effect=registered_route)
    monkeypatch.setattr(registration, "research_selection", AsyncMock(side_effect=selection))
    monkeypatch.setattr(registration, "_resolver", lambda _browser: resolver)
    monkeypatch.setattr(registration, "_capability", lambda _route: None)
    resolve = registration.research_resolver(browser, budget)

    async def resolve_coroutine(role: RoleIdentity):
        return await resolve(role)

    next_native = asyncio.run(
        resolve_coroutine(RoleIdentity("path", "project", "run", "s", "skeptic", 2, "native-2"))
    )
    assert next_native.native_allowance
    assert isinstance(next_native.authority, NativeSessionAllowanceAuthority)
    second = next_native.binding
    assert (second.family, second.model, second.effort, second.funding) == (
        "openai",
        binding.model,
        "medium",
        "personal",
    )
    assert second.operation_id == binding.operation_id == "run"
    next_payload = {**payload, "reasoning": {"effort": second.effort}}
    native = next_native.authority
    native._reserve(
        prepare_openai(second, next_payload, limits, native_allowance=True).admission,
        "claim-3",
        quota,
        "locator",
    )
    asyncio.run(native.finish(second, AttemptReceipt("unknown"), "claim-3"))

    def history_snapshot():
        with cloud_research._transaction() as db:
            return tuple(
                [tuple(row) for row in db.execute(query)]
                for query in (
                    "SELECT * FROM calls ORDER BY call_id",
                    "SELECT * FROM native_session_attempts_v1 ORDER BY attempt_id",
                    "SELECT * FROM provider_attempts_v1 ORDER BY attempt_id",
                    "SELECT * FROM provider_job_caps_v1 ORDER BY job_id",
                    "SELECT * FROM jobs ORDER BY session_id",
                )
            )

    frozen = history_snapshot()
    # A historical unknown attempt must fence even a newly selected native
    # attempt. No accepted binding, original cap, or held tokens can change.
    third = replace(second, attempt_id="native-3")
    with pytest.raises(ProjectError, match="Prior Session attempt requires reconciliation"):
        native._reserve(
            prepare_openai(third, next_payload, limits, native_allowance=True).admission,
            "claim-denied",
            quota,
            "locator",
        )
    assert history_snapshot() == frozen
    next_registered = asyncio.run(
        resolve_coroutine(
            RoleIdentity("path", "project", "run", "s", "investigator", 3, "vertex-2")
        )
    )
    assert not next_registered.native_allowance
    assert next_registered.binding.operation_id == "run"
    assert (next_registered.binding.family, next_registered.binding.effort) == ("vertex", "medium")
    with pytest.raises(cloud_research.CloudResearchUnavailable, match="requires reconciliation"):
        reserve_intent(
            admit_wire(next_registered.binding, b"{}", limits),
            "claim-4",
            policy,
            quota=quota,
        )
    assert history_snapshot() == frozen
    with cloud_research._transaction() as db:
        historical = db.execute(
            "SELECT binding_json FROM native_session_attempts_v1 WHERE attempt_id='11111111111111111111111111111111'"
        ).fetchone()[0]
        original = json.loads(historical)
        assert (original["family"], original["model"], original["effort"]) == (
            "openai",
            binding.model,
            "high",
        )
        assert original["funding"] == "personal"
        assert original["operation_id"] == "run"
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM provider_attempts_v1").fetchone()[0] == 1
        rows = db.execute(
            "SELECT status,amount_usd,token_reservation FROM calls ORDER BY call_id"
        ).fetchall()
        # Native Personal execution carries token accounting but no fabricated
        # dollar tariff. The registered metered provider has a real charge.
        assert tuple(rows[0]) == ("usage_estimated", 0.0, 30)
        assert rows[1]["status"] == "unknown"
        assert rows[1]["token_reservation"] > 30
        assert rows[2]["status"] == "usage_estimated"
        assert rows[2]["amount_usd"] == 0.0
        assert db.execute("SELECT charged_units FROM provider_attempts_v1").fetchone()[0] > 0


@pytest.mark.parametrize(
    "kind,funding", [("chatgpt", "personal"), ("chatgpt_sponsored", "sponsored")]
)
def test_managed_native_auxiliary_avoids_registered_only_selection(
    tmp_path: Path, monkeypatch, kind, funding
) -> None:
    registration = ProviderRegistration(
        tmp_path, bounded_vertex_admission=True, managed_local_candidate=True
    )
    browser = BrowserAuthority("owner", "generation", "proof")
    selected = SelectedProvider(
        "native",
        kind,
        "openai",
        "gpt-6.1-sol",
        "medium",
        CatalogScope("owner", "native", "openai", "principal", None, None, "g", "v"),
        transport_mode="chatgpt",
    )
    budget = ExecutionBudget(6, 2000000, Decimal(10), "metered", Limits(60, 20000, 20000, 1024))
    intent = ResearchAuxiliaryIntent(
        "path",
        "project",
        "run",
        "reference-compiler-1",
        "1" * 32,
        "reference_compiler",
        "a" * 64,
    )
    resolver = Mock(spec=RouteResolver)
    resolver.selection = AsyncMock(side_effect=ProjectError("Registered-only bounds unavailable"))
    resolver.route = AsyncMock(side_effect=AssertionError("Registered route used for native task"))
    monkeypatch.setattr(registration, "_resolver", lambda _browser: resolver)
    managed = AsyncMock(return_value=selected)
    monkeypatch.setattr(registration, "managed_launch_selection", managed)
    monkeypatch.setattr(
        "sigma.provider_registration.projects.inspect_project",
        lambda _path: Mock(project=Mock(id="project")),
    )
    entered = []
    checkpoint = Mock()

    @contextmanager
    def scope(actual_browser, actual_intent, *, budget, funding, verify_checkpoint):
        assert actual_browser == browser
        assert actual_intent == intent
        assert budget == (6, 2000000, "metered", Decimal(10))
        entered.append(funding)
        verify_checkpoint()
        yield intent

    monkeypatch.setattr("sigma.provider_registration.research_auxiliary_scope", scope)

    async def exercise():
        async with registration.research_auxiliary_lifecycle(
            browser, budget, intent, verify_checkpoint=checkpoint
        ) as route:
            assert route.native_allowance
            assert isinstance(route.authority, NativeSessionAllowanceAuthority)
            assert (
                route.binding.owner,
                route.binding.project,
                route.binding.operation_id,
                route.binding.attempt_id,
                route.binding.kind,
                route.binding.funding,
                route.binding.model,
                route.binding.effort,
            ) == (
                "owner",
                "project",
                "run",
                intent.attempt_id,
                kind,
                funding,
                selected.model,
                "medium",
            )
            assert route.limits == budget.limits
        with pytest.raises(ProjectError, match="hard cumulative cap"):
            async with registration.research_auxiliary_lifecycle(
                browser,
                replace(budget, cost_scope="all_provider"),
                intent,
                verify_checkpoint=checkpoint,
            ):
                pytest.fail("Native route accepted a hard cost cap")

    asyncio.run(exercise())
    assert entered == [funding]
    checkpoint.assert_called_once()
    resolver.selection.assert_not_awaited()
    resolver.route.assert_not_awaited()
    assert managed.await_count == 2
