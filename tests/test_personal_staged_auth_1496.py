"""Offline receipt recovery: cancellation/rejection never replaces live account."""

import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from sigma import ai_store, personal_staged_auth
from sigma.provider_settings import ProviderSettings


class PersonalStagedRecovery(unittest.TestCase):
    def test_exact_receipt_only_publishes_prepared_grant(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "credentials.json"
            store = ProviderSettings(Path(root) / "settings.sqlite3", explicit_only=True)
            owner, generation = "owner", "generation"
            initial = store.initialize(owner)
            state = ai_store._blank_credentials()
            old = {"subject": "old", "access_token": "old-synthetic"}
            new = {"subject": "new", "access_token": "new-synthetic"}
            state["accounts"]["old"] = old
            state["active"] = "old"

            def prepare(operation):
                state["prepared_personal_selection"] = {
                    "owner": owner,
                    "generation": generation,
                    "operation_id": operation,
                    "binding": "binding",
                    "store_identity": store.identity(),
                    "connection_id": "new-connection",
                    "account_id": "new",
                    "account": new,
                }
                ai_store.write(path, state)

            prepare(str(uuid4()))
            personal_staged_auth.recover_selection(path, state, store)
            self.assertEqual(state["active"], "old")
            self.assertEqual(state["accounts"], {"old": old})
            operation = str(uuid4())
            prepare(operation)
            rejected = store.mutate(
                owner, generation, operation, action="select",
                expected_revision="stale", connection_id="new-connection",
                verified_connections={"new-connection": "chatgpt"}, staged_binding="binding",
            )
            self.assertEqual(rejected["status"], "rejected")
            personal_staged_auth.recover_selection(path, state, store)
            self.assertEqual(state["active"], "old")
            operation = str(uuid4())
            prepare(operation)
            applied = store.mutate(
                owner, generation, operation, action="select",
                expected_revision=initial.revision, connection_id="new-connection",
                verified_connections={"new-connection": "chatgpt"}, staged_binding="binding",
            )
            self.assertEqual(applied["status"], "applied")
            personal_staged_auth.recover_selection(path, state, store)
            self.assertEqual(state["active"], "new")
            self.assertEqual(state["accounts"], {"old": old, "new": new})
            self.assertNotIn("prepared_personal_selection", ai_store.read(path))


if __name__ == "__main__":
    unittest.main()
