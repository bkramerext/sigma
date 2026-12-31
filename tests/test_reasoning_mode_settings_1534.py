"""Offline migration, CAS, role and exact-mode dispatch regressions."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from sigma.provider_routing import CatalogScope, Kind, ModelEvidence, ReviewedCapability
from sigma.provider_settings import PMTSlot, ProviderSettings
from sigma.reasoning_modes import ReasoningMode


class ReasoningModeSettings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "settings.sqlite"
        self.store = ProviderSettings(self.path, explicit_only=True)
        self.owner = "owner"
        self.connection = "sponsor"
        self.connections: dict[str, Kind] = {self.connection: "chatgpt_sponsored"}
        self.scope = CatalogScope(
            self.owner, self.connection, "openai", "payer", None, None, "generation", "reviewed"
        )
        self.capability = ReviewedCapability("gpt-6.1-sol", "Sol", (("high", "High"),), True, True)
        self.evidence = ModelEvidence(self.scope, self.capability.model_id, True, True, "available")
        self.store.initialize(self.owner)
        self.select_slot("primary")
        self.select_slot("secondary")

    def select_slot(self, slot: PMTSlot):
        receipt = self.store.mutate(
            self.owner,
            "session",
            "select-" + slot,
            action="select",
            expected_revision=self.store.selection(self.owner).revision,
            connection_id=self.connection,
            verified_connections=self.connections,
            slot=slot,
        )
        self.assertEqual(receipt["status"], "applied")

    def save(
        self,
        operation: str,
        slot: PMTSlot,
        mode: ReasoningMode | None,
        *,
        transport: str | None = "api_key",
        expected_revision: str | None = None,
        selection_revision: str | None = None,
        prefer_pro: bool | None = None,
    ):
        return self.store.mutate(
            self.owner,
            "session",
            operation,
            action="preference",
            expected_revision=(
                expected_revision
                if expected_revision is not None
                else self.store.preference(self.owner, self.connection, slot=slot).revision
            ),
            connection_id=self.connection,
            verified_connections=self.connections,
            model_id=self.capability.model_id,
            thinking_id="high",
            current_scope=self.scope,
            capability=self.capability,
            evidence=self.evidence,
            slot=slot,
            expected_selection_revision=(
                selection_revision
                if selection_revision is not None
                else self.store.selection(self.owner).revision
            ),
            mode_id=mode,
            prefer_pro=prefer_pro,
            transport_mode=transport,
        )

    def test_same_connection_separate_modes_swap_and_exact_fence(self):
        self.assertEqual(self.save("first", "primary", "standard")["status"], "applied")
        self.assertEqual(self.save("second", "secondary", "pro")["status"], "applied")
        first = self.store.preference(self.owner, self.connection)
        second = self.store.preference(self.owner, self.connection, slot="secondary")
        self.assertEqual((first.mode_id, second.mode_id), ("standard", "pro"))
        before = self.store.selection(self.owner).revision
        self.assertEqual(
            self.store.swap(
                self.owner,
                "session",
                "swap",
                expected_revision=before,
                primary_connection_id=self.connection,
                secondary_connection_id=self.connection,
                primary_preference_revision=first.revision,
                secondary_preference_revision=second.revision,
                verified_connections=self.connections,
            )["status"],
            "applied",
        )
        self.store = ProviderSettings(self.path, explicit_only=True)
        first = self.store.preference(self.owner, self.connection)
        second = self.store.preference(self.owner, self.connection, slot="secondary")
        self.assertEqual((first.mode_id, second.mode_id), ("pro", "standard"))
        rev = self.store.selection(self.owner).revision
        with (
            self.assertRaises(ValueError),
            self.store.dispatch_fence(
                self.owner, self.connection, rev, first.revision, self.capability.model_id, "high"
            ),
        ):
            self.fail("Standard must not dispatch a saved Pro selection")
        with self.store.dispatch_fence(
            self.owner,
            self.connection,
            rev,
            first.revision,
            self.capability.model_id,
            "high",
            mode_id="pro",
        ):
            pass
        self.assertEqual(
            self.save("stale", "primary", "standard", selection_revision=before)["error_code"],
            "stale_revision",
        )
        self.assertEqual(self.store.preference(self.owner, self.connection).mode_id, "pro")

    def test_unavailable_pro_and_legacy_omission_fail_closed(self):
        for transport in ("chatgpt", "gemini", None):
            self.assertEqual(
                self.save("invalid-" + str(transport), "primary", "pro", transport=transport)[
                    "error_code"
                ],
                "preference_unavailable",
            )
        self.assertEqual(self.save("pro", "primary", "pro")["status"], "applied")
        self.assertEqual(
            self.save("legacy-client", "primary", None)["error_code"], "preference_unavailable"
        )
        self.assertEqual(self.store.preference(self.owner, self.connection).mode_id, "pro")
        self.assertEqual(self.save("explicit-standard", "primary", "standard")["status"], "applied")

    def test_opportunistic_pro_is_saved_independently_of_native_support_and_swaps(self):
        first = self.save("opt-in", "primary", None, transport="chatgpt", prefer_pro=True)
        self.assertEqual(first["status"], "applied")
        saved = self.store.preference(self.owner, self.connection)
        self.assertTrue(saved.prefer_pro)
        self.assertEqual(saved.mode_id, "standard")
        # Old clients cannot silently erase the checked preference.
        self.assertEqual(
            self.save("legacy", "primary", None)["error_code"], "preference_unavailable"
        )
        self.assertEqual(
            self.save("opt-out", "secondary", None, prefer_pro=False)["status"], "applied"
        )
        second = self.store.preference(self.owner, self.connection, slot="secondary")
        self.assertFalse(second.prefer_pro)
        self.assertEqual(
            self.store.swap(
                self.owner,
                "session",
                "swap-preference",
                expected_revision=self.store.selection(self.owner).revision,
                primary_connection_id=self.connection,
                secondary_connection_id=self.connection,
                primary_preference_revision=saved.revision,
                secondary_preference_revision=second.revision,
                verified_connections=self.connections,
            )["status"],
            "applied",
        )
        self.store = ProviderSettings(self.path, explicit_only=True)
        self.assertFalse(self.store.preference(self.owner, self.connection).prefer_pro)
        self.assertTrue(
            self.store.preference(self.owner, self.connection, slot="secondary").prefer_pro
        )

    def test_original_exact_pro_can_be_explicitly_converted_to_policy(self):
        self.assertEqual(self.save("exact", "primary", "pro")["status"], "applied")
        self.assertEqual(
            self.save("policy", "primary", None, transport="chatgpt", prefer_pro=True)["status"],
            "applied",
        )
        saved = self.store.preference(self.owner, self.connection)
        self.assertEqual(saved.mode_id, "standard")
        self.assertTrue(saved.prefer_pro)

    def test_schema_six_migration_and_historical_receipt(self):
        selection_revision = self.store.selection(self.owner).revision
        legacy = self.save("old", "primary", None, selection_revision=selection_revision)
        self.assertEqual(legacy["status"], "applied")
        # Reconstruct the v6 on-disk shape without changing the old operation
        # receipt, just as an application upgrade encounters it.
        with sqlite3.connect(self.path) as db:
            before = db.execute("SELECT * FROM provider_mutations ORDER BY operation_id").fetchall()
            for table in ("provider_preferences", "provider_secondary_preferences"):
                db.execute(f"ALTER TABLE {table} DROP COLUMN prefer_pro")
                db.execute(f"ALTER TABLE {table} DROP COLUMN mode_id")
                db.execute(f"ALTER TABLE {table} DROP COLUMN prefer_pro")
            db.execute("PRAGMA user_version=6")
        self.store = ProviderSettings(self.path, explicit_only=True)
        self.assertEqual(self.store.preference(self.owner, self.connection).mode_id, "standard")
        self.assertEqual(
            self.save(
                "old", "primary", None, expected_revision="0", selection_revision=selection_revision
            ),
            legacy,
        )
        with self.assertRaises(ValueError):
            self.save(
                "old",
                "primary",
                "pro",
                expected_revision="0",
                selection_revision=selection_revision,
            )
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute("SELECT * FROM provider_mutations ORDER BY operation_id").fetchall(),
                before,
            )


if __name__ == "__main__":
    unittest.main()
