"""Offline B2 saved-role ingress to B3 paper checkpoint and B4 payer transfer.

Actual portfolio scheduler commits research; paper checkpoint publication and
production credential authority remain separate integration gates.
"""

import asyncio
import hashlib
import json
import unittest
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Literal
from unittest.mock import patch
from uuid import uuid4

import httpx
import httpx2
from fastapi import FastAPI
from papers_part1 import fast_package
from research_sessions_part1 import investigation, provider_response, skeptic
from test_inference_vertex_1337 import CAPABILITY
from test_provider_admission_1340 import AdmissionTests
from test_provider_sponsored_route_1340 import SponsoredRouteTests
from test_research_role_scheduler import AdmittedScheduler

from sigma import (
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    paper_inference,
    papers,
    project_collaboration,
    project_transfer,
    projects,
    research_role_ingress,
)
from sigma import research_role_scheduler as scheduler
from sigma import research_sessions as rs
from sigma.context_optimization import OptimizationConfig
from sigma.inference_adapter import (
    AttemptReceipt,
    CredentialLease,
    InferenceBinding,
    Limits,
    UsageObservation,
    dispatch_openai,
)
from sigma.inference_vertex import dispatch_vertex_raw
from sigma.projects import ProjectError, inspect_project
from sigma.provider_admission import AdmissionPolicy, DurableAttemptAuthority, historical_binding
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_project_fence import (
    ExecutionIdentity,
    execution_locator,
    project_admission_fence,
)
from sigma.provider_registration import ExecutionBudget


