"""Cross-lane offline acceptance: actual paper ingress + actual B4 SQLite ledger.

The fixture supplies authorization, provider wire replies and an isolated ledger
workspace. It is not evidence of a production credential fence or B2 migration.
Run only once paper_inference and provider_admission have landed together.
"""

import asyncio
import importlib
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
import httpx2
from pydantic import BaseModel

from sigma import cloud_research, papers, project_transfer, research_sessions
from sigma.inference_adapter import (
    AttemptReceipt,
    CredentialLease,
    InferenceBinding,
    UsageObservation,
)
from sigma.projects import ProjectError, inspect_project


class Finding(BaseModel):
    result: str


async def _integrated_paper(source: Path) -> None:
    admission = importlib.import_module("sigma.provider_admission")
    paper = importlib.import_module("sigma.paper_inference")
    fixture_module = importlib.import_module("test_provider_admission_1340")
    vertex_fixture = importlib.import_module("test_inference_vertex_1337")
    paper_fixture = importlib.import_module("papers_part1")
    ledger = fixture_module.AdmissionTests()
    ledger.setUp()
    try:
        with (
            TemporaryDirectory(prefix="sigma-integrated-portability-") as directory,
            patch.object(cloud_research, "_positive_int", return_value=1_000_000),
            patch.object(papers.login_activity, "require_execution_access"),
            patch.object(
                papers,
                "_paper_connection_at_dispatch",
                side_effect=AssertionError("Legacy credential fallback"),
            ),
        ):
            root = Path(directory)
            project = inspect_project(source).project
            saved = research_sessions._all(str(source))[0]
            assert saved["status"] == "stopped"
            assert len(saved["artifacts"]) == 6
            accepted_steps = [row for row in saved["steps"] if row["status"] == "completed"]
            assert len(accepted_steps) == 16
            claim_step = next(row for row in accepted_steps if row["role"] == "investigator")
            claim = claim_step["output"]["claim"]
            assert isinstance(claim, str) and claim
            original_attempts = {
                row["attempt_id"]: row["provider_input_audit"]["request_body_sha256"]
                for row in saved["steps"]
                if row.get("attempt_id")
                and row.get("provider_input_audit", {}).get("request_body_sha256")
            }
            assert original_attempts
            with ledger.transaction() as db:
                db.execute("UPDATE jobs SET project_id=? WHERE session_id='job'", (project.id,))
            first = InferenceBinding(
                owner="owner",
                project=project.id,
                operation_id="paper-operation",
                attempt_id="review",
                connection_id="former-openai",
                family="openai",
                kind="chatgpt_sponsored",
                funding="sponsored",
                inference_principal="former-account",
                billing_project=None,
                location=None,
                authorization_generation="first-generation",
                model="gpt-6.1-sol",
                effort="high",
            )
            second = replace(
                first,
                attempt_id="write",
                connection_id="vertex-connection",
                family="vertex",
                kind="gemini",
                funding="google_project",
                inference_principal="google-account",
                billing_project="fixture-project",
                location="global",
                authorization_generation="second-generation",
                model=vertex_fixture.BINDING.model,
            )
            uncertain = replace(first, attempt_id="interrupted")
            current: dict[str, tuple[InferenceBinding, dict[str, str]]] = {}
            physical: list[str] = []
            accepted: list[str] = [claim]
            job = "job"

            def select(binding: InferenceBinding) -> None:
                current.clear()
                token = "SYNTHETIC-SECRET-" + binding.connection_id
                credential = (
                    {"access_token": token}
                    if binding.family == "vertex"
                    else {"mode": "api_key", "status": "connected", "token": token}
                )
                current[binding.connection_id] = (binding, credential)

            async def resolve_credential(binding: InferenceBinding) -> CredentialLease:
                selected = current.get(binding.connection_id)
                if (
                    selected is None
                    or selected[0] != binding
                    or binding.owner != ledger.workspace.verified_subject
                ):
                    raise ProjectError("Former provider unavailable")
                return CredentialLease(binding, selected[1])

            @asynccontextmanager
            async def fence(wire: Any, lease: CredentialLease):
                selected = current.get(wire.binding.connection_id)
                if selected is None or selected[0] != wire.binding or lease.binding != selected[0]:
                    raise ProjectError("Fixture authorization changed")
                assert dict(lease.credential) == selected[1]
                yield admission.AdmissionPolicy(
                    job,
                    ledger.workspace.workspace_id,
                    wire.body_bytes + 256,
                    wire.output_limit,
                    20,
                    100_000,
                    Decimal(10),
                    ledger.tariff,
                    True,
                    session_generation="fixture-session-" + ledger.workspace.verified_subject,
                )

            authority = admission.DurableAttemptAuthority(resolve_credential, fence)

            def assert_wire(binding: InferenceBinding, request: Any) -> None:
                row, projection = ledger.rows(binding.attempt_id)
                assert row["state"] == "intent" and projection["status"] == "reserved"
                assert row["model"] == binding.model and row["funding"] == binding.funding
                assert row["wire_bytes"] == len(request.content)
                assert "SYNTHETIC-SECRET" not in request.content.decode()
                assert request.headers["authorization"] == (
                    "Bearer SYNTHETIC-SECRET-" + binding.connection_id
                )
                physical.append(binding.attempt_id)

            async def stage(
                binding: InferenceBinding, result: str, path: Path, *, lose: bool = False
            ) -> str:
                async def openai(request: httpx.Request) -> httpx.Response:
                    assert_wire(binding, request)
                    assert request.url.host == "api.openai.com"
                    body = json.loads(request.content)
                    assert all(item in body["input"] for item in accepted)
                    assert "previous_response_id" not in body
                    if lose:
                        raise httpx.ReadError("Fixture lost response", request=request)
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
                                            "text": json.dumps({"result": result}),
                                        }
                                    ],
                                }
                            ],
                            "usage": {
                                "input_tokens": 50,
                                "output_tokens": 20,
                                "input_tokens_details": {"cached_tokens": 0},
                                "output_tokens_details": {"reasoning_tokens": 0},
                            },
                        },
                    )

                async def vertex(request: httpx2.Request) -> httpx2.Response:
                    assert_wire(binding, request)
                    assert request.url.host == "aiplatform.googleapis.com"
                    body = request.content.decode()
                    assert all(item in body for item in accepted)
                    assert "former-account" not in body
                    return httpx2.Response(
                        200,
                        json={
                            "responseId": "fixture-vertex",
                            "modelVersion": binding.model,
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [{"text": json.dumps({"result": result})}],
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

                async def route(project_id, project_path, schema_name):
                    assert project_id == binding.project
                    assert project_path == str(path)
                    assert schema_name == "sigma_fixture_portability"
                    return paper.PaperRoute(
                        binding,
                        authority,
                        replace(vertex_fixture.CAPABILITY, connection_id=binding.connection_id)
                        if binding.family == "vertex"
                        else None,
                        openai_transport=httpx.MockTransport(openai),
                        vertex_transport=httpx2.MockTransport(vertex),
                    )

                with paper.use_route(route):
                    answer, model = await papers._provider_structured(
                        {"accepted_evidence": list(accepted), "objective": "Continue research"},
                        {},
                        {"model": first.model, "reasoning_effort": first.effort},
                        instructions="Use only the accepted semantic evidence.",
                        schema_name="sigma_fixture_portability",
                        response_model=Finding,
                        max_output_tokens=1000,
                        project_id=binding.project,
                        project_path_value=str(path),
                    )
                assert model == binding.model
                assert isinstance(answer, Finding)
                return answer.result

            select(first)
            accepted.append(await stage(first, "Accepted review", source))
            original = ledger.rows(first.attempt_id)
            assert original[0]["state"] == "settled" and original[1]["amount_usd"] > 0
            select(uncertain)
            try:
                await stage(uncertain, "", source, lose=True)
            except httpx.ReadError:
                pass
            else:
                raise AssertionError("Ambiguous response was accepted")
            held = ledger.rows(uncertain.attempt_id)
            assert held[0]["state"] == "unknown" and held[0]["held_units"] > 0
            assert held[1]["status"] == "unknown"
            assert held[1]["token_reservation"] > 0
            try:
                await stage(uncertain, "", source, lose=True)
            except cloud_research.CloudResearchUnavailable:
                pass
            else:
                raise AssertionError("Ambiguous attempt replayed")
            assert ledger.rows(uncertain.attempt_id) == held

            select(second)
            stale = replace(first, attempt_id="old-provider-pin")
            try:
                await stage(stale, "", source)
            except ProjectError:
                pass
            else:
                raise AssertionError("Historical provider pin reached execution")
            accepted.append(await stage(second, "Accepted section", source))
            vertex_rows = ledger.rows(second.attempt_id)
            assert vertex_rows[0]["state"] == "settled"
            assert vertex_rows[0]["charged_units"] > 0 and vertex_rows[1]["amount_usd"] == 0
            assert ledger.rows(first.attempt_id) == original
            assert ledger.rows(uncertain.attempt_id) == held
            assert admission.historical_binding(first.attempt_id) == first
            assert admission.historical_binding(uncertain.attempt_id) == uncertain
            assert admission.historical_binding(second.attempt_id) == second

            # Save a fixture manuscript using the real paper storage and bundle
            # APIs. The stage outputs above are actual validated ingress outputs;
            # this is not the full long-paper generation pipeline.
            draft = paper_fixture.draft(ref="project:" + project.id).model_dump()
            draft["sections"][0]["paragraphs"] = list(accepted)
            paper_id = uuid4().hex
            record = {
                "schema_version": 1,
                "paper_id": paper_id,
                "project_id": project.id,
                "created_at": "2026-12-10T00:00:00+00:00",
                "snapshot_sha256": "a" * 64,
                "draft": draft,
                "generation": {"model": second.model},
                "validation_warnings": [],
            }
            pdf = Path("tests/fixtures/sigma-valid-sample-paper.pdf").read_bytes()
            papers._save(str(source), record, pdf)
            payload = json.loads(project_transfer.export_project(source))
            decoded = project_transfer.decode_bundle(payload)
            for raw in decoded.values():
                assert b"SYNTHETIC-SECRET-" not in raw
                assert b"former-account" not in raw
                assert b"first-generation" not in raw
                assert b"fixture-session-owner" not in raw
                assert b"fixture-token" not in raw
            recipient = root / "recipient.sigma"
            project_transfer.import_project(payload, recipient)
            recipient_id = inspect_project(recipient).project.id
            assert recipient_id != project.id
            imported = research_sessions._all(str(recipient))[0]
            assert imported["id"] != saved["id"]
            assert imported["source_session_id"] == saved["id"]
            assert imported["project_id"] == recipient_id
            assert imported["status"] == "stopped"
            assert len(imported["artifacts"]) == len(saved["artifacts"])
            imported_accepted = [row for row in imported["steps"] if row["status"] == "completed"]
            assert len(imported_accepted) == len(accepted_steps)
            imported_attempts = {
                row["attempt_id"]: row["provider_input_audit"]["request_body_sha256"]
                for row in imported["steps"]
                if row.get("attempt_id")
                and row.get("provider_input_audit", {}).get("request_body_sha256")
            }
            assert imported_attempts == original_attempts
            imported_claim = next(
                row["output"]["claim"] for row in imported["steps"] if row["id"] == claim_step["id"]
            )
            assert imported_claim == claim
            exported = project_transfer.decode_bundle(
                json.loads(project_transfer.export_project(recipient))
            )
            manuscripts = [
                json.loads(raw)
                for name, raw in exported.items()
                if name.endswith(".json")
                and "generated_papers/" in name
                and "draft" in json.loads(raw)
            ]
            matching = [
                manuscript["draft"]["sections"][0]["paragraphs"]
                for manuscript in manuscripts
                if manuscript["draft"]["sections"][0]["paragraphs"] == accepted
            ]
            assert len(matching) == 1
            # Rebuild recipient semantic input from the imported artifact, not
            # from the original in-memory provider history.
            accepted[:] = matching[0]

            # Cross-owner import creates no recipient liability. Historical
            # sender claims remain private, even with an exact attempt ID.
            current.clear()
            ledger.workspace.workspace_id = "recipient-workspace"
            ledger.workspace.verified_subject = "recipient-owner"
            assert admission.historical_binding(first.attempt_id) is None
            assert admission.historical_binding(uncertain.attempt_id) is None
            # A foreign recipient must not release the source's unknown hold
            # or alter an already settled claim, even with its exact claim ID.
            forged_terminal = AttemptReceipt("terminal", UsageObservation(1, 1, 0, 0), 200)
            for sender_binding, sender_row in ((first, original), (uncertain, held)):
                try:
                    admission.finish_intent(
                        sender_binding, forged_terminal, sender_row[0]["claim_id"]
                    )
                except cloud_research.CloudResearchUnavailable:
                    pass
                else:
                    raise AssertionError("Recipient settled the sender's original claim")
                assert ledger.rows(sender_binding.attempt_id) == sender_row
            with ledger.transaction() as db:
                assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 3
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
            returned = replace(
                first,
                owner="recipient-owner",
                project=recipient_id,
                operation_id="recipient-paper-operation",
                attempt_id="recipient-write",
                connection_id="recipient-openai",
                inference_principal="recipient-account",
                authorization_generation="third-generation",
            )
            select(returned)
            accepted.append(await stage(returned, "Accepted recipient result", recipient))
            assert ledger.rows(returned.attempt_id)[0]["state"] == "settled"
            assert admission.historical_binding(returned.attempt_id) == returned
            assert admission.historical_binding(second.attempt_id) is None
            with ledger.transaction() as db:
                assert (
                    db.execute(
                        "SELECT COUNT(*) FROM calls WHERE workspace_id='recipient-workspace'"
                    ).fetchone()[0]
                    == 1
                )
                assert (
                    db.execute(
                        "SELECT COUNT(*) FROM calls WHERE workspace_id='workspace'"
                    ).fetchone()[0]
                    == 3
                )
            assert ledger.rows(first.attempt_id) == original
            assert ledger.rows(uncertain.attempt_id) == held
            assert ledger.rows(second.attempt_id) == vertex_rows
            assert physical == ["review", "interrupted", "write", "recipient-write"]
            print(
                "PASS actual saved research + paper ingress + cross-owner durable ledger transfer"
            )
            print(
                "NOT COVERED: migrated persistent B2 dispatch, full paper workflow, production authority"
            )
    finally:
        ledger.doCleanups()


async def integrated_paper() -> None:
    # Seed real persisted accepted pairs with the existing deterministic legacy
    # scheduler fixture before installing the independent cloud ledger mocks.
    # This exercises accepted research history, not migrated B2 dispatch.
    from research_sessions_part4 import test_resume_saved_pending_pair_after_import

    with TemporaryDirectory(prefix="sigma-source-research-") as directory:
        source = Path(directory) / "source.sigma"
        await test_resume_saved_pending_pair_after_import(source)
        await _integrated_paper(source)


if __name__ == "__main__":
    asyncio.run(integrated_paper())
