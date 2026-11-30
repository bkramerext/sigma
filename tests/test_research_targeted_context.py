"""Question-specific context and peer isolation tests."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import httpx
from provider_replay import synthetic_transport
from research_sessions_part1 import (
    investigation,
    provider_response,
    setup,
    skeptic,
    wait_for,
)

from sigma import research_sessions as sessions
from sigma.projects import create_strategy
from sigma.research_targeted_context import select_prior_findings, targeted_peer_candidates


def artifact(identifier, strategy, text, sequence, **overrides):
    return {
        "id": identifier,
        "strategy_id": strategy,
        "project_id": "project",
        "session_id": "session",
        "sequence": sequence,
        "claim_or_question": text,
        "method": text,
        "assumptions": ["finite domain"],
        "evidence_status": "unverified",
        **overrides,
    }


class TargetedContextTests(unittest.TestCase):
    def test_relevance_not_latest_peer_and_scope(self):
        local = artifact("own", "a", "spectral determinant", 1)
        relevant = artifact("relevant", "b", "spectral determinant", 2)
        unrelated = artifact("unrelated", "b", "combinatorial coloring", 3)
        contradictory = artifact(
            "contradiction",
            "c",
            "spectral determinant counterexample",
            4,
            coordinator_decision="stop_decisive_counterexample",
        )
        foreign = artifact("foreign", "c", "spectral determinant", 5, project_id="other")
        duplicates = [
            artifact("ambiguous", "b", "spectral determinant", 6),
            artifact("ambiguous", "c", "spectral determinant", 7),
        ]
        rows = [relevant, unrelated, contradictory, foreign, *duplicates]
        record = {
            "id": "session",
            "project_id": "project",
            "strategy_runs": [{"strategy_id": name} for name in ("a", "b", "c")],
            "artifacts": [local, *rows],
        }
        eligible = targeted_peer_candidates(record, "a", rows)
        self.assertEqual(
            [row["id"] for row in eligible], ["relevant", "unrelated", "contradiction"]
        )
        selected, omitted = sessions._select_peer_artifacts(
            eligible,
            query="spectral determinant",
            receiving_strategy_id="a",
            receiving_artifacts=[local],
            targeted=True,
        )
        self.assertEqual([row["id"] for row in selected], ["relevant", "contradiction"])
        self.assertEqual(omitted, ["unrelated"])
        legacy, _ = sessions._select_peer_artifacts(eligible, query="spectral determinant")
        self.assertIn("unrelated", [row["id"] for row in legacy])

    def test_prior_scope_material_history_and_explicit_approval(self):
        rows = [
            artifact("latest", "a", "unrelated latest", 4),
            artifact("relevant", "a", "spectral determinant", 3),
            artifact("required", "a", "necessary premise", 2),
            artifact("unrelated", "a", "coloring", 1),
            artifact("foreign", "b", "spectral determinant", 5),
            artifact("approved", "b", "independent derivation", 6),
        ]
        selected, omitted, excluded = select_prior_findings(
            rows,
            receiving_strategy="a",
            question="spectral determinant",
            required_ids={"required", "foreign"},
            approved_ids={"approved"},
        )
        self.assertEqual(
            [row["id"] for row in selected], ["latest", "relevant", "required", "approved"]
        )
        self.assertEqual(omitted, ["unrelated"])
        self.assertEqual(excluded, 1)

    def test_own_latest_retained_but_unrelated_optional_history_not_replayed(self):
        rows = [
            artifact("relevant", "a", "spectral determinant", 1),
            artifact("unrelated", "a", "combinatorial coloring", 2),
            artifact("latest", "a", "integral transform", 3),
        ]
        selected, manifest = sessions._select_context_artifacts(
            rows, "investigator", None, [], query="spectral determinant", targeted=True
        )
        self.assertEqual([row["id"] for row in selected], ["relevant", "latest"])
        self.assertEqual(manifest["omitted_count"], 1)
        self.assertEqual(manifest["policy_version"], "targeted-v1")


class TargetedWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_three_strategies_send_relevant_peer_not_unrelated_latest(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "targeted.sigma"
            view, first, credential, config = await setup(path)
            second = create_strategy(
                path, "Spectral route", "Examine spectral determinant."
            ).project.strategies[-1]
            third = create_strategy(
                path, "Coloring route", "Examine combinatorial coloring."
            ).project.strategies[-1]
            strategies = [first, second, third]
            sessions.save_limits(
                str(path),
                {
                    **sessions.NEW_DEFAULT_LIMITS,
                    "research_rounds": 1,
                    "turns_per_round": 2,
                    "model_calls": 4,
                    "maximum_input_tokens_per_session": 600_000,
                    "maximum_estimated_cost_usd": 10.0,
                },
            )
            topic = {
                first.id: "spectral determinant",
                second.id: "spectral determinant",
                third.id: "combinatorial coloring",
            }
            requests = {}

            async def handler(request):
                payload = json.loads(request.content)
                context = json.loads(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                cycle = context["cycle"]
                strategy = context["strategy"]["id"]
                requests[(strategy, role, cycle)] = (context, request.content)
                if role == "investigator":
                    output = investigation(cycle)
                    output["claim"] = f"Candidate {topic[strategy]} relation"
                    output["method"] = f"Analyze {topic[strategy]} under the saved assumptions"
                else:
                    output = skeptic(cycle)
                    output["next_question"] = f"Test {topic[strategy]} with a fresh boundary case"
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_CONTEXT_POLICY": "targeted-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                        "SIGMA_OBLIGATION_ATTENTION": "legacy-v1",
                    },
                ),
                synthetic_transport(credential, config, handler),
            ):
                started = await sessions.start_session(
                    str(path),
                    first.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    strategy_ids=[item.id for item in strategies],
                )
                await wait_for(path, started["id"])
                saved = sessions._read(str(path), started["id"])
            self.assertEqual(saved["targeted_context_version"], "targeted-v1")
            self.assertEqual(saved["supervisor_ceiling_calls"], 0)
            self.assertEqual(saved["status"], "ended", saved.get("message"))
            self.assertEqual(len(saved["artifacts"]), 6)
            self.assertEqual(len(requests), 12)
            context, encoded = requests[(first.id, "investigator", 2)]
            peers = context["other_strategy_evidence"]
            self.assertEqual({row["strategy_id"] for row in peers}, {second.id})
            self.assertTrue(
                all(
                    row["approval_status"] == "peer_work_not_researcher_approved_transfer"
                    for row in peers
                )
            )
            self.assertEqual(context["problem"], "A bounded mathematical question")
            self.assertIn("spectral determinant", context["question"])
            self.assertIn("current_peer_access", context)
            self.assertLessEqual(len(encoded), sessions._agent_wire_guard_bytes(saved))
            step = next(
                row
                for row in saved["steps"]
                if row["strategy_id"] == first.id
                and row["role"] == "investigator"
                and row["cycle"] == 2
            )
            self.assertEqual(step["provider_input_audit"]["request_body_bytes"], len(encoded))


if __name__ == "__main__":
    unittest.main()
