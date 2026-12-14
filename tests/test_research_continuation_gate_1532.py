"""Continuation must not inherit old execution or uncertain provider authority."""

import unittest
from copy import deepcopy
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from sigma.cloud_research import USD_UNITS
from sigma.inference_adapter import UsageObservation
from sigma.projects import ProjectError
from sigma.research_admitted_compiler import _result_digest
from sigma.research_admitted_curation import _digest
from sigma.research_continuation_gate import require_clean_attempt_history
from sigma.research_history_lineage import history_origins, rekeyed_origin, root_project_id
from sigma.research_original_accounting import settlement_projection
from sigma.research_role_ingress import VERSION


def _source():
    return {
        "id": "current-session",
        "project_id": "project",
        "idempotency_key": "original-key",
        "steps": [{"id": "role", "status": "completed"}],
        "supervisor_reviews": [],
        "obligation_curation_attempts": [],
        "reference_compilation": {"status": "disabled", "attempts": []},
    }


class ContinuationGateTests(unittest.TestCase):
    def test_original_accounting_projection_separates_funding_and_unknown(self):
        usage = UsageObservation(20, 10, 5, None)
        attempts = []
        for identifier, family, funding, charge, liability in (
            ("p", "openai", "personal", None, None),
            ("s", "openai", "sponsored", USD_UNITS, 2 * USD_UNITS),
            ("g", "vertex", "google_project", 2 * USD_UNITS, 3 * USD_UNITS),
        ):
            settlement = SimpleNamespace(
                attempt_id=identifier,
                family=family,
                model="original-model",
                effort="high",
                funding=funding,
                usage=usage,
                charged_units=charge,
                reserved_liability_units=liability,
                claim_id="private-claim",
                wire_sha256="private-wire",
            )
            attempts.append(SimpleNamespace(settlement=settlement, auxiliary_purpose=None))
        proof = SimpleNamespace(clean=True, attempts=attempts)
        report = settlement_projection(cast(Any, proof))
        self.assertEqual(report["verified_metered_estimate_usd"], 3)
        self.assertEqual(report["sum_original_metered_reservations_usd"], 5)
        self.assertIsNone(report["subscription_monetary_cost_usd"])
        self.assertEqual(report["attempts"][0]["funding"], "personal")
        self.assertIsNone(report["attempts"][0]["original_metered_estimate_usd"])
        self.assertEqual(report["attempts"][2]["usage"], asdict(usage))
        self.assertNotIn("private-claim", str(report))
        self.assertNotIn("private-wire", str(report))
        attempts[2].settlement.reserved_liability_units = None
        self.assertIsNone(
            settlement_projection(cast(Any, proof))["sum_original_metered_reservations_usd"]
        )
        for unavailable in (None, SimpleNamespace(clean=False, attempts=attempts)):
            report = settlement_projection(cast(Any, unavailable))
            self.assertEqual(report["status"], "unverified")
            self.assertEqual(report["attempts"], [])
            self.assertIsNone(report["verified_metered_estimate_usd"])

    def test_explicit_unknown_attempts_block_even_completed_history(self):
        cases = (
            {"steps": [{"id": "role", "status": "completed", "attempt_status": "unknown"}]},
            {
                "supervisor_reviews": [
                    {"id": "review", "status": "failed", "attempt_status": "unknown"}
                ]
            },
            {"reference_compilation": {"status": "interrupted", "usage_status": "unknown"}},
            {
                "reference_compilation": {
                    "status": "completed",
                    "attempts": [{"usage_status": "unknown"}],
                }
            },
            {
                "obligation_curation_attempts": [
                    {"status": "fallback", "attempt_status": "registered_unknown"}
                ]
            },
            {"current_steps": ["active"]},
            {"supervisor_reviews": [{"status": "failed", "token_usage_status": "unavailable"}]},
            {
                "steps": [
                    {
                        "status": "completed",
                        "token_usage": {
                            "input_tokens": 4,
                            "output_tokens": 1,
                            "cached_input_tokens": 5,
                        },
                    }
                ]
            },
            {
                "steps": [
                    {
                        "status": "completed",
                        "inference_observation": {
                            "receipt_state": "terminal",
                            "usage": {
                                "invalid": False,
                                "input_tokens": 4,
                                "output_tokens": 1,
                                "reasoning_output_tokens": 2,
                            },
                        },
                    }
                ]
            },
            {"obligation_curation_attempts": [None]},
            {"obligation_curation_attempts": [{"status": "unknown"}]},
            {
                "reference_compilation": {
                    "status": "completed",
                    "attempts": [{"status": "unknown"}],
                }
            },
            {
                "steps": [
                    {
                        "status": "completed",
                        "inference_observation": {
                            "receipt_state": "terminal",
                            "usage": {
                                "invalid": False,
                                "input_tokens": None,
                                "output_tokens": 10,
                            },
                        },
                    }
                ]
            },
        )
        for changes in cases:
            with (
                self.subTest(changes=changes),
                self.assertRaisesRegex(ProjectError, "clean saved"),
            ):
                require_clean_attempt_history({**_source(), **changes})

    def test_legacy_and_rekeyed_history_do_not_require_current_payer(self):
        source = _source()
        imported = {
            **source,
            "inference_admission_version": VERSION,
            "imported_via_bundle": True,
            "source_session_id": "original-session",
        }
        copied = {
            **source,
            "inference_admission_version": VERSION,
            "continuation_history_origin": {
                "kind": "rekeyed_copy",
                "session_id": "original-session",
            },
        }
        with (
            patch(
                "sigma.provider_settlement_proof.read_original_run_attempts", create=True
            ) as lookup,
            patch(
                "sigma.provider_settlement_proof.read_original_job_presence",
                create=True,
                return_value="absent",
            ) as presence,
        ):
            for record in (source, imported, copied):
                before = deepcopy(record)
                require_clean_attempt_history(record)
                self.assertEqual(before, record)
            lookup.assert_not_called()
            presence.assert_any_call(session_id="original-session")
        with self.assertRaisesRegex(ProjectError, "clean saved"):
            require_clean_attempt_history(
                {
                    **imported,
                    "obligation_curation_attempts": [{"attempt_status": "registered_pending"}],
                }
            )

    def test_repeated_rekey_keeps_root_and_checks_every_known_identity(self):
        original = {**_source(), "id": "root"}
        first = {
            **original,
            "id": "first",
            "project_id": "first-project",
            "continuation_history_origin": rekeyed_origin(original),
        }
        second = {
            **first,
            "id": "second",
            "project_id": "second-project",
            "continuation_history_origin": rekeyed_origin(first),
        }
        self.assertEqual(history_origins(second), ("root", "first"))
        self.assertEqual(second["continuation_history_origin"]["session_id"], "root")
        self.assertEqual(root_project_id(second), "project")
        for blocked in ("root", "first", "second"):
            for state in ("present", "unavailable"):
                with (
                    self.subTest(blocked=blocked, state=state),
                    patch(
                        "sigma.provider_settlement_proof.read_original_job_presence",
                        create=True,
                        side_effect=lambda *, session_id, state=state, blocked=blocked: (
                            state if session_id == blocked else "absent"
                        ),
                    ),
                    self.assertRaisesRegex(ProjectError, "unresolved original"),
                ):
                    require_clean_attempt_history(second)

    def test_local_registered_source_uses_original_identity_and_all_attempts(self):
        usage = UsageObservation(20, 10, 5, None)
        ids = ("role", "review", "compiler", "curation")
        projection = {
            "input_tokens": 20,
            "output_tokens": 10,
            "cached_input_tokens": 5,
            "reasoning_tokens": None,
        }
        guidance = {"guidance_sha256": "fixture"}

        def observation(identifier, *, auxiliary=False):
            return {
                "attempt_id": identifier,
                "claim_id": "claim-" + identifier,
                ("wire_sha256" if auxiliary else "request_sha256"): "wire-" + identifier,
                "provider": "openai",
                "model": "original-model",
                "reasoning_effort": "medium",
                "funding": "personal",
                "receipt_state": "terminal",
                "usage": asdict(usage),
            }

        source = {
            **_source(),
            "inference_admission_version": VERSION,
            "steps": [
                {
                    "id": "role",
                    "status": "completed",
                    "inference_observation": observation("role"),
                    "token_usage": dict(projection),
                }
            ],
            "supervisor_reviews": [
                {
                    "id": "review",
                    "status": "completed",
                    "attempt_status": "settled",
                    "inference_observation": observation("review"),
                    "token_usage": dict(projection),
                }
            ],
            "research_method_sources": {"sources": []},
            "reference_compilation": {
                **guidance,
                "status": "completed",
                "admitted_attempt_id": "compiler",
                "admitted_task_id": "compiler-task",
                "admitted_context_sha256": "compiler-context",
                "attempts": [
                    {
                        "attempt_id": "compiler",
                        "status": "completed",
                        "usage_status": "known",
                        "result_sha256": _result_digest(guidance),
                        "inference_observation": observation("compiler", auxiliary=True),
                        "token_usage": dict(projection),
                    }
                ],
            },
            "obligation_curation_attempts": [
                {
                    "admitted_attempt_id": "curation",
                    "status": "completed",
                    "attempt_status": "settled",
                    "inference_observation": observation("curation", auxiliary=True),
                    "token_usage": dict(projection),
                    "response": {"fixture": True},
                    "delta": [],
                    "result_sha256": _digest([{"fixture": True}, []]),
                }
            ],
        }
        before = deepcopy(source)
        attempts = tuple(
            SimpleNamespace(
                attempt_id=identifier,
                state="settled",
                auxiliary_purpose=(
                    "reference_compiler"
                    if identifier == "compiler"
                    else "obligation_curation"
                    if identifier == "curation"
                    else None
                ),
                auxiliary_task_id=(
                    identifier + "-task" if identifier in ("compiler", "curation") else None
                ),
                auxiliary_context_sha256=(
                    identifier + "-context" if identifier in ("compiler", "curation") else None
                ),
                settlement=SimpleNamespace(
                    attempt_id=identifier,
                    claim_id="claim-" + identifier,
                    wire_sha256="wire-" + identifier,
                    family="openai",
                    model="original-model",
                    effort="medium",
                    funding="personal",
                    usage=usage,
                ),
            )
            for identifier in ids
        )
        with (
            patch(
                "sigma.provider_settlement_proof.read_original_run_attempts", create=True
            ) as lookup,
            patch(
                "sigma.research_reference_compiler.validate_result",
                return_value=guidance,
            ),
            patch(
                "sigma.research_admitted_compiler._semantic",
                return_value=("fixture", "compiler-context"),
            ),
            patch(
                "sigma.research_admitted_curation._intent",
                return_value=SimpleNamespace(
                    purpose="obligation_curation",
                    task_id="curation-task",
                    context_sha256="curation-context",
                ),
            ),
        ):
            for proof in (None, SimpleNamespace(clean=False, attempts=attempts)):
                lookup.return_value = proof
                with self.assertRaisesRegex(ProjectError, "unresolved original"):
                    require_clean_attempt_history(source)
            lookup.return_value = SimpleNamespace(
                clean=True, attempts=attempts[:-1], cumulative_input_limit=None
            )
            with self.assertRaisesRegex(ProjectError, "missing original"):
                require_clean_attempt_history(source)
            lookup.return_value = SimpleNamespace(
                clean=True, attempts=attempts, cumulative_input_limit=None
            )
            require_clean_attempt_history(source)
            copied = deepcopy(source)
            copied.update(
                id="copied-session",
                project_id="copied-project",
                idempotency_key="new-key",
                continuation_history_origin=rekeyed_origin(source),
            )
            copy_before = deepcopy(copied)
            with (
                patch(
                    "sigma.provider_settlement_proof.read_original_job_presence",
                    side_effect=lambda *, session_id: (
                        "present" if session_id == source["id"] else "absent"
                    ),
                ),
                patch(
                    "sigma.provider_settlement_proof.read_original_rekeyed_run_attempts",
                    return_value=lookup.return_value,
                ) as root_lookup,
            ):
                require_clean_attempt_history(copied)
                root_lookup.assert_called_once_with(
                    session_id="current-session", project_id="project"
                )
                require_clean_attempt_history(copied, report_workspace_id="original-workspace")
                root_lookup.assert_called_with(
                    session_id="current-session",
                    project_id="project",
                    required_workspace_id="original-workspace",
                )
                # Simulate the original ledger's same-snapshot scope denial,
                # without changing the portability gate's default authority.
                root_lookup.return_value = None
                with self.assertRaisesRegex(ProjectError, "unresolved original"):
                    require_clean_attempt_history(copied, report_workspace_id="foreign-workspace")
                root_lookup.assert_called_with(
                    session_id="current-session",
                    project_id="project",
                    required_workspace_id="foreign-workspace",
                )
                with self.assertRaisesRegex(ProjectError, "unresolved original"):
                    require_clean_attempt_history(copied)
            self.assertEqual(copied, copy_before)
            with self.assertRaisesRegex(ProjectError, "input cap changed"):
                require_clean_attempt_history({**source, "maximum_input_tokens_per_session": 100})
            lookup.assert_called_with(
                project_id="project", session_id="current-session", idempotency_key="original-key"
            )
            for field, changed in (
                ("funding", "sponsored"),
                ("model", "other-model"),
                ("claim_id", "other-claim"),
                ("request_sha256", "different-wire"),
                ("usage", {**asdict(usage), "cached_input_tokens": 0}),
            ):
                with self.subTest(field=field):
                    tampered = deepcopy(source)
                    tampered["steps"][0]["inference_observation"][field] = changed
                    with self.assertRaises(ProjectError):
                        require_clean_attempt_history(tampered)
            for field in ("auxiliary_purpose", "auxiliary_task_id", "auxiliary_context_sha256"):
                with self.subTest(field=field):
                    altered = deepcopy(attempts)
                    setattr(altered[2], field, "wrong-slot")
                    lookup.return_value = SimpleNamespace(
                        clean=True, attempts=altered, cumulative_input_limit=None
                    )
                    with self.assertRaisesRegex(ProjectError, "original auxiliary identity"):
                        require_clean_attempt_history(source)
            lookup.return_value = SimpleNamespace(
                clean=True, attempts=attempts, cumulative_input_limit=None
            )
            tampered = deepcopy(source)
            tampered["steps"][0]["token_usage"]["input_tokens"] = 21
            with self.assertRaises(ProjectError):
                require_clean_attempt_history(tampered)
            tampered = deepcopy(source)
            tampered["reference_compilation"]["attempts"][0]["result_sha256"] = "changed"
            with self.assertRaisesRegex(ProjectError, "compilation result"):
                require_clean_attempt_history(tampered)
            tampered = deepcopy(source)
            tampered["obligation_curation_attempts"][0]["delta"] = ["changed"]
            with self.assertRaisesRegex(ProjectError, "curation result"):
                require_clean_attempt_history(tampered)
            tampered = deepcopy(source)
            tampered["reference_compilation"]["attempts"] = []
            with self.assertRaises(ProjectError):
                require_clean_attempt_history(tampered)
            tampered = deepcopy(source)
            tampered["steps"] = []
            with self.assertRaisesRegex(ProjectError, "missing original"):
                require_clean_attempt_history(tampered)
        self.assertEqual(before, source)

    def test_unrekeyed_import_flag_cannot_replace_missing_local_proof(self):
        source = {
            **_source(),
            "inference_admission_version": VERSION,
            "imported_via_bundle": True,
            "source_session_id": "current-session",
        }
        with patch(
            "sigma.provider_settlement_proof.read_original_run_attempts",
            create=True,
            return_value=None,
        ) as lookup:
            with self.assertRaisesRegex(ProjectError, "lineage"):
                require_clean_attempt_history(source)
            lookup.assert_not_called()
