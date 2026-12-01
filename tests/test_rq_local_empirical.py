"""Provider-free local custody controls; no credentials or real research data."""

import hashlib
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from sigma.rq_local_empirical import (
    private_root,
    read_artifact,
    validate_manifest_roster,
    write_new,
)


class LocalEmpiricalTests(unittest.TestCase):
    def test_private_artifact_integrity_and_exclusive_output(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            checkout = parent / "checkout"
            checkout.mkdir()
            root = parent / "private"
            root.mkdir(mode=0o700)
            self.assertEqual(private_root(root, checkout), root)
            write_new(root, "receipt.json", {"synthetic": True})
            raw = (root / "receipt.json").read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            self.assertEqual(read_artifact(root, "receipt.json", digest), raw)
            with self.assertRaises(FileExistsError):
                write_new(root, "receipt.json", {"synthetic": False})
            with self.assertRaises(ValueError):
                read_artifact(root, "receipt.json", "0" * 64)
            with self.assertRaises(ValueError):
                read_artifact(root, "../receipt.json", digest)
            (root / "link.json").symlink_to(root / "receipt.json")
            with self.assertRaises(OSError):
                read_artifact(root, "link.json", digest)
            (root / "hardlink.json").hardlink_to(root / "receipt.json")
            with self.assertRaises(ValueError):
                read_artifact(root, "receipt.json", digest)
            (root / "hardlink.json").unlink()
            (root / "receipt.json").chmod(0o644)
            with self.assertRaises(ValueError):
                read_artifact(root, "receipt.json", digest)
            root.chmod(0o755)
            with self.assertRaises(ValueError):
                private_root(root, checkout)

    def test_manifest_roster_cross_checks_commitments_without_launch(self):
        from sigma.rq_benchmarks import freeze
        from sigma.rq_campaign_budget import freeze_campaign
        from sigma.rq_live_review import review_allocation_digest

        root = Path("/private-test-root")
        protocol_digest = "a" * 64
        credential = "b" * 64
        manifest = {"protocol_sha256": protocol_digest, "custodian": "fixture-custodian"}
        limits = {
            "call_limit": 1,
            "input_token_limit": 100,
            "output_tokens_per_call": 10,
            "total_output_token_limit": 10,
            "cost_limit_usd": 1.0,
            "input_price_per_million": 1.0,
            "output_price_per_million": 2.0,
        }
        commitments = {
            key: "c" * 64
            for key in (
                "history_projection_sha256",
                "restore_sha256",
                "source_snapshot_sha256",
                "custody_commitment_sha256",
                "starting_state_sha256",
                "access_sha256",
            )
        }
        slot = {
            "slot_id": "fixture-slot",
            "case_key": "fixture-case",
            "block": 1,
            "arm": "unaided_single_model",
            "case_sha256": "d" * 64,
            **{
                k: v
                for k, v in commitments.items()
                if k not in ("history_projection_sha256", "restore_sha256")
            },
        }
        binding = {
            **slot,
            **commitments,
            "mode": "bounded_live",
            "physical_slot_id": "physical-fixture",
            "limits": limits,
            "credential_digest": credential,
            "campaign_journal": str(root / "campaign-journal.json"),
            "model": "fixture-model",
            "reasoning_effort": "medium",
        }
        binding["sha256"] = freeze(binding)
        review_digest = review_allocation_digest(
            protocol_digest, slot["slot_id"], "fixture-reviewer-a", "primary"
        )
        secondary_digest = review_allocation_digest(
            protocol_digest, slot["slot_id"], "fixture-reviewer-b", "secondary"
        )
        campaign = freeze_campaign(
            [
                {
                    "slot_id": slot["slot_id"],
                    "binding_sha256": binding["sha256"],
                    "kind": "comparator",
                    "limits": limits,
                },
                {
                    "slot_id": "review-slot",
                    "binding_sha256": review_digest,
                    "kind": "review",
                    "limits": limits,
                },
                {
                    "slot_id": "secondary-review-slot",
                    "binding_sha256": secondary_digest,
                    "kind": "review",
                    "limits": limits,
                },
            ],
            total_cost_nanos=3_000_000_000,
            total_calls=3,
            total_input=300,
            total_output=30,
        )
        artifacts = {
            "protocol": {"sha256": protocol_digest, "slots": [slot]},
            "campaign": campaign,
            "bindings": {slot["slot_id"]: binding},
            "custody": {
                "version": "rq-live-custody-v1",
                "protocol_sha256": protocol_digest,
                "custodian": manifest["custodian"],
                "slot_commitments": {slot["slot_id"]: commitments},
            },
            "pricing": {
                "version": "rq-live-pricing-v1",
                "models": {
                    "fixture-model": {
                        "input_price_per_million": 1.0,
                        "output_price_per_million": 2.0,
                    }
                },
                "reviewed_at": "2026-01-01T00:00:00+00:00",
            },
            "review_plan": {
                "version": "rq-live-human-review-v1",
                "protocol_sha256": protocol_digest,
                "reviewers": ["fixture-reviewer-a", "fixture-reviewer-b"],
                "slots": {
                    "review-slot": {
                        "binding_sha256": review_digest,
                        "reviewer_id": "fixture-reviewer-a",
                    },
                    "secondary-review-slot": {
                        "binding_sha256": secondary_digest,
                        "reviewer_id": "fixture-reviewer-b",
                    },
                },
                "provider_mode": "human_only",
            },
        }
        validate_manifest_roster(manifest, artifacts, root, credential)
        for field, key, value in (
            ("custody", "custodian", "wrong"),
            ("pricing", "models", {}),
            ("review_plan", "provider_mode", "model"),
            ("review_plan", "reviewers", ["same", "same"]),
            ("bindings", slot["slot_id"], {**binding, "sha256": "0" * 64}),
        ):
            altered = deepcopy(artifacts)
            altered[field][key] = value
            with self.assertRaises((ValueError, KeyError)):
                validate_manifest_roster(manifest, altered, root, credential)
        # Consistent but fabricated allocation digests must not pass preflight.
        altered = deepcopy(artifacts)
        altered["review_plan"]["slots"]["review-slot"]["binding_sha256"] = "e" * 64
        altered["campaign"]["slots"][1]["binding_sha256"] = "e" * 64
        with self.assertRaises(ValueError):
            validate_manifest_roster(manifest, altered, root, credential)
        missing = deepcopy(artifacts)
        del missing["review_plan"]["slots"]["secondary-review-slot"]
        missing["campaign"]["slots"].pop()
        with self.assertRaises(ValueError):
            validate_manifest_roster(manifest, missing, root, credential)
        with self.assertRaises(ValueError):
            validate_manifest_roster(manifest, artifacts, root, "0" * 64)
        with self.assertRaises(ValueError):
            validate_manifest_roster(manifest, artifacts, root / "another", credential)


def check_registered_fixture_review(trial, reviewer_seed):
    """Call with a real registered fixture from the existing four-slot test."""
    from sigma.rq_matched_review import (
        fixture_agreement,
        make_registered_fixture_packet,
        registered_fixture_export,
    )

    common = {
        "reviewer_seed": reviewer_seed,
        "admission": trial["admission"],
        "result": trial["result"],
        "binding_inputs": trial["binding_inputs"],
    }
    envelope = make_registered_fixture_packet(**common)
    row = {**trial, "envelope": envelope}
    visible = registered_fixture_export([row], reviewer_seed=reviewer_seed)
    assert visible == [envelope["packet"]]
    assert "private_binding" not in visible[0]
    private = envelope["private_binding"]["run"]
    assert set(private) == {
        "mode",
        "sha256",
        "slot_sha256",
        "run_id_sha256",
        "saved_output_sha256",
        "usage",
    }
    assert set(private["usage"]) == {"reported_total_tokens"}
    assert private["mode"] == "mock_fixture_only"
    changed_commitment = deepcopy(row)
    changed_commitment["envelope"]["private_binding"]["run"]["sha256"] = "0" * 64
    with unittest.TestCase().assertRaises(ValueError):
        registered_fixture_export([changed_commitment], reviewer_seed=reviewer_seed)
    with unittest.TestCase().assertRaises(ValueError):
        registered_fixture_export([row, row], reviewer_seed=reviewer_seed)
    changed = deepcopy(row)
    changed["envelope"]["packet"]["objective"] += " forged"
    with unittest.TestCase().assertRaises(ValueError):
        registered_fixture_export([changed], reviewer_seed=reviewer_seed)
    digest = envelope["private_binding"]["packet_sha256"]
    reviewers = ["fixture-reviewer-one", "fixture-reviewer-two"]
    reviews = [
        {"reviewer_id": name, "reviewer_packet_sha256": digest, "assessments": []}
        for name in reviewers
    ]
    kwargs = {
        **common,
        "envelope": envelope,
        "reviews": reviews,
        "expected_reviewer_ids": reviewers,
    }
    agreement = fixture_agreement(**kwargs)
    assert agreement["raw_agreement"] is None
    assert agreement["missing_or_unknown"] == 4 * len(visible[0]["findings"])
    assert agreement["empirical_eligible"] is False
    with unittest.TestCase().assertRaises(ValueError):
        fixture_agreement(**{**kwargs, "expected_reviewer_ids": [reviewers[0]] * 2})
    reviews[0]["reviewer_packet_sha256"] = "0" * 64
    with unittest.TestCase().assertRaises(ValueError):
        fixture_agreement(**kwargs)


class LiveReviewProjectionTests(unittest.TestCase):
    """Exercise pure private projection separately from actual transport tests."""

    def test_actual_response_shape_projection_and_review_negative_controls(self):
        from sigma.rq_benchmarks import freeze
        from sigma.rq_live_review import VERSION, _build_packet, _evaluate_review, review_agreement

        output = {
            "id": "private-response-id",
            "model": "private-model-name",
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "The bound is one."}],
                }
            ],
        }
        case = {
            "sha256": "a" * 64,
            "objective": "Determine the bound.",
            "advances": [{"id": "private-advance", "criterion": "Derive the bound."}],
        }
        terminal = {
            "binding": {
                "version": "rq-live-terminal-review-input-v1",
                "review_eligible": True,
                "scientific_result_accepted": False,
                "case_sha256": case["sha256"],
                "output_sha256": freeze({"output": output}),
                "sha256": "b" * 64,
            },
            "private_output": output,
        }
        starting = {"objective": case["objective"], "prior_findings": []}
        envelope = _build_packet(terminal, starting, case, 17)
        packet = envelope["packet"]
        visible = str(packet)
        for hidden in ("private-response-id", "private-model-name", "private-advance"):
            self.assertNotIn(hidden, visible)
        self.assertIn("The bound is one.", visible)
        digest = envelope["private_binding"]["packet_sha256"]
        criterion = packet["criteria"][0]["id"]
        evidence = packet["evidence"][0]["id"]
        row = {
            "finding_id": criterion,
            "reviewer_id": "first",
            "reviewer_kind": "human",
            "reviewed_packet_sha256": digest,
            "kind": "new",
            "rigor": "supported",
            "importance": "material",
            "alignment": "objective",
            "rationale": "The answer supplies the stated bound.",
            "evidence_ids": [evidence],
            "advance_verdict": "supported",
        }
        review = {
            "version": VERSION,
            "reviewer_id": "first",
            "packet_sha256": digest,
            "assessments": [row],
        }
        first = _evaluate_review(envelope, review, "first", 10)
        self.assertEqual(first["advance_count"], 1)
        self.assertIsNone(first["validity_regression"])
        self.assertFalse(first["scientific_result_accepted"])
        missing = _evaluate_review(
            envelope, {**review, "reviewer_id": "second", "assessments": []}, "second", 10
        )
        self.assertIsNone(missing["advance_count"])
        self.assertEqual(review_agreement(first, missing)["missing_or_unknown"], 1)
        with self.assertRaises(ValueError):
            review_agreement(first, first)
        for changed in (
            {**review, "packet_sha256": "0" * 64},
            {**review, "reviewer_id": "foreign"},
            {**review, "assessments": [row, row]},
            {**review, "assessments": [{**row, "evidence_ids": ["foreign"]}]},
            {**review, "assessments": [{**row, "reviewer_kind": "independent_evaluator"}]},
        ):
            with self.assertRaises(ValueError):
                _evaluate_review(envelope, changed, "first", 10)
        changed_terminal = deepcopy(terminal)
        changed_terminal["private_output"]["output"][0]["content"][0]["text"] = "Changed."
        with self.assertRaises(ValueError):
            _build_packet(changed_terminal, starting, case, 17)
        for bad in (
            {"objective": case["objective"], "project_path": "/tmp/private"},
            {"objective": case["objective"], "prior_findings": [{"text": "/home/private/file"}]},
            {"objective": case["objective"], "prior_findings": [{"text": "api_key=secret"}]},
        ):
            with self.assertRaises(ValueError):
                _build_packet(terminal, bad, case, 17)
        with self.assertRaises(ValueError):
            _build_packet(terminal, starting, {**case, "sha256": "0" * 64}, 17)

    def test_committed_pair_science_reuses_case_adjudication(self):
        from sigma.research_iteration import CONTRACT_VERSION
        from sigma.rq_benchmarks import freeze
        from sigma.rq_live_review import VERSION, _build_packet, evaluate_bound_science

        investigation = {"claim": "The bound is one.", "reasoning_steps": ["Derive it."]}
        skepticism = {"response": "The derivation supports the claim."}
        output = {
            "id": "private-session",
            "project_id": "private-project",
            "strategy_ids": ["private-strategy"],
            "artifacts": [
                {
                    "id": "private-finding",
                    "project_id": "private-project",
                    "session_id": "private-session",
                    "strategy_id": "private-strategy",
                    "strategy_cycle": 1,
                    "claim_or_question": investigation["claim"],
                    "investigator_output": investigation,
                    "skeptic_output": skepticism,
                    "reasoning_steps": [
                        {
                            "number": 1,
                            "title": "A bounded derivation",
                            "argument": "Derive it.",
                            "epistemic_status": "deduction",
                            "basis_artifact_ids": [],
                            "research_artifact_id": "private-finding",
                            "review": {
                                "disposition": "accepted",
                                "rationale": "The derivation follows.",
                                "objection": "",
                                "basis_artifact_ids": [],
                            },
                        }
                    ],
                    "iteration_checkpoint": {
                        "contract_version": CONTRACT_VERSION,
                        "investigator_step_id": "private-investigation",
                        "skeptic_step_id": "private-skepticism",
                    },
                }
            ],
            "steps": [
                {
                    "id": identifier,
                    "strategy_id": "private-strategy",
                    "cycle": 1,
                    "role": role,
                    "status": "completed",
                    "output": value,
                }
                for identifier, role, value in (
                    ("private-investigation", "investigator", investigation),
                    ("private-skepticism", "skeptic", skepticism),
                )
            ],
        }
        case = {
            "sha256": "a" * 64,
            "objective": "Determine the bound.",
            "advances": [{"id": "private-advance", "criterion": "Derive the bound."}],
        }
        terminal = {
            "binding": {
                "version": "rq-live-terminal-review-input-v1",
                "review_eligible": True,
                "scientific_result_accepted": False,
                "case_sha256": case["sha256"],
                "output_sha256": freeze({"output": output}),
                "sha256": "b" * 64,
            },
            "private_output": output,
        }
        envelope = _build_packet(terminal, {"objective": case["objective"]}, case, 17)
        packet = envelope["packet"]
        self.assertNotIn("private-session", str(packet))
        self.assertNotIn("private-finding", str(packet))
        private = envelope["private_binding"]
        digest = private["packet_sha256"]
        group = packet["evidence_groups"][0]["ids"]
        scientific_finding = packet["evidence"][0]["scientific"]
        self.assertEqual(scientific_finding["reasoning_steps"][0]["research_artifact_id"], group[0])
        self.assertNotIn("investigator_output", scientific_finding)
        self.assertNotIn("skeptic_output", scientific_finding)
        self.assertEqual(packet["evidence"][1]["scientific"]["claim"], investigation["claim"])
        self.assertEqual(packet["evidence"][2]["scientific"]["response"], skepticism["response"])
        row = {
            "finding_id": group[0],
            "advance_id": packet["criteria"][0]["id"],
            "advance_verdict": "supported",
            "reviewer_id": "reviewer",
            "reviewer_kind": "human",
            "reviewed_packet_sha256": digest,
            "kind": "new",
            "rigor": "supported",
            "importance": "material",
            "alignment": "objective",
            "rationale": "Both accepted steps establish the bound.",
            "evidence_ids": group,
        }
        review = {
            "version": VERSION,
            "reviewer_id": "reviewer",
            "packet_sha256": digest,
            "assessments": [row],
            "validity": {
                "verdict": "valid",
                "rationale": "The accepted pair supports the derivation.",
                "evidence_ids": group,
            },
        }

        def evaluate(value):
            return evaluate_bound_science(
                envelope, value, "reviewer", 12, case=case, actual_output=output
            )

        result = evaluate(review)
        self.assertEqual(result["advance_count"], 1)
        self.assertTrue(result["full_success"])
        self.assertFalse(result["validity_regression"])
        self.assertEqual(
            result["verified_review"]["evaluation"]["evidence"][0]["finding_id"],
            "private-finding",
        )
        incomplete = evaluate({**review, "assessments": []})
        self.assertIsNone(incomplete["advance_count"])
        self.assertIsNone(incomplete["full_success"])
        unknown = evaluate(
            {
                **review,
                "validity": {"verdict": "unknown", "rationale": "Uncertain.", "evidence_ids": []},
            }
        )
        self.assertIsNone(unknown["validity_regression"])
        self.assertIsNone(unknown["full_success"])
        # Corrections can qualify as advances; correction alone does not
        # establish a useful negative result or imply scientific validity.
        correction = evaluate({**review, "assessments": [{**row, "kind": "correction"}]})
        self.assertEqual(correction["advance_count"], 1)
        self.assertTrue(correction["full_success"])
        unsupported = evaluate(
            {
                **review,
                "assessments": [
                    {**row, "rigor": "unsupported", "advance_verdict": "unsupported"}
                ],
            }
        )
        self.assertEqual(unsupported["advance_count"], 0)
        self.assertFalse(unsupported["full_success"])
        self.assertFalse(unsupported["validity_regression"])
        regression = evaluate(
            {**review, "validity": {**review["validity"], "verdict": "regression"}}
        )
        self.assertEqual(regression["advance_count"], 1)
        self.assertTrue(regression["validity_regression"])
        self.assertFalse(regression["full_success"])
        with self.assertRaises(ValueError):
            evaluate({**review, "assessments": [{**row, "evidence_ids": group[:1]}]})
        with self.assertRaises(ValueError):
            evaluate({**review, "assessments": [row, row]})
        with self.assertRaises(ValueError):
            evaluate({**review, "assessments": [{**row, "evidence_ids": [*group, group[0]]}]})
        with self.assertRaises(ValueError):
            evaluate(
                {
                    **review,
                    "validity": {**review["validity"], "evidence_ids": [*group, group[0]]},
                }
            )
        changed_output = deepcopy(output)
        changed_output["artifacts"][0]["claim_or_question"] = "Foreign output."
        with self.assertRaises(ValueError):
            evaluate_bound_science(
                envelope, review, "reviewer", 12, case=case, actual_output=changed_output
            )

    def test_secondary_allocation_is_preregistered_for_entire_matched_block(self):
        from sigma.rq_live_review import review_allocation_digest, validate_review_allocations

        protocol = {
            "sha256": "a" * 64,
            "slots": [
                {"slot_id": slot, "case_key": "case", "block": 1} for slot in ("left", "right")
            ],
        }
        review_plan = {"reviewers": ["primary", "secondary"], "slots": {}}
        for slot in ("left", "right"):
            for position in ("primary", "secondary"):
                review_plan["slots"][f"{slot}-{position}"] = {
                    "reviewer_id": position,
                    "binding_sha256": review_allocation_digest(
                        protocol["sha256"], slot, position, position
                    ),
                }
        allocated = validate_review_allocations(protocol, review_plan)
        self.assertEqual(set(allocated["left"]), {"primary", "secondary"})
        missing = deepcopy(review_plan)
        del missing["slots"]["right-secondary"]
        with self.assertRaises(ValueError):
            validate_review_allocations(protocol, missing)
        swapped = deepcopy(review_plan)
        swapped["slots"]["right-secondary"]["reviewer_id"] = "primary"
        with self.assertRaises(ValueError):
            validate_review_allocations(protocol, swapped)


