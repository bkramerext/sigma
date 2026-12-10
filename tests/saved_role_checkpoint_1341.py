"""Offline B2 saved-role ingress to B3 paper checkpoint and B4 payer transfer.

The scheduler commits the returned domain output in this fixture; this does not
certify its production registration or Vertex research-role dispatch.
"""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import httpx
import httpx2
from research_sessions_part1 import investigation, provider_response, skeptic
from test_inference_vertex_1337 import CAPABILITY
from test_provider_admission_1340 import AdmissionTests

from sigma import cloud_research, paper_inference, papers, project_transfer, research_role_ingress
from sigma import research_sessions as rs
from sigma.inference_adapter import CredentialLease, InferenceBinding, Limits, dispatch_openai
from sigma.projects import ProjectError, initialize_project, inspect_project
from sigma.provider_admission import AdmissionPolicy, DurableAttemptAuthority, historical_binding


async def run() -> None:
    ledger = AdmissionTests()
    ledger.setUp()
    try:
        with (
            TemporaryDirectory(prefix="sigma-saved-role-") as directory,
            patch.object(cloud_research, "_positive_int", return_value=1_000_000),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy research auth")),
            patch.object(papers.login_activity, "require_execution_access"),
            patch.object(
                papers,
                "_paper_connection_at_dispatch",
                side_effect=AssertionError("Legacy paper auth"),
            ),
        ):
            source = Path(directory) / "source.sigma"
            view = initialize_project(source, "Portable roles", "A bounded question")
            package, snapshot_sha = papers._snapshot(view.path)
            operation = str(uuid4())
            record = {
                "id": operation,
                "project_id": view.project.id,
                "project_path": view.path,
                "session_number": 1,
                "status": "running",
                "inference_admission_version": 1,
                "model": "historical-model",
                "reasoning_effort": "low",
                "mode": "chatgpt",
                "steps": [],
                "artifacts": [],
            }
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
                model="gpt-6-luna",
            )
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
            physical: list[str] = []

            def credential(binding):
                token = "private-fixture-credential-" + binding.attempt_id
                if binding.family == "vertex":
                    return {"access_token": token}
                return {"mode": "api_key", "status": "connected", "token": token}

            async def resolve(binding):
                if binding != selected or binding.owner != ledger.workspace.verified_subject:
                    raise ProjectError("Former provider unavailable")
                return CredentialLease(binding, credential(binding))

            @asynccontextmanager
            async def fence(wire, lease):
                assert wire.binding == lease.binding == selected
                assert dict(lease.credential) == credential(selected)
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
                )

            authority = DurableAttemptAuthority(resolve, fence)

            def verify_wire(binding, request):
                row, projection = ledger.rows(binding.attempt_id)
                assert row["state"] == "intent" and projection["status"] == "reserved"
                assert row["wire_bytes"] == len(request.content)
                assert row["workspace_id"] == ledger.workspace.workspace_id
                assert "private-fixture-credential-" not in request.content.decode()
                physical.append(binding.attempt_id)

            async def role_transport(prepared, *, limits, authority):
                binding = prepared.admission.binding

                async def handler(request):
                    verify_wire(binding, request)
                    payload = json.loads(request.content)
                    assert payload["model"] == binding.model
                    assert "historical-model" not in payload["input"]
                    assert "previous_response_id" not in payload
                    if binding == second:
                        assert investigation(1)["claim"] in payload["input"]
                    response = provider_response(
                        investigation(1) if binding == first else skeptic(1)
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
                )

            async def role(binding, name, context):
                nonlocal selected
                selected = binding
                step = {
                    "id": binding.attempt_id,
                    "role": name,
                    "status": "running",
                    "inference_admission_version": 1,
                    "semantic_checkpoint": research_role_ingress.semantic_checkpoint(
                        record, name, context
                    ),
                }
                record["steps"].append(step)
                rs._save(view.path, record)
                route = research_role_ingress.ResearchRoleRoute(
                    binding, authority, Limits(20, 500_000, 1_000_000, 1000)
                )
                with patch.object(research_role_ingress, "dispatch_openai", role_transport):
                    result = await research_role_ingress.dispatch_saved_role(
                        view.path, name, context, route
                    )
                detail, _ = ledger.rows(binding.attempt_id)
                assert detail["wire_sha"] == result.wire_sha256
                assert detail["state"] == "settled"
                assert result.usage_status == "measured"
                # Fixture commits the returned domain result, not the scheduler.
                step.update(
                    status="completed",
                    output=result.output,
                    provenance=result.provenance,
                    wire_sha256=result.wire_sha256,
                )
                rs._save(view.path, record)
                return result.output

            claim = await role(first, "investigator", {"objective": "A bounded question"})
            original = ledger.rows(first.attempt_id)
            review = await role(
                second,
                "skeptic",
                {"objective": "A bounded question", "investigator_output": claim},
            )
            review_row = ledger.rows(second.attempt_id)
            assert await _denied(resolve, first)
            record["status"] = "stopped"
            rs._save(view.path, record)
            selected = writer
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
            recipient = Path(directory) / "recipient.sigma"
            project_transfer.import_project(payload, recipient)
            recipient_id = inspect_project(recipient).project.id
            assert recipient_id != writer.project
            imported = rs._all(str(recipient))[0]
            assert imported["source_session_id"] == operation
            assert imported["steps"] == record["steps"]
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
            assert papers._rebind_paper_checkpoint_provider(
                copied, "b" * 64, "recipient-model", "medium"
            )
            papers._save_work(str(recipient), copied)
            reopened = papers._load_work(str(recipient))
            assert reopened is not None
            assert reopened["section_drafts"] == checkpoint["section_drafts"]
            assert reopened["provider_calls_total"] == 1
            assert ledger.rows(first.attempt_id) == original
            assert ledger.rows(second.attempt_id) == review_row
            assert ledger.rows(writer.attempt_id) == writer_row
            assert physical == [first.attempt_id, second.attempt_id, writer.attempt_id]
            print("PASS saved-role B2 ingress, B3 Vertex checkpoint, B4 ledger and owner transfer")
            print("NOT COVERED: migrated scheduler, Vertex research role or production authority")
    finally:
        ledger.doCleanups()


async def _denied(resolve, binding) -> bool:
    try:
        await resolve(binding)
    except ProjectError:
        return True
    return False


if __name__ == "__main__":
    asyncio.run(run())
