"""Offline native allowance and immutable settlement; no provider dispatch."""

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from sigma import cloud_auth, cloud_research, cloud_workspaces
from sigma.provider_admission import FencedQuota
from sigma.provider_lifecycle import FencedRole
from sigma.provider_native_claims import (
    finish_native_workspace,
    reserve_native_workspace,
    settle_native_workspace,
)
from sigma.provider_router import SelectedProvider
from sigma.provider_routing import CatalogScope


class NativeClaimsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ledger.sqlite"
        self.auth = sqlite3.connect(":memory:")
        self.addCleanup(self.auth.close)
        self.auth.execute("BEGIN IMMEDIATE")
        self.live = FencedRole(cloud_auth.Principal("owner", "owner@example.invalid", "member"), self.auth)
        workspace = cloud_workspaces.Workspace(
            "workspace", "hash", Path(directory.name), "owner@example.invalid", "owner"
        )
        self.quota = FencedQuota(workspace, False, False, 200_000_000, 200_000_000, 200, None, True)
        scope = CatalogScope("owner", "connection", "openai", "principal", None, None, "g", "v")
        self.selected = SelectedProvider(
            "connection", "chatgpt_sponsored", "openai", "model", "high", scope,
            "1", "1", "chatgpt",
        )
        self.payload = {"model": "model", "instructions": "fixture", "input": "fixture"}
        for mock in (
            patch.object(cloud_research, "_database", return_value=self.path),
            patch.object(cloud_research, "standalone_call_reservation", return_value=(0.1, 100)),
            patch.object(
                cloud_research, "_workspace_id", side_effect=AssertionError("ambient workspace")
            ),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def claim(self, operation, selected=None):
        with patch(
            "sigma.provider_native_claims.locked_job_quota", return_value=self.quota
        ) as quota:
            attempt = reserve_native_workspace(
                self.live, selected or self.selected, operation, self.payload, 50
            )
            quota.assert_called_once_with(
                self.live, "owner",
                "personal" if selected is not None and selected.kind == "chatgpt" else "sponsored",
            )
            return attempt

    def calls(self):
        with cloud_research._transaction() as db:
            return [
                tuple(row) for row in db.execute(
                    "SELECT status,amount_usd,token_reservation FROM calls ORDER BY created_at"
                )
            ]

    def test_sponsored_unknown_hold_dedupe_and_exact_settlement(self):
        first_id = str(uuid4())
        first = self.claim(first_id)
        assert first is not None
        first.dispatched = True
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            self.claim(first_id)
        finish_native_workspace(first)
        self.assertEqual(self.calls(), [("unknown", 0.1, 100)])
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            settle_native_workspace(first, input_tokens=1, output_tokens=2, estimated_cost_usd=0.01)
        second = self.claim(str(uuid4()))
        assert second is not None
        second.dispatched = True
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            self.claim(str(uuid4()))
        for _ in range(2):
            settle_native_workspace(second, input_tokens=12, output_tokens=3, estimated_cost_usd=0.02)
        finish_native_workspace(second)
        self.assertEqual(self.calls(), [("unknown", 0.1, 100), ("usage_estimated", 0.02, 15)])
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            settle_native_workspace(second, input_tokens=1, output_tokens=1, estimated_cost_usd=0.01)

    def test_personal_has_no_sponsored_liability_and_registered_collision_denied(self):
        personal = replace(self.selected, kind="chatgpt")
        operation = str(uuid4())
        self.assertIsNone(self.claim(operation, personal))
        self.assertEqual(self.calls(), [])
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            self.claim(operation)
        with cloud_research._transaction() as db:
            db.execute("CREATE TABLE admitted_workspace_operations_v1(workspace_id, operation_id)")
            registered = str(uuid4())
            db.execute(
                "INSERT INTO admitted_workspace_operations_v1 VALUES (?,?)",
                ("workspace", registered),
            )
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            self.claim(registered)
        self.assertEqual(self.calls(), [])

    def test_frozen_identity_and_unsent_release(self):
        attempt = self.claim(str(uuid4()))
        assert attempt is not None
        assert attempt.native_claim is not None
        changed = replace(attempt, native_claim=("other", *attempt.native_claim[1:]))
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            finish_native_workspace(changed)
        self.assertEqual(self.calls(), [("reserved", 0.1, 100)])
        finish_native_workspace(attempt)
        finish_native_workspace(attempt)
        self.assertEqual(self.calls(), [("not_dispatched", 0.0, 0)])

    def test_invalid_usage_never_releases_reservation(self):
        attempt = self.claim(str(uuid4()))
        assert attempt is not None
        attempt.dispatched = True
        settle_native_workspace(attempt, input_tokens=-1, output_tokens=1, estimated_cost_usd=0.0)
        finish_native_workspace(attempt)
        self.assertEqual(self.calls(), [("unknown", 0.1, 100)])
