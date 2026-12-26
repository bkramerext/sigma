"""Schema-8 provider settings compatibility and rollback, using only temporary SQLite.

The migration is additive: preserve saved selection, mutation receipts and
preference intent. It must never rewrite a future or misidentified database.
"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from sigma.provider_registration import ProviderRegistration
from sigma.provider_settings import ProviderSettings


class ProviderSettingsSchema8Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.path = self.directory / "provider-settings.sqlite3"
        self.seed = ProviderSettings(self.path, explicit_only=True)
        self.seed.initialize("owner")
        with sqlite3.connect(self.path) as db:
            db.execute(
                "UPDATE provider_selection SET revision=7,requested='primary-conn',"
                "secondary_requested='secondary-conn',"
                'last_selected=\'{"chatgpt":"primary-conn"}\','
                'secondary_last_selected=\'{"gemini":"secondary-conn"}\' '
                "WHERE owner='owner'"
            )
            db.execute(
                "INSERT INTO provider_preferences "
                "(owner,connection_id,revision,model_id,thinking_id,mode_id,prefer_pro) "
                "VALUES ('owner','primary-conn',5,'model-a','medium','standard',1)"
            )
            db.execute(
                "INSERT INTO provider_secondary_preferences "
                "(owner,connection_id,revision,model_id,thinking_id,mode_id,prefer_pro) "
                "VALUES ('owner','secondary-conn',9,'model-b','high','standard',0)"
            )
            db.execute(
                "INSERT INTO provider_mutations "
                "(owner,operation_id,session_generation,digest,status,revision,error_code,"
                "staged_binding,staged_connection) "
                "VALUES ('owner','prior-op','generation','digest','applied','7',NULL,NULL,NULL)"
            )
        self.identity = self.seed.identity()

    def state(self):
        with sqlite3.connect(self.path) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            schema = tuple(
                db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()
            )
            rows = tuple(
                (table, tuple(db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()))
                for table in (
                    "provider_selection",
                    "provider_preferences",
                    "provider_secondary_preferences",
                    "provider_mutations",
                    "provider_store_identity",
                )
            )
            return version, app_id, schema, rows

    def version7(self):
        with sqlite3.connect(self.path) as db:
            for table in ("provider_preferences", "provider_secondary_preferences"):
                db.execute(f"ALTER TABLE {table} DROP COLUMN prefer_pro")
            db.execute("PRAGMA user_version=7")

    def test_schema7_migrates_without_changing_existing_data_or_identity(self):
        self.version7()
        before = self.state()
        self.assertEqual(before[0], 7)
        store = ProviderSettings(self.path, explicit_only=True)
        after = self.state()
        self.assertEqual(after[0], 8)
        self.assertEqual(after[1], before[1])
        self.assertEqual(store.identity(), self.identity)
        self.assertEqual(after[3][0], before[3][0])
        self.assertEqual(after[3][3], before[3][3])
        self.assertEqual(after[3][4], before[3][4])
        for table in ("provider_preferences", "provider_secondary_preferences"):
            with sqlite3.connect(self.path) as db:
                columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            self.assertIn("prefer_pro", columns)
        self.assertIsNone(store.preference("owner", "primary-conn").prefer_pro)
        self.assertIsNone(store.preference("owner", "secondary-conn", slot="secondary").prefer_pro)
        self.assertEqual(store.preference("owner", "primary-conn").revision, "5")
        self.assertEqual(
            store.preference("owner", "secondary-conn", slot="secondary").revision, "9"
        )
        self.assertEqual(
            store.operation_status("owner", "generation", "prior-op")["status"], "applied"
        )
        self.assertEqual(ProviderSettings(self.path).identity(), self.identity)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_schema8_preserves_both_preference_flags_and_registered_constructor(self):
        before = self.state()
        store = ProviderSettings(self.path, explicit_only=True)
        self.assertEqual(store.preference("owner", "primary-conn").prefer_pro, True)
        self.assertEqual(
            store.preference("owner", "secondary-conn", slot="secondary").prefer_pro, False
        )
        self.assertEqual(store.selection("owner").requested, "primary-conn")
        self.assertEqual(store.selection("owner", slot="secondary").requested, "secondary-conn")
        registered = ProviderRegistration(
            self.directory, bounded_vertex_admission=True, managed_local_candidate=True
        )
        self.assertEqual(registered.store.identity(), self.identity)
        self.assertEqual(self.state(), before)

    def test_swap_preserves_prefer_pro_with_its_original_slot_value(self):
        store = ProviderSettings(self.path, explicit_only=True)
        receipt = store.swap(
            "owner",
            "generation",
            "swap-op",
            expected_revision="7",
            primary_connection_id="primary-conn",
            secondary_connection_id="secondary-conn",
            primary_preference_revision="5",
            secondary_preference_revision="9",
            verified_connections={"primary-conn": "chatgpt", "secondary-conn": "gemini"},
        )
        self.assertEqual(receipt["status"], "applied")
        self.assertEqual(
            store.preference("owner", "primary-conn", slot="secondary").prefer_pro, True
        )
        self.assertEqual(store.preference("owner", "secondary-conn").prefer_pro, False)
        self.assertEqual(
            store.swap(
                "owner",
                "generation",
                "swap-op",
                expected_revision="7",
                primary_connection_id="primary-conn",
                secondary_connection_id="secondary-conn",
                primary_preference_revision="5",
                secondary_preference_revision="9",
                verified_connections={"primary-conn": "chatgpt", "secondary-conn": "gemini"},
            ),
            receipt,
        )

    def test_unsupported_future_version_rejected_without_mutation(self):
        with sqlite3.connect(self.path) as db:
            db.execute("PRAGMA user_version=9")
        before = self.state()
        with self.assertRaisesRegex(ValueError, "isolated provider settings"):
            ProviderSettings(self.path)
        self.assertEqual(self.state(), before)

    def test_foreign_application_id_rejected_without_mutation(self):
        with sqlite3.connect(self.path) as db:
            db.execute("PRAGMA application_id=12345")
        before = self.state()
        with self.assertRaisesRegex(ValueError, "isolated provider settings"):
            ProviderSettings(self.path)
        self.assertEqual(self.state(), before)

    def test_incorrectly_tagged_schema8_rejected_without_modification(self):
        with sqlite3.connect(self.path) as db:
            db.execute("ALTER TABLE provider_secondary_preferences DROP COLUMN prefer_pro")
        before = self.state()
        with self.assertRaisesRegex(ValueError, "Incomplete provider settings schema 8"):
            ProviderSettings(self.path)
        self.assertEqual(self.state(), before)

    def test_failed_migration_rolls_back_first_alter_and_version(self):
        # A partially version-tagged v7 fixture fails on the second ALTER.
        # The first ALTER and any PRAGMA writes must roll back together.
        with sqlite3.connect(self.path) as db:
            db.execute("ALTER TABLE provider_preferences DROP COLUMN prefer_pro")
            db.execute("PRAGMA user_version=7")
        before = self.state()
        with self.assertRaises(sqlite3.OperationalError):
            ProviderSettings(self.path)
        self.assertEqual(self.state(), before)


if __name__ == "__main__":
    unittest.main()
