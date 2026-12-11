"""Registered reference compiler acceptance, offline transport and real settlement."""

import json
import unittest
from contextlib import contextmanager
from unittest.mock import patch

import httpx
import test_provider_research_auxiliary_registration_1340 as auxiliary_fixture

from sigma import (
    cloud_research,
    projects,
)
from sigma import (
    research_admitted_compiler as compiler_service,
)
from sigma import (
    research_reference_compiler as compiler,
)
from sigma import (
    research_sessions as rs,
)
from sigma.inference_adapter import dispatch_openai
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_registration import ProviderRegistration
from sigma.provider_research_auxiliary import ResearchAuxiliaryIntent


class RegisteredCompilerTests(unittest.IsolatedAsyncioTestCase):
    view: projects.ProjectView
    run_id: str
    registration: ProviderRegistration
    browser: BrowserAuthority
    owner: str

    asyncSetUp = auxiliary_fixture.RegisteredAuxiliaryTests.asyncSetUp
    select = auxiliary_fixture.RegisteredAuxiliaryTests.select
    _prepare = auxiliary_fixture.RegisteredAuxiliaryTests._prepare

    async def test_registered_compiler_exact_proof_and_replay(self):
        _, jobs, record = await self._prepare()
        path = self.view.path
        frozen = {"sources": [{"id": "method", "title": "Method"}], "sha256": "fixture"}
        record.update(
            status="running",
            session_number=1,
            research_method_sources=frozen,
            reference_compilation={
                "version": compiler.VERSION,
                "status": "pending",
                "source_sha256": frozen["sha256"],
                "attempts": [],
            },
            steps=[],
        )
        rs._save(path, record)
        sends = []

        async def handler(request):
            sends.append(request)
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "model": "gpt-6.1-sol",
                    "output": [
                        {
                            "type": "message",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": json.dumps(
                                        {
                                            "guidance": "Check boundary conditions.",
                                            "selected_source_ids": ["method"],
                                            "omitted_source_ids": [],
                                            "rationale": "Relevant.",
                                        }
                                    ),
                                }
                            ],
                        }
                    ],
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 10,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens_details": {"reasoning_tokens": 0},
                    },
                },
            )

        async def adapter(prepared, **kwargs):
            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        locked = False
        actual_lock = compiler_service.project_write_lock
        actual_settlement = jobs.auxiliary_settlement

        @contextmanager
        def checked_lock(*args, **kwargs):
            nonlocal locked
            with actual_lock(*args, **kwargs):
                locked = True
                try:
                    yield
                finally:
                    locked = False

        def checked_settlement(*args, **kwargs):
            self.assertFalse(
                locked, "Settlement must not acquire auth under the project write lock"
            )
            return actual_settlement(*args, **kwargs)

        with (
            patch.object(rs, "methodology_digest", return_value="fixture"),
            patch.object(rs, "retrieval_readiness_errors", return_value=[]),
            patch("sigma.research_auxiliary_ingress.dispatch_openai", side_effect=adapter),
            patch.object(compiler_service, "project_write_lock", side_effect=checked_lock),
            patch.object(jobs, "auxiliary_settlement", side_effect=checked_settlement),
        ):
            digest = await compiler_service.ensure_registered_compilation(
                path, self.run_id, jobs=jobs
            )
            self.assertIsNotNone(digest)
            saved = rs._read(path, self.run_id)
            stage = saved["reference_compilation"]
            self.assertEqual(stage["status"], "completed")
            self.assertEqual(len(sends), 1)
            self.assertEqual(
                await compiler_service.ensure_registered_compilation(path, self.run_id, jobs=jobs),
                digest,
            )
            entry = stage["attempts"][0]
            observation = entry["inference_observation"]
            intent = ResearchAuxiliaryIntent(
                path,
                saved["project_id"],
                self.run_id,
                stage["admitted_task_id"],
                stage["admitted_attempt_id"],
                "reference_compiler",
                stage["admitted_context_sha256"],
            )
            altered = {
                **observation,
                "usage": {**observation["usage"], "reasoning_output_tokens": 1},
            }
            self.assertFalse(compiler_service.registered_auxiliary_settled(jobs, intent, altered))
            stage["guidance"] = "Changed after acceptance."
            with self.assertRaisesRegex(projects.ProjectError, "Closed admitted reference"):
                rs._save(path, saved)
            with cloud_research._transaction() as db:
                db.execute(
                    "UPDATE provider_attempts_v1 SET conflict=1 WHERE attempt_id=?",
                    (intent.attempt_id,),
                )
            with self.assertRaisesRegex(projects.ProjectError, "proof changed"):
                await compiler_service.ensure_registered_compilation(path, self.run_id, jobs=jobs)
            self.assertEqual(len(sends), 1)
        jobs.finish(path, {**record, "status": "interrupted"})


if __name__ == "__main__":
    unittest.main()
