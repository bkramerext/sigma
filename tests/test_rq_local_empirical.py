"""Provider-free local custody controls; no credentials or real research data."""

import hashlib
import tempfile
import unittest
from pathlib import Path

from sigma.rq_local_empirical import private_root, read_artifact, write_new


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


def check_registered_fixture_review(trial, reviewer_seed):
    """Call with a real registered fixture from the existing four-slot test."""
    from copy import deepcopy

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
