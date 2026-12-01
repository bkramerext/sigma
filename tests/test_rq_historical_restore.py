"""Real private import and historical restore rejection tests, no provider."""

import json
import os
import unittest
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from sigma import project_bundle
from sigma.projects import initialize_project
from sigma.rq_historical_restore import restore_historical_project, verify_historical_restore


class HistoricalRestoreTests(unittest.TestCase):
    def fixture(self, root):
        source = root / "source.sigma"
        view = initialize_project(source, "Historical project", "Preserve the original argument.")
        identifier = str(uuid4())
        record = {
            "id": identifier,
            "project_id": view.project.id,
            "project_path": str(source),
            "idempotency_key": str(uuid4()),
            "session_number": 1,
            "status": "ended",
            "artifacts": [{"id": "finding", "claim_or_question": "Unresolved boundary"}],
            "steps": [{"id": "failed", "status": "failed", "failure_kind": "timeout"}],
            "strategy_runs": [],
        }
        members = project_bundle._decode(project_bundle.snapshot(source))
        members[f"research-sessions/{identifier}.json"] = json.dumps(record).encode()
        members["evidence/retained.txt"] = b"Original source facts.\n"
        return record, members

    def export(self, members):
        raw = json.dumps(project_bundle.stored_bundle(members)).encode()
        return raw, sha256(raw).hexdigest()

    def test_actual_private_restore_and_complete_record_parity(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with patch.dict(os.environ, {"SIGMA_PROJECTS_ROOT": str(root)}):
                original, members = self.fixture(root)
                raw, digest = self.export(members)
                destination = root / "copy.json"
                receipt = restore_historical_project(raw, digest, destination)
                self.assertFalse(receipt["dispatch_authorized"])
                copied = project_bundle._decode(project_bundle.read_bundle(destination))
                mapped = receipt["identity_mapping"][original["id"]]
                saved = json.loads(copied[f"research-sessions/{mapped}.json"])
                self.assertNotEqual(saved["project_id"], original["project_id"])
                self.assertEqual(saved["artifacts"], original["artifacts"])
                self.assertEqual(saved["steps"], original["steps"])
                self.assertEqual(copied["evidence/retained.txt"], members["evidence/retained.txt"])
                verify_historical_restore(destination, receipt, receipt["sha256"], [saved])
                with self.assertRaises(ValueError):
                    verify_historical_restore(destination, receipt, receipt["sha256"], [])
                with self.assertRaises(ValueError):
                    restore_historical_project(raw, digest, destination)
                project_bundle.write_file(destination, "evidence/retained.txt", b"Changed")
                with self.assertRaises(ValueError):
                    verify_historical_restore(destination, receipt, receipt["sha256"], [saved])

    def test_reject_changed_export_active_history_and_prose_rewrite_before_publication(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with patch.dict(os.environ, {"SIGMA_PROJECTS_ROOT": str(root)}):
                original, members = self.fixture(root)
                raw, digest = self.export(members)
                destination = root / "copy.json"
                with self.assertRaises(ValueError):
                    restore_historical_project(raw, "0" * 64, destination)
                for changes in (
                    {"status": "running"},
                    {"pending_investigation": {"claim": "Not accepted"}},
                    {"matched_arm_admission": None},
                    {"artifacts": [{"claim_or_question": "Refer to " + original["id"]}]},
                ):
                    changed = deepcopy(members)
                    changed[f"research-sessions/{original['id']}.json"] = json.dumps(
                        {**original, **changes}
                    ).encode()
                    bad, bad_digest = self.export(changed)
                    with self.subTest(changes=changes), self.assertRaises(ValueError):
                        restore_historical_project(bad, bad_digest, destination)
                    self.assertFalse(destination.exists())
                self.assertEqual(sha256(raw).hexdigest(), digest)


if __name__ == "__main__":
    unittest.main()