def exercise_actual_live_review_packet(test, directory, auth_sha):
    """Use BLUE's genuine transport artifacts, before the failure/collision probe."""
    from sigma.rq_live_review import export_live_packet, rebuild_live_packet

    result_sha = hashlib.sha256((directory / "result.json").read_bytes()).hexdigest()
    kwargs = {
        "expected_result_sha256": result_sha,
        "expected_authorization_sha256": auth_sha,
    }
    journal = directory.parent / "campaign-journal.json"
    before = journal.read_bytes()
    envelope = rebuild_live_packet(directory, **kwargs)
    packet = envelope["packet"]
    digest = envelope["private_binding"]["packet_sha256"]
    test.assertEqual(
        export_live_packet(directory, **kwargs, independently_approved_packet_sha256=digest),
        packet,
    )
    test.assertNotIn("private_binding", packet)
    test.assertNotIn(directory.name, str(packet))
    test.assertNotIn(str(directory.parent), str(packet))
    test.assertTrue(packet["evidence_groups"])
    test.assertTrue(packet["starting"]["prior_findings"])
    test.assertTrue(packet["starting"]["prior_obligations"])
    test.assertTrue(packet["starting"]["prior_failures"])
    with test.assertRaises(ValueError):
        export_live_packet(directory, **kwargs, independently_approved_packet_sha256="0" * 64)
    with test.assertRaises(ValueError):
        rebuild_live_packet(directory, **{**kwargs, "expected_result_sha256": "0" * 64})
    test.assertEqual(journal.read_bytes(), before)
    return envelope, result_sha