async def run(
    *, interrupt: bool = False, clean_resume: bool = False, orchestrate: bool = False
) -> None:
    assert sum((interrupt, clean_resume, orchestrate)) <= 1
    scheduler_fixture = AdmittedScheduler()
    ledger = AdmissionTests()
    try:
        source_path, operation = await scheduler_fixture._start_fixture()
        ledger.setUp()
        with (
            patch.object(cloud_research, "_positive_int", return_value=1_000_000),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy research auth")),
            patch.object(papers.login_activity, "require_execution_access"),
            patch.object(
                papers,
                "_paper_connection_at_dispatch",
                side_effect=AssertionError("Legacy paper auth"),
            ),
        ):
            source = Path(source_path)
            view = inspect_project(source)
            with ledger.transaction() as db:
                db.execute(
                    "UPDATE jobs SET project_id=? WHERE session_id='job'", (view.project.id,)
                )
            first = InferenceBinding(
                owner="owner",
                project=view.project.id,
                operation_id=operation,
                attempt_id=str(uuid4()),
                connection_id="first-connection",
                family="openai",
                kind="chatgpt_sponsored",
                funding="sponsored",
                inference_principal="first-account",
                billing_project=None,
                location=None,
                authorization_generation="first-generation",
                model="gpt-6.1-sol",
                effort="high",
            )
            second = replace(
                first,
                attempt_id=str(uuid4()),
                connection_id="second-connection",
                inference_principal="second-account",
                authorization_generation="second-generation",
                family="vertex",
                kind="gemini",
                funding="google_project",
                billing_project="fixture-research-project",
                location="global",
                model=CAPABILITY.model,
            )
            role_capability = replace(CAPABILITY, connection_id=second.connection_id)
            writer = replace(
                second,
                operation_id="paper-operation",
                attempt_id=str(uuid4()),
                connection_id=CAPABILITY.connection_id,
                family="vertex",
                kind="gemini",
                funding="google_project",
                inference_principal="writer-account",
                billing_project="fixture-project",
                location="global",
                authorization_generation="writer-generation",
                model=CAPABILITY.model,
            )
            selected = first
            job = "job"
            routes: list[tuple[scheduler.RoleIdentity, InferenceBinding]] = []
            physical: list[str] = []
            third_sent = asyncio.Event()
            before_third = asyncio.Event()
            resume_ready = False
            never = asyncio.Event()

            def credential(binding):
                token = "private-fixture-credential-" + binding.attempt_id
                if binding.family == "vertex":
                    return {"access_token": token}
                return {"mode": "api_key", "status": "connected", "token": token}

            async def resolve(binding):
                if binding != selected or binding.owner != ledger.workspace.verified_subject:
                    raise ProjectError("Former provider unavailable")
                return CredentialLease(binding, credential(binding))

            registered: set[tuple[str, str]] = set()
            paper_runs = {
                "paper-operation": str(uuid4()),
                "recipient-paper-operation": str(uuid4()),
            }
            recipient = source.parent / "recipient.sigma"

            @contextmanager
            def execution_scope(binding):
                # Synthetic principals; real project file and collaboration
                # database fence, separate from the fixture credential lookup.
                owner = binding.owner
                email = f"{owner}@example.invalid"
                workspace = cloud_workspaces.Workspace(
                    ledger.workspace.workspace_id, owner + "-hash", source.parent, email, owner
                )
                principal = cloud_auth.Principal(owner, email, "member")
                token = cloud_workspaces.bind_workspace(workspace)
                try:
                    with (
                        patch.object(cloud_auth, "current_principal", return_value=principal),
                        patch.object(cloud_workspaces, "storage_root", return_value=source.parent),
                    ):
                        yield BrowserAuthority(owner, "fixture-epoch", "fixture-proof")
                finally:
                    cloud_workspaces.reset(token)

            @asynccontextmanager
            async def fence(wire, lease):
                assert wire.binding == lease.binding == selected
                assert dict(lease.credential) == credential(selected)
                binding = wire.binding
                path = view.path if binding.project == view.project.id else str(recipient)
                kind: Literal["session", "paper"] = (
                    "session" if binding.operation_id == operation else "paper"
                )
                # Reserve stable per-run identities, as domain start does.
                # Paper run IDs are independent of the fixture operation names.
                run_id = operation if kind == "session" else paper_runs[binding.operation_id]
                execution = ExecutionIdentity(kind, run_id)
                with execution_scope(binding) as browser:
                    key = (binding.project, run_id)
                    if key not in registered:
                        if not any(project == binding.project for project, _ in registered):
                            project_collaboration.register_owner(inspect_project(path))
                        project_collaboration.reserve_execution_run(
                            path, kind, run_id, 0, model=binding.model, thinking=binding.effort
                        )
                        if kind == "session":
                            project_collaboration.note_execution_artifact_author(
                                path, kind, run_id, run_id
                            )
                        registered.add(key)
                    locator = execution_locator(browser, path)
                    job_kind: Literal["research", "auxiliary"] = (
                        "research" if kind == "session" else "auxiliary"
                    )
                    with ledger.transaction() as db:
                        db.execute(
                            "UPDATE jobs SET project_relpath=?,job_kind=? WHERE session_id=?",
                            (locator, job_kind, job),
                        )
                    with project_admission_fence(
                        browser, binding.project, path, execution, locator
                    ):
                        yield AdmissionPolicy(
                            job,
                            ledger.workspace.workspace_id,
                            wire.body_bytes + 8192,
                            wire.output_limit,
                            20,
                            200_000,
                            Decimal(10),
                            ledger.tariff,
                            True,
                            session_generation="fixture-epoch-" + ledger.workspace.verified_subject,
                            project_relpath=locator,
                            job_kind=job_kind,
                        )

            authority = DurableAttemptAuthority(resolve, fence)

            def verify_wire(binding, request):
                row, projection = ledger.rows(binding.attempt_id)
                assert row["state"] == "intent" and projection["status"] == "reserved"
                assert row["wire_bytes"] == len(request.content)
                assert row["wire_sha"] == hashlib.sha256(request.content).hexdigest()
                assert row["workspace_id"] == ledger.workspace.workspace_id
                assert "private-fixture-credential-" not in request.content.decode()
                physical.append(binding.attempt_id)

            async def role_transport(prepared, *, limits, authority, on_observation):
                binding = prepared.admission.binding

                async def handler(request):
                    verify_wire(binding, request)
                    payload = json.loads(request.content)
                    assert payload["model"] == binding.model
                    assert "historical-model" not in payload["input"]
                    assert "previous_response_id" not in payload
                    identity = next(item for item, route in routes if route == binding)
                    if interrupt and identity.cycle == 2:
                        third_sent.set()
                        await never.wait()
                        raise AssertionError("Cancelled provider must never return output")
                    response = provider_response(
                        investigation(identity.cycle)
                        if identity.role == "investigator"
                        else skeptic(identity.cycle)
                    )
                    response["model"] = binding.model
                    response["usage"] = {
                        "input_tokens": 100,
                        "output_tokens": 50,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens_details": {"reasoning_tokens": 0},
                    }
                    return httpx.Response(200, json=response)

                return await dispatch_openai(
                    prepared,
                    limits=limits,
                    authority=authority,
                    transport=httpx.MockTransport(handler),
                    on_observation=on_observation,
                )

            async def vertex_role_transport(binding, **kwargs):
                assert binding.family == "vertex"

                async def handler(request):
                    verify_wire(binding, request)
                    payload = json.loads(request.content)
                    body = request.content.decode()
                    assert investigation(1)["claim"] in body
                    assert first.connection_id not in body
                    assert "systemInstruction" in payload
                    assert payload["generationConfig"]["responseMimeType"] == "application/json"
                    return httpx2.Response(
                        200,
                        json={
                            "responseId": "fixture-native-review",
                            "modelVersion": binding.model,
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [{"text": json.dumps(skeptic(1))}],
                                    },
                                    "finishReason": "STOP",
                                }
                            ],
                            "usageMetadata": {
                                "promptTokenCount": 120,
                                "candidatesTokenCount": 80,
                                "thoughtsTokenCount": 0,
                                "cachedContentTokenCount": 0,
                                "totalTokenCount": 200,
                            },
                        },
                    )

                return await dispatch_vertex_raw(
                    binding, **kwargs, transport=httpx2.MockTransport(handler)
                )

            async def select_role(identity):
                nonlocal selected
                if clean_resume and len(routes) == 2 and not resume_ready:
                    before_third.set()
                    await never.wait()
                    raise AssertionError("Stopped route preflight must not continue")
                template = second if len(routes) == 1 else first
                selected = replace(
                    template,
                    attempt_id=identity.attempt_id,
                    operation_id=identity.session_id,
                    connection_id=f"role-connection-{len(routes)}",
                    inference_principal=f"role-account-{len(routes)}",
                    authorization_generation=f"role-generation-{len(routes)}",
                )
                routes.append((identity, selected))
                capability = (
                    replace(role_capability, connection_id=selected.connection_id)
                    if selected.family == "vertex"
                    else None
                )
                return research_role_ingress.ResearchRoleRoute(
                    selected,
                    authority,
                    Limits(20, 500_000, 1_000_000, 4000),
                    vertex_capability=capability,
                )

            with (
                patch.object(research_role_ingress, "dispatch_openai", role_transport),
                patch.object(research_role_ingress, "dispatch_vertex_raw", vertex_role_transport),
                patch.object(rs, "configuration", side_effect=AssertionError("Legacy model")),
            ):
                if interrupt or clean_resume:
                    worker = asyncio.create_task(
                        scheduler.run_admitted_portfolio(view.path, operation, select_role)
                    )
                    try:
                        boundary = before_third if clean_resume else third_sent
                        await asyncio.wait_for(boundary.wait(), 10)
                        stopped = await rs.control_session(view.path, operation, "stop")
                        assert stopped["status"] == "stopped"
                        try:
                            await worker
                        except asyncio.CancelledError:
                            pass
                        else:
                            raise AssertionError("Stopped worker did not cancel")
                        if interrupt:
                            try:
                                await scheduler.run_admitted_portfolio(
                                    view.path, operation, select_role
                                )
                            except ProjectError as exc:
                                assert "earlier provider request has an unknown" in str(exc)
                            else:
                                raise AssertionError("Uncertain attempt was replayed")
                        else:
                            # This Stop won before a third route returned or a
                            # durable claim existed. Only the accepted pair is saved.
                            before = rs._read(view.path, operation)
                            assert len(before["artifacts"]) == 1
                            assert len(before["steps"]) == len(routes) == len(physical) == 2
                            assert all(step["status"] == "completed" for step in before["steps"])
                            accepted_rows = {
                                binding.attempt_id: ledger.rows(binding.attempt_id)
                                for _, binding in routes
                            }
                            with ledger.transaction() as db:
                                assert (
                                    db.execute(
                                        "SELECT COUNT(*) FROM provider_attempts_v1"
                                    ).fetchone()[0]
                                    == 2
                                )
                            queued = await scheduler.prepare_admitted_resume(view.path, operation)
                            assert queued["status"] == "queued"
                            after = rs._read(view.path, operation)
                            for key in ("steps", "artifacts", "call_limit", "calls_used"):
                                assert before[key] == after[key]
                            # A new resolver invocation must select a new binding;
                            # it cannot redispatch either accepted physical attempt.
                            resume_ready = True
                            await scheduler.run_admitted_portfolio(
                                view.path, operation, select_role
                            )
                            for attempt_id, rows in accepted_rows.items():
                                assert ledger.rows(attempt_id) == rows
                    finally:
                        if not worker.done():
                            worker.cancel()
                            await asyncio.gather(worker, return_exceptions=True)
                else:
                    await scheduler.run_admitted_portfolio(view.path, operation, select_role)
            record = rs._read(view.path, operation)
            assert len(record["artifacts"]) == (1 if interrupt else 2), record.get("message")
            roles = ["investigator", "skeptic", "investigator", "skeptic"]
            families = ["openai", "vertex", "openai", "openai"]
            expected_count = 3 if interrupt else 4
            assert [step["role"] for step in record["steps"]] == roles[:expected_count]
            assert [binding.family for _, binding in routes] == families[:expected_count]
            originals = {}
            for step, (_, binding) in zip(record["steps"], routes, strict=True):
                detail, projection = ledger.rows(binding.attempt_id)
                if interrupt and binding == routes[-1][1]:
                    assert step["status"] == "interrupted"
                    assert "output" not in step
                    assert step["inference_observation"]["receipt_state"] == "unknown"
                    assert detail["state"] == "unknown"
                    assert detail["held_units"] > 0
                    assert detail["charged_units"] is None
                    assert projection["token_reservation"] > 0
                else:
                    assert step["status"] == "completed"
                    assert detail["state"] == "settled"
                assert detail["claim_id"] == step["inference_observation"]["claim_id"]
                assert detail["wire_sha"] == step["inference_observation"]["request_sha256"]
                assert detail["wire_bytes"] == step["inference_observation"]["request_bytes"]
                assert detail["funding"] == binding.funding
                assert (projection["amount_usd"] > 0) == (binding.funding == "sponsored")
                originals[binding.attempt_id] = ledger.rows(binding.attempt_id)
            first, second = routes[0][1], routes[1][1]
            assert await _denied(resolve, first)
            assert await _denied(resolve, second)
            claim = record["steps"][0]["output"]
            review = record["steps"][1]["output"]
            package, snapshot_sha = papers._snapshot(view.path)
            selected = writer
            with ledger.transaction() as db:
                job = "source-paper-job"
                db.execute(
                    "INSERT INTO jobs(session_id,workspace_id,project_id,status,process_epoch) "
                    "VALUES (?,?,?,?,?)",
                    (
                        job,
                        ledger.workspace.workspace_id,
                        view.project.id,
                        "running",
                        cloud_research._PROCESS_EPOCH,
                    ),
                )
            if orchestrate:
                # Real long-writer state machine, real native adapters and
                # project-fenced ledger. Constrain fixture concurrency only
                # so the interruption wins before the second section's dispatch.
                _, template = fast_package(section_count=2)
                evidence_refs = [
                    item["id"]
                    for item in package["sources"]
                    if item["kind"] in {"project", "session", "artifact"}
                ]
                assert evidence_refs and any(ref.startswith("session:") for ref in evidence_refs)
                plan = template.model_dump()
                plan["claims"][0]["evidence_refs"] = evidence_refs
                plan["claims"][0]["statement"] = claim["claim"]
                for section_plan in plan["sections"]:
                    section_plan["evidence_refs"] = evidence_refs
                first_text = claim["claim"] + " " + review["response"]
                second_text = "Recipient completes the remaining evidence-bound section."
                paper_bindings: list[InferenceBinding] = []

                def metadata(binding):
                    usage = (
                        UsageObservation(100, 40, 0, 10)
                        if binding.family == "vertex"
                        else UsageObservation(100, 50, 0, 0)
                    )
                    return paper_inference.PaperAttempt.from_binding(binding, usage).metadata()

                staged = papers._new_work(
                    snapshot_sha, writer.project, "a" * 64, writer.model, writer.effort
                )
                staged["frozen_package"] = package

                async def select_source(project_id, project_path, schema_name):
                    nonlocal selected
                    assert project_id == writer.project and project_path == view.path
                    selected = replace(writer, attempt_id=str(uuid4()))
                    binding = selected
                    paper_bindings.append(binding)

                    async def handle(request):
                        verify_wire(binding, request)
                        if schema_name == "sigma_long_paper_plan":
                            value = plan
                            assert claim["claim"] in request.content.decode()
                        else:
                            assert schema_name == "sigma_long_paper_section"
                            assert len(paper_bindings) == 2
                            value = {"paragraphs": [first_text], "examples": []}
                        return httpx2.Response(
                            200,
                            json={
                                "responseId": "fixture-orchestrated-paper",
                                "modelVersion": binding.model,
                                "candidates": [
                                    {
                                        "content": {
                                            "role": "model",
                                            "parts": [{"text": json.dumps(value)}],
                                        },
                                        "finishReason": "STOP",
                                    }
                                ],
                                "usageMetadata": {
                                    "promptTokenCount": 100,
                                    "candidatesTokenCount": 30,
                                    "thoughtsTokenCount": 10,
                                    "cachedContentTokenCount": 0,
                                    "totalTokenCount": 140,
                                },
                            },
                        )

                    return paper_inference.PaperRoute(
                        binding,
                        authority,
                        CAPABILITY,
                        vertex_transport=httpx2.MockTransport(handle),
                    )

                async def stop_after_section(
                    stage: papers.PaperProgressStage,
                    current: int | None,
                    total: int | None,
                    state: Literal["active", "milestone", "complete"] = "active",
                    *,
                    detail: str | None = None,
                ) -> None:
                    if stage == "sections" and current == 1 and state == "milestone":
                        # Exception is caught by the real bounded section worker,
                        # preventing queued siblings from reaching dispatch.
                        raise ProjectError("Fixture stop after durable section one")

                config = {"model": writer.model, "reasoning_effort": writer.effort}
                with (
                    paper_inference.use_route(select_source),
                    patch.object(papers, "FAST_SECTION_CONCURRENCY", 1),
                ):
                    try:
                        await papers._generate_long_draft(
                            package,
                            {},
                            config,
                            staged,
                            lambda value: papers._save_work(view.path, value),
                            progress=stop_after_section,
                            project_id=writer.project,
                            project_path_value=view.path,
                            structured_fast_path=True,
                        )
                    except ProjectError as exc:
                        assert "Fixture stop after durable section one" in str(exc)
                    else:
                        raise AssertionError("Expected interruption after accepted section")
                checkpoint = papers._load_work(view.path)
                assert checkpoint is not None
                assert set(checkpoint["section_drafts"]) == {"1"}
                assert set(checkpoint["section_dispatches"]) == {"1"}
                assert checkpoint["provider_calls_total"] == len(paper_bindings) == 2
                assert checkpoint["plan_attempt"] == metadata(paper_bindings[0])
                assert checkpoint["section_attempts"]["1"] == metadata(paper_bindings[1])
                paper_rows = {
                    binding.attempt_id: ledger.rows(binding.attempt_id)
                    for binding in paper_bindings
                }
                for binding in paper_bindings:
                    detail, projection = paper_rows[binding.attempt_id]
                    assert detail["state"] == "settled"
                    assert detail["funding"] == "google_project"
                    assert detail["workspace_id"] == ledger.workspace.workspace_id
                    assert detail["charged_units"] > 0
                    assert projection["amount_usd"] == 0
                    assert historical_binding(binding.attempt_id) == binding
                payload = json.loads(project_transfer.export_project(source))
                decoded = project_transfer.decode_bundle(payload)
                assert all(
                    b"private-fixture-credential-" not in value for value in decoded.values()
                )
                project_transfer.import_project(payload, recipient)
                recipient_id = inspect_project(recipient).project.id
                assert recipient_id != writer.project
                copied = papers._load_work(str(recipient))
                assert copied is not None
                assert copied["section_drafts"] == checkpoint["section_drafts"]
                assert copied["section_attempts"] == checkpoint["section_attempts"]
                assert copied["plan_attempt"] == checkpoint["plan_attempt"]
                assert copied["provider_calls_total"] == 2
                ledger.workspace.workspace_id = "recipient-workspace"
                ledger.workspace.verified_subject = "recipient-owner"
                for binding in paper_bindings:
                    assert historical_binding(binding.attempt_id) is None
                with ledger.transaction() as db:
                    job = "recipient-job"
                    db.execute(
                        "INSERT INTO jobs(session_id,workspace_id,project_id,status,process_epoch) "
                        "VALUES (?,?,?,?,?)",
                        (
                            job,
                            ledger.workspace.workspace_id,
                            recipient_id,
                            "running",
                            cloud_research._PROCESS_EPOCH,
                        ),
                    )
                resumed = replace(
                    first,
                    owner="recipient-owner",
                    project=recipient_id,
                    operation_id="recipient-paper-operation",
                    attempt_id=str(uuid4()),
                    connection_id="recipient-openai",
                    inference_principal="recipient-account",
                    authorization_generation="recipient-generation",
                )
                selected = resumed
                assert papers._rebind_paper_checkpoint_provider(
                    copied, "b" * 64, resumed.model, resumed.effort
                )
                papers._save_work(str(recipient), copied)
                # Use the actual copied frozen package, including rebased
                # source lineage, not the sender's in-memory package.
                copied_package = papers._load_frozen_snapshot(
                    str(recipient), copied["snapshot_sha256"], recipient_id
                )

                assert copied_package["project_id"] == recipient_id
                imported = rs._all(str(recipient))[0]
                assert imported["source_session_id"] == operation
                # A copy deliberately changes the owning project/session IDs,
                # including nested evidence links. Artifact IDs and scientific
                # content themselves must survive intact.
                substitutions = {
                    view.project.id: recipient_id,
                    operation: imported["id"],
                }

                def rebase_expected(value):
                    if isinstance(value, str):
                        for before, after in substitutions.items():
                            value = value.replace(before, after)
                    elif isinstance(value, list):
                        return [rebase_expected(item) for item in value]
                    elif isinstance(value, dict):
                        return {
                            rebase_expected(key): rebase_expected(item)
                            for key, item in value.items()
                        }
                    return value

                assert imported["id"] != operation
                assert imported["artifacts"] == rebase_expected(record["artifacts"])
                for original, received in zip(
                    record["artifacts"], imported["artifacts"], strict=True
                ):
                    assert received["id"] == original["id"]
                    assert received["project_id"] == recipient_id
                    assert received["session_id"] == imported["id"]
                    for field in ("claim_or_question", "method", "skeptic_response"):
                        assert received[field] == original[field]
                copied_sessions = [
                    item for item in copied_package["sources"] if item["kind"] == "session"
                ]
                assert any(item["id"] == f"session:{imported['id']}" for item in copied_sessions)
                archived_artifacts = {
                    item["id"]: item["data"]
                    for item in copied_package["sources"]
                    if item["kind"] == "artifact"
                }
                for artifact in imported["artifacts"]:
                    archived = archived_artifacts[f"artifact:{imported['id']}:{artifact['id']}"]
                    assert archived["claim_or_question"] == artifact["claim_or_question"]
                    assert archived["skeptic_response"] == artifact["skeptic_response"]

                async def handle_recipient(request):
                    verify_wire(resumed, request)
                    wire = json.loads(request.content)
                    semantic = json.loads(wire["input"])
                    assert semantic["section_number"] == 2
                    assert claim["claim"] in wire["input"]
                    assert review["response"] in wire["input"]
                    assert writer.inference_principal not in request.content.decode()
                    assert "previous_response_id" not in wire
                    return httpx.Response(
                        200,
                        json={
                            "model": resumed.model,
                            "status": "completed",
                            "output": [
                                {
                                    "type": "message",
                                    "content": [
                                        {
                                            "type": "output_text",
                                            "text": json.dumps(
                                                {
                                                    "paragraphs": [second_text],
                                                    "examples": [],
                                                }
                                            ),
                                        }
                                    ],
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

                async def select_recipient(project_id, project_path, schema_name):
                    assert project_id == recipient_id and project_path == str(recipient)
                    assert schema_name == "sigma_long_paper_section"
                    return paper_inference.PaperRoute(
                        resumed, authority, openai_transport=httpx.MockTransport(handle_recipient)
                    )

                with paper_inference.use_route(select_recipient):
                    draft, count, _ = await papers._generate_long_draft(
                        copied_package,
                        {},
                        {"model": resumed.model, "reasoning_effort": resumed.effort},
                        copied,
                        lambda value: papers._save_work(str(recipient), value),
                        project_id=recipient_id,
                        project_path_value=str(recipient),
                        structured_fast_path=True,
                    )
                assert count == 3
                assert [section.paragraphs[0] for section in draft.sections] == [
                    first_text,
                    second_text,
                ]
                final = papers._load_work(str(recipient))
                assert final is not None
                assert final["section_attempts"]["1"] == checkpoint["section_attempts"]["1"]
                assert final["section_attempts"]["2"] == metadata(resumed)
                assert final["plan_attempt"] == checkpoint["plan_attempt"]
                assert final["provider_calls_total"] == 3
                for attempt_id, rows in {**originals, **paper_rows}.items():
                    assert ledger.rows(attempt_id) == rows
                detail, projection = ledger.rows(resumed.attempt_id)
                assert detail["state"] == "settled"
                assert detail["funding"] == "sponsored"
                assert detail["workspace_id"] == "recipient-workspace"
                assert projection["amount_usd"] > 0
                assert historical_binding(resumed.attempt_id) == resumed
                assert physical == [binding.attempt_id for _, binding in routes] + [
                    binding.attempt_id for binding in paper_bindings
                ] + [resumed.attempt_id]
                print(
                    "PASS actual long writer plan/section checkpoint and independent recipient resume"
                )
                return
            paragraph = claim["claim"] + " " + review["response"]

            async def vertex_handler(request):
                verify_wire(writer, request)
                body = request.content.decode()
                assert claim["claim"] in body and review["response"] in body
                return httpx2.Response(
                    200,
                    json={
                        "responseId": "fixture-saved-role-paper",
                        "modelVersion": writer.model,
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [
                                        {
                                            "text": json.dumps(
                                                {"paragraphs": [paragraph], "examples": []}
                                            )
                                        }
                                    ],
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 100,
                            "candidatesTokenCount": 30,
                            "thoughtsTokenCount": 10,
                            "cachedContentTokenCount": 0,
                            "totalTokenCount": 140,
                        },
                    },
                )

            async def paper_route(project_id, project_path, schema_name):
                assert project_id == writer.project and project_path == view.path
                assert schema_name == "sigma_fixture_saved_role_section"
                return paper_inference.PaperRoute(
                    writer,
                    authority,
                    CAPABILITY,
                    vertex_transport=httpx2.MockTransport(vertex_handler),
                )

            with paper_inference.use_route(paper_route):
                section, model = await papers._provider_structured(
                    {"accepted_claim": claim, "accepted_review": review},
                    {},
                    {},
                    instructions="Write from accepted research only.",
                    schema_name="sigma_fixture_saved_role_section",
                    response_model=papers.LongSectionDraft,
                    project_id=writer.project,
                    project_path_value=view.path,
                    max_output_tokens=1000,
                )
            assert model == writer.model
            assert isinstance(section, papers.LongSectionDraft)
            assert section.paragraphs == [paragraph]
            writer_row = ledger.rows(writer.attempt_id)
            assert writer_row[0]["state"] == "settled"
            assert writer_row[1]["amount_usd"] == 0
            checkpoint = papers._new_work(
                snapshot_sha, writer.project, "a" * 64, writer.model, writer.effort
            )
            checkpoint["frozen_package"] = package
            checkpoint["provider_calls"] = 1
            checkpoint["provider_calls_total"] = 1
            checkpoint["section_drafts"] = {"1": section.model_dump()}
            checkpoint["section_dispatches"] = {"1": [1]}
            papers._save_work(view.path, checkpoint)
            payload = json.loads(project_transfer.export_project(source))
            decoded = project_transfer.decode_bundle(payload)
            assert all(b"private-fixture-credential-" not in value for value in decoded.values())
            project_transfer.import_project(payload, recipient)
            recipient_id = inspect_project(recipient).project.id
            assert recipient_id != writer.project
            imported = rs._all(str(recipient))[0]
            assert imported["source_session_id"] == operation
            assert len(imported["artifacts"]) == len(record["artifacts"])
            assert [step.get("output") for step in imported["steps"]] == [
                step.get("output") for step in record["steps"]
            ]
            assert [step["inference_observation"] for step in imported["steps"]] == [
                step["inference_observation"] for step in record["steps"]
            ]
            copied = papers._load_work(str(recipient))
            assert copied is not None
            assert copied["project_id"] == recipient_id
            assert copied["section_drafts"] == checkpoint["section_drafts"]
            assert copied["section_dispatches"] == checkpoint["section_dispatches"]
            assert copied["provider_calls_total"] == 1
            ledger.workspace.workspace_id = "recipient-workspace"
            ledger.workspace.verified_subject = "recipient-owner"
            assert historical_binding(first.attempt_id) is None
            assert historical_binding(writer.attempt_id) is None
            if interrupt:
                uncertain = routes[-1][1]
                assert historical_binding(uncertain.attempt_id) is None
                unknown_row = originals[uncertain.attempt_id]
                try:
                    await authority.finish(
                        uncertain,
                        AttemptReceipt("terminal", UsageObservation(1, 1, 0, 0), 200),
                        unknown_row[0]["claim_id"],
                    )
                except cloud_research.CloudResearchUnavailable:
                    pass
                else:
                    raise AssertionError("Recipient released sender's unknown hold")
                assert ledger.rows(uncertain.attempt_id) == unknown_row
            assert papers._rebind_paper_checkpoint_provider(
                copied, "b" * 64, "recipient-model", "medium"
            )
            papers._save_work(str(recipient), copied)
            reopened = papers._load_work(str(recipient))
            assert reopened is not None
            assert reopened["section_drafts"] == checkpoint["section_drafts"]
            assert reopened["provider_calls_total"] == 1

            # A fresh recipient payer continues from the persisted section, not
            # from the sender's provider-native history or local credential.
            with ledger.transaction() as db:
                job = "recipient-job"
                db.execute(
                    "INSERT INTO jobs(session_id,workspace_id,project_id,status,process_epoch) "
                    "VALUES (?,?,?,?,?)",
                    (
                        job,
                        ledger.workspace.workspace_id,
                        recipient_id,
                        "running",
                        cloud_research._PROCESS_EPOCH,
                    ),
                )
            resumed = replace(
                first,
                owner="recipient-owner",
                project=recipient_id,
                operation_id="recipient-paper-operation",
                attempt_id=str(uuid4()),
                connection_id="recipient-openai",
                inference_principal="recipient-account",
                authorization_generation="recipient-generation",
                model="gpt-6.1-sol",
            )
            selected = resumed
            persisted = reopened["section_drafts"]["1"]["paragraphs"][0]
            continuation = "Recipient extends the accepted section."

            async def recipient_handler(request):
                verify_wire(resumed, request)
                body = json.loads(request.content)
                assert persisted in body["input"]
                assert "previous_response_id" not in body
                assert writer.inference_principal not in request.content.decode()
                return httpx.Response(
                    200,
                    json={
                        "model": resumed.model,
                        "status": "completed",
                        "output": [
                            {
                                "type": "message",
                                "content": [
                                    {
                                        "type": "output_text",
                                        "text": json.dumps(
                                            {"paragraphs": [continuation], "examples": []}
                                        ),
                                    }
                                ],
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

            async def recipient_route(project_id, project_path, schema_name):
                assert project_id == recipient_id and project_path == str(recipient)
                assert schema_name == "sigma_fixture_recipient_section"
                return paper_inference.PaperRoute(
                    resumed, authority, openai_transport=httpx.MockTransport(recipient_handler)
                )

            with paper_inference.use_route(recipient_route):
                new_section, new_model = await papers._provider_structured(
                    {"accepted_section": persisted},
                    {},
                    {},
                    instructions="Continue from the imported accepted section.",
                    schema_name="sigma_fixture_recipient_section",
                    response_model=papers.LongSectionDraft,
                    project_id=recipient_id,
                    project_path_value=str(recipient),
                    max_output_tokens=1000,
                )
            assert isinstance(new_section, papers.LongSectionDraft)
            assert new_model == resumed.model and new_section.paragraphs == [continuation]
            reopened["section_drafts"]["2"] = new_section.model_dump()
            reopened["section_dispatches"]["2"] = [2]
            reopened["provider_calls"] = 2
            reopened["provider_calls_total"] = 2
            papers._save_work(str(recipient), reopened)
            final = papers._load_work(str(recipient))
            assert final is not None
            assert final["section_drafts"]["1"] == checkpoint["section_drafts"]["1"]
            assert final["section_drafts"]["2"] == new_section.model_dump()
            assert final["provider_calls_total"] == 2
            assert historical_binding(resumed.attempt_id) == resumed
            recipient_row = ledger.rows(resumed.attempt_id)
            assert recipient_row[0]["state"] == "settled" and recipient_row[1]["amount_usd"] > 0
            for attempt_id, original in originals.items():
                assert ledger.rows(attempt_id) == original
            assert ledger.rows(writer.attempt_id) == writer_row
            assert physical == [binding.attempt_id for _, binding in routes] + [
                writer.attempt_id,
                resumed.attempt_id,
            ]
            if interrupt:
                print("PASS stopped scheduler unknown hold, no replay, recipient continuation")
            elif clean_resume:
                print("PASS clean preclaim Stop, actual admitted Resume, no replay, transfer")
            else:
                print(
                    "PASS actual scheduler, project fence, B3 checkpoint and fresh recipient payer"
                )
            print("NOT COVERED: production registration, full paper orchestration and authority")
    finally:
        ledger.doCleanups()
        scheduler_fixture.doCleanups()


class RegisteredResearchAcceptance(SponsoredRouteTests):
    async def test_registered_funded_portfolio_accepts_and_settles_roles(self):
        await self.select()
        view = projects.initialize_project(
            Path(self.view.path).with_name("funded-math.sigma"),
            "Funded mathematical acceptance",
            "A bounded mathematical question",
            research_mode="mathematical",
        )
        project_collaboration.register_owner(view)
        path = view.path
        project_id = view.project.id
        strategy = projects.create_strategy(
            path, "Saved approach", "Check the boundary conditions."
        ).project.strategies[0]
        rs.save_limits(path, {**rs.DEFAULT_LIMITS, "research_rounds": 2, "model_calls": 4})
        selection = scheduler.AdmittedSelection(self.connection, "gpt-6.1-sol", "high")
        with (
            patch.object(OptimizationConfig, "for_new_session", return_value=OptimizationConfig()),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy model")),
        ):
            started = await rs.start_session(
                path,
                strategy.id,
                str(uuid4()),
                project_id,
                self.connection,
                _admitted_selection=selection,
            )
            run_id = started["id"]
            assert started["status"] == "queued"
            with cloud_research._transaction() as db:
                # Remove inherited unrelated legacy job; never seed the actual job.
                db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
                assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
            budget = ExecutionBudget(
                4, 1000000, Decimal("0.25"), "metered", Limits(30, 500000, 1000000, 4000)
            )
            registered = self.registration.research_resolver(self.browser, budget)
            lifecycle = self.registration.research_jobs(self.browser, budget=budget)
            identities: list[scheduler.RoleIdentity] = []
            bindings: list[InferenceBinding] = []
            physical: list[str] = []

            async def resolve(identity):
                route = await registered(identity)
                identities.append(identity)
                bindings.append(route.binding)
                return route

            async def fixture(prepared, **kwargs):
                binding = prepared.admission.binding

                async def handle(request):
                    identity = next(
                        row for row in identities if row.attempt_id == binding.attempt_id
                    )
                    assert binding.owner == self.owner and binding.connection_id == self.connection
                    assert binding.project == project_id and binding.operation_id == run_id
                    assert (
                        request.headers["Authorization"] == "Bearer fixture-provider-key-123456789"
                    )
                    assert b"fixture-provider-key-123456789" not in request.content
                    record = rs._read(path, run_id)
                    step = next(row for row in record["steps"] if row["id"] == binding.attempt_id)
                    assert step["status"] == "running" and step["role"] == identity.role
                    assert record["status"] == "running"
                    with cloud_research._transaction() as db:
                        job = db.execute(
                            "SELECT * FROM jobs WHERE session_id=?", (run_id,)
                        ).fetchone()
                        assert job is not None and job["status"] == "running"
                        assert (
                            job["workspace_id"] == "workspace" and job["project_id"] == project_id
                        )
                        marker = db.execute(
                            "SELECT * FROM admitted_research_jobs_v1 WHERE session_id=?", (run_id,)
                        ).fetchone()
                        assert marker is not None and marker["owner"] == self.owner
                        detail = db.execute(
                            "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?",
                            (binding.attempt_id,),
                        ).fetchone()
                        assert detail is not None and detail["state"] == "intent"
                        assert detail["job_id"] == run_id and detail["operation_id"] == run_id
                        assert detail["wire_sha"] == hashlib.sha256(request.content).hexdigest()
                        assert detail["wire_bytes"] == len(request.content)
                        assert detail["workspace_id"] == "workspace"
                        assert (detail["family"], detail["kind"], detail["funding"]) == (
                            "openai",
                            "chatgpt_sponsored",
                            "sponsored",
                        )
                        assert (detail["model"], detail["effort"]) == ("gpt-6.1-sol", "high")
                        evidence = db.execute(
                            "SELECT binding_json FROM provider_binding_evidence_v1 "
                            "WHERE attempt_id=?",
                            (binding.attempt_id,),
                        ).fetchone()
                        assert evidence is not None
                        assert json.loads(evidence["binding_json"])["owner"] == self.owner
                    physical.append(binding.attempt_id)
                    if identity.role == "skeptic":
                        assert investigation(identity.cycle)["claim"] in request.content.decode()
                    result = (
                        investigation(identity.cycle)
                        if identity.role == "investigator"
                        else skeptic(identity.cycle)
                    )
                    return httpx.Response(
                        200, json={**provider_response(result), "model": binding.model}
                    )

                return await dispatch_openai(
                    prepared, **kwargs, transport=httpx.MockTransport(handle)
                )

            with patch.object(research_role_ingress, "dispatch_openai", side_effect=fixture):
                await scheduler.run_admitted_portfolio(path, run_id, resolve, lifecycle=lifecycle)
            final = rs._read(path, run_id)
            assert len(final["artifacts"]) == 2, final.get("message")
            assert final["calls_used"] == 4
            assert final["status"] in {"ended", "completed"}
            assert [row["role"] for row in final["steps"]] == [
                "investigator",
                "skeptic",
                "investigator",
                "skeptic",
            ]
            assert all(row["status"] == "completed" for row in final["steps"])
            for cycle, artifact in enumerate(final["artifacts"], 1):
                investigator_step, skeptic_step = final["steps"][2 * (cycle - 1) : 2 * cycle]
                assert artifact["project_id"] == project_id and artifact["session_id"] == run_id
                assert artifact["strategy_id"] == strategy.id
                assert artifact["strategy_cycle"] == cycle
                assert artifact["claim_or_question"] == investigation(cycle)["claim"]
                assert artifact["method"] == investigation(cycle)["method"]
                assert artifact["skeptic_response"] == skeptic(cycle)["response"]
                assert artifact["investigator_output"] == investigator_step["output"]
                # Coordinator reconciles unresolved obligations after the immutable
                # accepted Skeptic response. Verify both the original and the delta.
                raw_review = skeptic_step["output"]
                reviewed = artifact["skeptic_output"]
                assert (
                    reviewed["model_remaining_obligations"] == raw_review["remaining_obligations"]
                )
                assert reviewed["coordinator_removed_obligations"] == []
                assert reviewed["coordinator_global_closure"]["accepted"] is False
                assert reviewed["coordinator_closed_obligations"] == []
                assert reviewed["remaining_obligations"] == list(
                    dict.fromkeys(
                        raw_review["remaining_obligations"]
                        + reviewed["coordinator_added_obligations"]
                    )
                )
                # The final artifact projects the full chronological obligation
                # ledger, not just the Skeptic's reconciled remaining list.
                # This fixture has no explicit dispositions or prior-session
                # obligations; all three distinct original notes per cycle remain.
                expected_open = {
                    note
                    for n in range(1, cycle + 1)
                    for note in (
                        investigation(n)["open_obligations"]
                        + skeptic(n)["remaining_obligations"]
                        + skeptic(n)["objections"]
                    )
                }
                assert set(artifact["open_obligations"]) == expected_open
                assert len(artifact["open_obligations"]) == len(expected_open)
                raw_fields = {
                    key: value
                    for key, value in raw_review.items()
                    if key != "remaining_obligations"
                }
                assert {key: reviewed[key] for key in raw_fields} == raw_fields
                assert (
                    investigator_step["strategy_id"] == skeptic_step["strategy_id"] == strategy.id
                )
                assert investigator_step["cycle"] == skeptic_step["cycle"] == cycle
            for step, binding in zip(final["steps"], bindings, strict=True):
                assert step["provenance"] == {
                    "provider": "openai",
                    "model": "gpt-6.1-sol",
                    "reasoning_effort": "high",
                    "attempt_id": binding.attempt_id,
                }
                assert step["inference_observation"]["receipt_state"] == "terminal"
            assert physical == [binding.attempt_id for binding in bindings]
            assert len(set(physical)) == 4
            assert cloud_research.job_status(run_id) == "terminal"
            with cloud_research._transaction() as db:
                for binding in bindings:
                    detail = db.execute(
                        "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    assert detail is not None and detail["state"] == "settled"
                    assert (detail["observed_input"], detail["observed_output"]) == (120, 80)
                    assert detail["charged_units"] == 1052000 and detail["conflict"] == 0
                    call = db.execute(
                        "SELECT * FROM calls WHERE call_id=?", (binding.attempt_id,)
                    ).fetchone()
                    assert call is not None and call["status"] == "usage_estimated"
                    assert call["session_id"] == run_id and call["workspace_id"] == "workspace"
                    assert call["amount_usd"] == 1052000 / cloud_research.USD_UNITS
                    assert call["token_reservation"] == 200
                    assert (call["input_tokens"], call["output_tokens"]) == (120, 80)
                    receipts = db.execute(
                        "SELECT * FROM provider_receipt_evidence_v1 WHERE attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchall()
                    assert len(receipts) == 1
                    receipt = receipts[0]
                    assert receipt["state"] == "terminal" and receipt["invalid"] == 0
                    assert receipt["digest"] == detail["receipt_digest"]
                    assert (receipt["input_tokens"], receipt["output_tokens"]) == (120, 80)
                    assert receipt["cached_input_tokens"] == 20
                for table in (
                    "provider_attempts_v1",
                    "provider_binding_evidence_v1",
                    "provider_receipt_evidence_v1",
                    "calls",
                ):
                    assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 4
            for binding in bindings:
                assert historical_binding(binding.attempt_id) == binding


class RegisteredResearchHTTPAcceptance(SponsoredRouteTests):
    async def test_registered_http_start_and_duplicate_use_one_funded_worker(self):
        from sigma import api

        await self.select()
        view = projects.initialize_project(
            Path(self.view.path).with_name("http-funded.sigma"),
            "HTTP funded acceptance",
            "A bounded mathematical question",
            research_mode="mathematical",
        )
        project_collaboration.register_owner(view)
        path = view.path
        project_id = view.project.id
        strategy = projects.create_strategy(
            path, "Saved approach", "Check the boundary conditions."
        ).project.strategies[0]
        rs.save_limits(path, {**rs.DEFAULT_LIMITS, "research_rounds": 1, "model_calls": 2})
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        budget = ExecutionBudget(
            2, 1000000, Decimal("0.25"), "metered", Limits(30, 500000, 1000000, 4000)
        )
        policy_calls: list[tuple[str, str]] = []
        sends: list[str] = []
        entered = asyncio.Event()
        release = asyncio.Event()
        key = str(uuid4())
        app = FastAPI()
        app.router.routes.extend(api.app.router.routes)
        app.state.provider_registration = self.registration
        app.state.provider_registration_enabled = True
        app.middleware("http")(cloud_auth.middleware)
        workspace = cloud_workspaces.current()
        assert workspace is not None
        payload = {
            "path": path,
            "strategy_id": strategy.id,
            "expected_project_id": project_id,
            "expected_binding": self.connection,
            "idempotency_key": key,
        }

        async def policy(browser, candidate_id, candidate_path, operation, operation_id):
            assert browser == self.browser
            assert (candidate_id, candidate_path) == (project_id, path)
            policy_calls.append((operation, operation_id))
            return budget

        async def fixture(prepared, **kwargs):
            binding = prepared.admission.binding

            async def handle(request):
                record = rs._read(path, binding.operation_id)
                step = next(row for row in record["steps"] if row["id"] == binding.attempt_id)
                assert binding.owner == self.owner and binding.project == project_id
                assert binding.connection_id == self.connection
                assert request.headers["Authorization"] == "Bearer fixture-provider-key-123456789"
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT job_id,state,wire_sha FROM provider_attempts_v1 WHERE attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    assert tuple(row) == (
                        binding.operation_id,
                        "intent",
                        hashlib.sha256(request.content).hexdigest(),
                    )
                sends.append(binding.attempt_id)
                if step["role"] == "investigator":
                    entered.set()
                    await release.wait()
                    result = investigation(step["cycle"])
                else:
                    result = skeptic(step["cycle"])
                return httpx.Response(
                    200, json={**provider_response(result), "model": binding.model}
                )

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handle))

        task: asyncio.Task[None] | None = None
        with (
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
            patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            patch.object(OptimizationConfig, "for_new_session", return_value=OptimizationConfig()),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy model")),
            patch.object(research_role_ingress, "dispatch_openai", side_effect=fixture),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost:9999",
                cookies={"sigma_session": self.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                url = "/api/projects/research-sessions/start"
                missing = await client.post(url, json=payload)
                assert missing.status_code == 503, missing.text
                with cloud_research._transaction() as db:
                    assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
                app.state.registered_execution_budget_policy = policy
                try:
                    response = await client.post(url, json=payload)
                    assert response.status_code == 200, response.text
                    run_id = response.json()["id"]
                    task = rs._tasks[run_id]
                    await asyncio.wait_for(entered.wait(), timeout=10)
                    duplicate = await client.post(url, json=payload)
                    assert duplicate.status_code == 200, duplicate.text
                    assert duplicate.json()["id"] == run_id
                    assert rs._tasks[run_id] is task
                    assert len(sends) == 1
                    release.set()
                    await asyncio.wait_for(task, timeout=30)
                    final = rs._read(path, run_id)
                    assert final["calls_used"] == 2 and len(final["artifacts"]) == 1
                    assert final["status"] in {"ended", "completed"}
                    assert len(set(sends)) == 2
                    assert policy_calls == [("start", key), ("start", key)]
                    assert cloud_research.job_status(run_id) == "terminal"
                    with cloud_research._transaction() as db:
                        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
                        for table in (
                            "calls",
                            "provider_attempts_v1",
                            "provider_receipt_evidence_v1",
                        ):
                            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 2
                finally:
                    release.set()
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

    async def _verify_registered_http_restart_budget(self, *, pre_first_call: bool):
        from sigma import api

        await self.select()
        view = projects.initialize_project(
            Path(self.view.path).with_name("http-restart.sigma"),
            "HTTP funded acceptance",
            "A bounded mathematical question",
            research_mode="mathematical",
        )
        project_collaboration.register_owner(view)
        path = view.path
        project_id = view.project.id
        strategy = projects.create_strategy(
            path, "Saved approach", "Check the boundary conditions."
        ).project.strategies[0]
        rs.save_limits(path, {**rs.DEFAULT_LIMITS, "research_rounds": 2, "model_calls": 4})
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        budget = ExecutionBudget(
            4, 1000000, Decimal("0.25"), "metered", Limits(30, 500000, 1000000, 4000)
        )
        selected_budget = budget
        policy_calls: list[tuple[str, str]] = []
        sends: list[str] = []
        entered = asyncio.Event()
        resumed = False
        original_resolver = self.registration.research_resolver

        def gated_resolver(browser, trusted_budget):
            resolve = original_resolver(browser, trusted_budget)

            async def gated(identity):
                boundary = 1 if pre_first_call else 2
                if not resumed and identity.role == "investigator" and identity.cycle == boundary:
                    entered.set()
                    await asyncio.Event().wait()
                    raise AssertionError("Stopped preflight must not dispatch")
                return await resolve(identity)

            return gated

        key = str(uuid4())
        app = FastAPI()
        app.exception_handlers.update(api.app.exception_handlers)
        app.router.routes.extend(api.app.router.routes)
        app.state.provider_registration = self.registration
        app.state.provider_registration_enabled = True
        app.middleware("http")(cloud_auth.middleware)
        workspace = cloud_workspaces.current()
        assert workspace is not None
        payload = {
            "path": path,
            "strategy_id": strategy.id,
            "expected_project_id": project_id,
            "expected_binding": self.connection,
            "idempotency_key": key,
        }

        async def policy(browser, candidate_id, candidate_path, operation, operation_id):
            assert browser == self.browser
            assert (candidate_id, candidate_path) == (project_id, path)
            policy_calls.append((operation, operation_id))
            return selected_budget

        async def fixture(prepared, **kwargs):
            binding = prepared.admission.binding

            async def handle(request):
                record = rs._read(path, binding.operation_id)
                step = next(row for row in record["steps"] if row["id"] == binding.attempt_id)
                assert binding.owner == self.owner and binding.project == project_id
                assert binding.connection_id == self.connection
                assert request.headers["Authorization"] == "Bearer fixture-provider-key-123456789"
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT job_id,state,wire_sha FROM provider_attempts_v1 WHERE attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    assert tuple(row) == (
                        binding.operation_id,
                        "intent",
                        hashlib.sha256(request.content).hexdigest(),
                    )
                sends.append(binding.attempt_id)
                if step["role"] == "investigator":
                    result = investigation(step["cycle"])
                else:
                    result = skeptic(step["cycle"])
                return httpx.Response(
                    200, json={**provider_response(result), "model": binding.model}
                )

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handle))

        task: asyncio.Task[None] | None = None
        with (
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
            patch.object(self.registration, "research_resolver", side_effect=gated_resolver),
            patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            patch.object(OptimizationConfig, "for_new_session", return_value=OptimizationConfig()),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy model")),
            patch.object(research_role_ingress, "dispatch_openai", side_effect=fixture),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost:9999",
                cookies={"sigma_session": self.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                url = "/api/projects/research-sessions/start"
                app.state.registered_execution_budget_policy = policy
                try:
                    response = await client.post(url, json=payload)
                    assert response.status_code == 200, response.text
                    run_id = response.json()["id"]
                    task = rs._tasks[run_id]
                    await asyncio.wait_for(entered.wait(), timeout=10)
                    control = f"/api/projects/research-sessions/{run_id}/control"
                    stopped = await client.post(control, json={"path": path, "action": "stop"})
                    assert stopped.status_code == 200, stopped.text
                    await asyncio.gather(task, return_exceptions=True)
                    before = rs._read(path, run_id)
                    assert before["status"] == "stopped"
                    accepted = 0 if pre_first_call else 2
                    assert before["calls_used"] == len(before["steps"]) == len(sends) == accepted
                    assert all(step["status"] == "completed" for step in before["steps"])

                    def ledger():
                        with cloud_research._transaction() as db:
                            return {
                                table: [
                                    tuple(row)
                                    for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")
                                ]
                                for table in (
                                    "jobs",
                                    "calls",
                                    "provider_attempts_v1",
                                    "provider_job_caps_v1",
                                )
                                if db.execute(
                                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                    (table,),
                                ).fetchone()
                            }

                    history = ledger()
                    for altered in (
                        replace(budget, call_limit=5),
                        replace(budget, token_limit=1000001),
                        replace(budget, cost_limit=Decimal("0.26")),
                        replace(budget, cost_scope="all_provider"),
                    ):
                        selected_budget = altered
                        denied = await client.post(control, json={"path": path, "action": "resume"})
                        assert denied.status_code == 400, denied.text
                        assert "Existing research budget changed" in denied.json()["error"]
                        assert rs._read(path, run_id) == before
                        assert run_id not in rs._tasks
                        assert len(sends) == accepted
                        assert ledger() == history

                    selected_budget = budget
                    resumed = True
                    response = await client.post(control, json={"path": path, "action": "resume"})
                    assert response.status_code == 200, response.text
                    task = rs._tasks[run_id]
                    await asyncio.wait_for(task, timeout=30)
                    final = rs._read(path, run_id)
                    assert final["status"] in {"ended", "completed"}
                    assert final["calls_used"] == len(sends) == len(set(sends)) == 4
                    assert len(final["artifacts"]) == 2
                    assert final["steps"][:accepted] == before["steps"]
                    assert final["artifacts"][: len(before["artifacts"])] == before["artifacts"]
                    after = ledger()
                    assert after["provider_job_caps_v1"] == history["provider_job_caps_v1"]
                    for table in ("calls", "provider_attempts_v1"):
                        for row in history.get(table, []):
                            assert row in after[table]
                    assert cloud_research.job_status(run_id) == "terminal"
                finally:
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

    async def test_registered_http_restart_before_first_call(self):
        await self._verify_registered_http_restart_budget(pre_first_call=True)

    async def test_registered_http_restart_after_settled_pair(self):
        await self._verify_registered_http_restart_budget(pre_first_call=False)


class RegisteredPaperAcceptance(SponsoredRouteTests):
    async def test_registered_paper_attempts_have_durable_distinct_receipts(self):
        await self.select()
        path = self.view.path
        project_id = self.view.project.id
        run_id = uuid4().hex
        project_collaboration.reserve_execution_run(
            path, "paper", run_id, 0, model="gpt-6.1-sol", thinking="high"
        )
        budget = ExecutionBudget(
            10, 100000, Decimal("0.25"), "metered", Limits(30, 100000, 100000, 1000)
        )
        async with self.registration.paper_lifecycle(
            self.browser,
            project_id=project_id,
            project_path=path,
            run_id=run_id,
            budget=budget,
        ) as resolve:
            with cloud_research._transaction() as db:
                marker = db.execute(
                    "SELECT * FROM admitted_auxiliary_jobs_v1 WHERE operation_id=?",
                    (run_id,),
                ).fetchone()
                assert marker is not None
                assert marker["owner"] == self.owner and marker["project_id"] == project_id
                assert marker["workspace_id"] == "workspace" and marker["kind"] == "paper"
                job_id = marker["job_id"]
                assert (
                    db.execute("SELECT status FROM jobs WHERE session_id=?", (job_id,)).fetchone()[
                        0
                    ]
                    == "running"
                )
            select = self.registration.paper_selection(self.browser)
            selection = await select(project_id, path)
            assert selection.connection_id == self.connection
            with cloud_research._transaction() as db:
                assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 0

            bindings: list[InferenceBinding] = []
            physical: list[str] = []

            async def route(candidate_id, candidate_path, schema):
                registered = await resolve(candidate_id, candidate_path, schema)
                binding = registered.binding
                bindings.append(binding)
                assert binding.operation_id == run_id and binding.project == project_id
                assert binding.owner == self.owner and binding.connection_id == self.connection
                assert (binding.family, binding.kind, binding.funding) == (
                    "openai",
                    "chatgpt_sponsored",
                    "sponsored",
                )
                assert (binding.model, binding.effort) == ("gpt-6.1-sol", "high")

                async def handle(request):
                    with cloud_research._transaction() as db:
                        detail = db.execute(
                            "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?",
                            (binding.attempt_id,),
                        ).fetchone()
                        call = db.execute(
                            "SELECT * FROM calls WHERE call_id=?", (binding.attempt_id,)
                        ).fetchone()
                        assert detail is not None and call is not None
                        assert detail["state"] == "intent" and call["status"] == "reserved"
                        assert call["session_id"] == job_id and call["workspace_id"] == "workspace"
                        assert detail["wire_sha"] == hashlib.sha256(request.content).hexdigest()
                        assert detail["wire_bytes"] == len(request.content)
                        assert detail["workspace_id"] == "workspace"
                        assert detail["job_id"] == job_id and detail["operation_id"] == run_id
                        for field in ("family", "kind", "funding", "model", "effort"):
                            assert detail[field] == getattr(binding, field)
                        evidence = db.execute(
                            "SELECT binding_json FROM provider_binding_evidence_v1 WHERE attempt_id=?",
                            (binding.attempt_id,),
                        ).fetchone()
                        assert evidence is not None
                        assert json.loads(evidence["binding_json"])["owner"] == self.owner
                    token = "fixture-provider-key-123456789"
                    assert request.headers["Authorization"] == f"Bearer {token}"
                    assert token.encode() not in request.content
                    physical.append(binding.attempt_id)
                    return httpx.Response(
                        200,
                        json={
                            "model": binding.model,
                            "status": "completed",
                            "output": [
                                {
                                    "type": "message",
                                    "content": [
                                        {
                                            "type": "output_text",
                                            "text": json.dumps(
                                                {
                                                    "paragraphs": ["Accepted section."],
                                                    "examples": [],
                                                }
                                            ),
                                        }
                                    ],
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

                return replace(registered, openai_transport=httpx.MockTransport(handle))

            with paper_inference.use_route(route), paper_inference.use_selection(select):
                for section in (1, 2):
                    usage: dict = {}
                    result, model = await papers._provider_structured(
                        {"section": section},
                        {},
                        {},
                        instructions="Write the requested section.",
                        schema_name="sigma_fixture_registered_section",
                        response_model=papers.LongSectionDraft,
                        project_id=project_id,
                        project_path_value=path,
                        max_output_tokens=1000,
                        usage_sink=usage,
                    )
                    assert isinstance(result, papers.LongSectionDraft)
                    assert result.paragraphs == ["Accepted section."]
                    binding = bindings[-1]
                    assert model == binding.model
                    assert (
                        usage["accepted_attempt"]
                        == paper_inference.PaperAttempt.from_binding(
                            binding, UsageObservation(100, 50, 0, 0)
                        ).metadata()
                    )
                    assert historical_binding(binding.attempt_id) == binding
                    with cloud_research._transaction() as db:
                        detail = db.execute(
                            "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?",
                            (binding.attempt_id,),
                        ).fetchone()
                        assert detail is not None and detail["state"] == "settled"
                        assert detail["conflict"] == 0
                        assert detail["charged_units"] == 750000
                        assert (detail["observed_input"], detail["observed_output"]) == (100, 50)
                        receipts = db.execute(
                            "SELECT * FROM provider_receipt_evidence_v1 WHERE attempt_id=?",
                            (binding.attempt_id,),
                        ).fetchall()
                        assert len(receipts) == 1
                        receipt = receipts[0]
                        assert receipt["state"] == "terminal" and receipt["invalid"] == 0
                        assert receipt["digest"] == detail["receipt_digest"]
                        assert (receipt["input_tokens"], receipt["output_tokens"]) == (100, 50)
                        call = db.execute(
                            "SELECT * FROM calls WHERE call_id=?", (binding.attempt_id,)
                        ).fetchone()
                        assert call is not None and call["status"] == "usage_estimated"
                        assert call["session_id"] == job_id and call["workspace_id"] == "workspace"
                        assert call["amount_usd"] == 750000 / cloud_research.USD_UNITS
                        assert call["token_reservation"] == 150
                        assert (call["input_tokens"], call["output_tokens"]) == (100, 50)
            assert physical == [binding.attempt_id for binding in bindings]
            assert len(set(physical)) == 2
            with cloud_research._transaction() as db:
                for table in (
                    "provider_attempts_v1",
                    "provider_binding_evidence_v1",
                    "provider_receipt_evidence_v1",
                    "calls",
                ):
                    assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 2
        with cloud_research._transaction() as db:
            assert (
                db.execute("SELECT status FROM jobs WHERE session_id=?", (job_id,)).fetchone()[0]
                == "terminal"
            )


class RegisteredProviderBoundaryTests(SponsoredRouteTests):
    async def test_explicit_unavailable_history_never_falls_back_to_sponsor(self):
        old_route = await self.select()
        old_lease = await old_route.authority.resolve(old_route.binding)
        app = FastAPI()
        app.include_router(self.registration.router())
        budget = ExecutionBudget(4, 100000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 50))
        research = self.registration.research_resolver(self.browser, budget)
        paper = self.registration.paper_selection(self.browser)
        with patch.object(cloud_auth, "_raw_session", return_value=self.raw):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost:9999"
            ) as client:
                historical: tuple[tuple[Literal["gemini", "chatgpt"], str], ...] = (
                    ("gemini", "formerly-authorized-gemini"),
                    ("chatgpt", "formerly-authorized-personal"),
                )
                for kind, historical_id in historical:
                    before = (await client.get("/api/ai/providers")).json()
                    # Seed a historical settings receipt, not current catalog or
                    # credential authority. Every subsequent read and route
                    # uses real registration with current account inventory.
                    saved = self.store.mutate(
                        self.owner,
                        self.browser.generation,
                        str(uuid4()),
                        action="select",
                        expected_revision=before["revision"],
                        connection_id=historical_id,
                        verified_connections={historical_id: kind},
                    )
                    self.assertEqual(saved["status"], "applied")
                    response = await client.get("/api/ai/providers")
                    self.assertEqual(response.status_code, 200)
                    inventory = response.json()
                    self.assertEqual(inventory["requested_connection_id"], historical_id)
                    self.assertIsNone(inventory["effective_connection_id"])
                    self.assertEqual(
                        inventory["unavailable_reason"], "explicit_connection_unavailable"
                    )
                    self.assertIn(
                        self.connection,
                        [
                            row["connection_id"]
                            for row in inventory["connections"]
                            if row["availability"] == "available"
                        ],
                    )
                    identity = scheduler.RoleIdentity(
                        self.view.path,
                        self.view.project.id,
                        self.run_id,
                        "strategy",
                        "investigator",
                        1,
                        uuid4().hex,
                    )
                    with self.assertRaisesRegex(
                        ValueError, "Select an authorized provider connection"
                    ):
                        await research(identity)
                    with self.assertRaisesRegex(
                        ValueError, "Select an authorized provider connection"
                    ):
                        await paper(self.view.project.id, self.view.path)
                    with self.assertRaisesRegex(
                        projects.ProjectError, "Saved provider selection changed"
                    ):
                        await old_route.authority.before_dispatch(
                            self.wire(old_route.binding), old_lease, "stale-selection"
                        )
                    with cloud_research._transaction() as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)
                    # An explicit user decision is required to switch payer.
                    response = await client.post(
                        "/api/ai/providers/select",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": inventory["revision"],
                            "connection_id": self.connection,
                        },
                        headers={"Origin": "http://localhost:9999"},
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["status"], "applied")
                    selected = await paper(self.view.project.id, self.view.path)
                    self.assertEqual(selected.connection_id, self.connection)
                    fresh = await research(identity)
                    self.assertEqual(fresh.binding.connection_id, self.connection)
                    self.assertEqual(fresh.binding.funding, "sponsored")
                    self.assertEqual(fresh.binding.attempt_id, identity.attempt_id)
                    with cloud_research._transaction() as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)


async def _denied(resolve, binding) -> bool:
    try:
        await resolve(binding)
    except ProjectError:
        return True
    return False


if __name__ == "__main__":
    asyncio.run(run())
    asyncio.run(run(interrupt=True))
    asyncio.run(run(clean_resume=True))
    asyncio.run(run(orchestrate=True))
    suite = unittest.TestSuite(
        [
            RegisteredResearchAcceptance(
                "test_registered_funded_portfolio_accepts_and_settles_roles"
            ),
            RegisteredResearchHTTPAcceptance(
                "test_registered_http_start_and_duplicate_use_one_funded_worker"
            ),
            RegisteredResearchHTTPAcceptance("test_registered_http_restart_before_first_call"),
            RegisteredResearchHTTPAcceptance("test_registered_http_restart_after_settled_pair"),
            RegisteredProviderBoundaryTests(
                "test_explicit_unavailable_history_never_falls_back_to_sponsor"
            ),
            RegisteredPaperAcceptance(
                "test_registered_paper_attempts_have_durable_distinct_receipts"
            ),
        ]
    )
    if not unittest.TextTestRunner().run(suite).wasSuccessful():
        raise SystemExit(1)
