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
        review_digest = "e" * 64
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
            ],
            total_cost_nanos=2_000_000_000,
            total_calls=2,
            total_input=200,
            total_output=20,
        )
        artifacts = {
            "protocol": {"slots": [slot]},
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
                    }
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


if __name__ == "__main__":
    unittest.main()