def exercise_actual_live_review_roundtrip(test, root, auth_sha, protocol, review_plan, plan):
    """Run only after every actual treatment slot has settled in a success campaign."""
    from sigma.research_budget import BudgetExceeded
    from sigma.rq_live_review import (
        VERSION,
        claim_live_review,
        import_live_review,
        read_live_review,
        review_agreement,
        validate_review_allocations,
    )

    assignments = validate_review_allocations(protocol, review_plan)
    inverse = {
        assigned["review_slot_id"]: (slot_id, position, assigned)
        for slot_id, rows in assignments.items()
        for position, assigned in rows.items()
    }
    reviews = {}
    journal = root / "campaign-journal.json"
    for allocation in plan["slots"]:
        if allocation["kind"] != "review":
            continue
        slot_id, position, assignment = inverse[allocation["slot_id"]]
        directory = root / slot_id
        envelope, result_sha = exercise_actual_live_review_packet(test, directory, auth_sha)
        packet = envelope["packet"]
        digest = envelope["private_binding"]["packet_sha256"]
        args = {
            "expected_result_sha256": result_sha,
            "expected_authorization_sha256": auth_sha,
            "independently_approved_packet_sha256": digest,
            "position": position,
        }
        before = journal.read_bytes()
        with test.assertRaises(ValueError):
            claim_live_review(
                directory, **{**args, "independently_approved_packet_sha256": "0" * 64}
            )
        test.assertEqual(journal.read_bytes(), before)
        test.assertEqual(claim_live_review(directory, **args), packet)
        reviewer = assignment["reviewer_id"]
        comparator = not envelope["private_binding"]["raw_evidence_ids"]
        group_ids = packet["evidence_groups"][0]["ids"]
        criterion = packet["criteria"][0]["id"]
        rows = []
        # These are synthetic review inputs for pipeline verification, not real
        # expert evidence or a claim that the synthetic science is correct.
        for group in packet["evidence_groups"]:
            row = {
                "finding_id": criterion if comparator else group["ids"][0],
                "advance_verdict": "unknown",
                "reviewer_id": reviewer,
                "reviewer_kind": "human",
                "reviewed_packet_sha256": digest,
                "kind": "unknown",
                "rigor": "unknown",
                "importance": "unknown",
                "alignment": "unknown",
                "rationale": "Synthetic test only; no scientific judgment.",
                "evidence_ids": group["ids"],
            }
            if not comparator:
                row["advance_id"] = None
            rows.append(row)
        review = {
            "version": VERSION,
            "reviewer_id": reviewer,
            "packet_sha256": digest,
            "assessments": rows,
            "validity": {
                "verdict": "unknown",
                "rationale": "Synthetic test only.",
                "evidence_ids": group_ids,
            },
        }
        review_name = f"{position}-review.json"
        attestation_name = f"{position}-attestation.json"
        write_new(directory, review_name, review)
        raw = (directory / review_name).read_bytes()
        review_sha = hashlib.sha256(raw).hexdigest()
        proof = {
            "version": "rq-human-review-zero-provider-v1",
            "slot_id": allocation["slot_id"],
            "binding_sha256": assignment["binding_sha256"],
            "reviewer_id": reviewer,
            "review_sha256": review_sha,
            "provider_calls": 0,
            "provider_input_tokens": 0,
            "provider_output_tokens": 0,
            "provider_cost_nanos": 0,
        }
        write_new(directory, attestation_name, proof)
        attestation_sha = hashlib.sha256((directory / attestation_name).read_bytes()).hexdigest()
        args.update(
            review_name=review_name,
            expected_review_sha256=review_sha,
            attestation_name=attestation_name,
            expected_attestation_sha256=attestation_sha,
        )
        before = journal.read_bytes()
        with test.assertRaises(ValueError):
            import_live_review(directory, **{**args, "expected_review_sha256": "0" * 64})
        test.assertEqual(journal.read_bytes(), before)
        result = import_live_review(directory, **args)
        test.assertIsNone(result["advance_count"])
        test.assertIsNone(result["validity_regression"])
        test.assertFalse(result["scientific_result_accepted"])
        test.assertEqual(result["review_accounting"]["reported_tokens"], 0)
        settled = journal.read_bytes()
        test.assertEqual(read_live_review(directory, **args), result)
        test.assertEqual(journal.read_bytes(), settled)
        with test.assertRaises((ValueError, BudgetExceeded)):
            import_live_review(directory, **args)
        test.assertEqual(journal.read_bytes(), settled)
        reviews.setdefault(slot_id, {})[position] = result
    for rows in reviews.values():
        if "secondary" in rows:
            agreement = review_agreement(rows["primary"], rows["secondary"])
            test.assertIsNone(agreement["agreement"])
            test.assertTrue(agreement["adjudication_required"])
    return reviews


if __name__ == "__main__":
    unittest.main()
