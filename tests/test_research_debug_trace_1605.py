"""Offline tests for temporary research trace; no inference."""

import os
import unittest
from unittest.mock import patch

from sigma import research_debug_trace
from sigma.research_attempt_diagnostics import RoleAttemptDiagnostics


class ResearchDebugTraceTests(unittest.TestCase):
    def test_only_safe_correlated_original_evidence_is_recorded(self):
        with (
            patch.dict(os.environ, {"SIGMA_RESEARCH_TRACE": "1"}),
            patch.object(research_debug_trace.project_diagnostics, "append") as append,
        ):
            research_debug_trace.emit(
                "/private/path",
                "session-123",
                "role_failed",
                attempt_id="attempt-456",
                role="investigator",
                cycle=1,
                phase="json_decode",
                family="vertex",
                model="gemini-3.8-flash",
                http_status=400,
                receipt_state="terminal",
                status="interrupted",
                error=ValueError("Bearer secret-password"),
            )
        row = append.call_args.kwargs
        self.assertEqual((row["stage"], row["code"]), ("research_trace", "role_failed"))
        self.assertEqual(row["correlation_id"], "attempt-456")
        self.assertEqual(row["http_status"], 400)
        self.assertIn("phase=json_decode", row["message"])
        self.assertIn("receipt=terminal", row["message"])
        self.assertIn("exception_class=ValueError", row["message"])
        for secret in ("secret-password", "/private/path", "gemini-3.8-flash"):
            self.assertNotIn(secret, row["message"])

    def test_untrusted_fields_cannot_inject_diagnostics(self):
        with (
            patch.dict(os.environ, {"SIGMA_RESEARCH_TRACE": "1"}),
            patch.object(research_debug_trace.project_diagnostics, "append") as append,
        ):
            research_debug_trace.emit(
                "path",
                "session",
                "route_failed",
                role="role SECRET",
                phase="phase SECRET",
                family="bearer SECRET",
                status="charged",
                failure="token SECRET",
                http_status=999,
                error=RuntimeError("SECRET"),
            )
        row = append.call_args.kwargs
        self.assertIsNone(row["http_status"])
        self.assertNotIn("SECRET", row["message"])
        self.assertNotIn("charged", row["message"])
        self.assertIn("exception_class=RuntimeError", row["message"])

    def test_disabled_and_best_effort(self):
        with (
            patch.dict(os.environ, {"SIGMA_RESEARCH_TRACE": "0"}),
            patch.object(research_debug_trace.project_diagnostics, "append") as append,
        ):
            research_debug_trace.emit("path", "session", "worker_entered")
        append.assert_not_called()
        with (
            patch.dict(os.environ, {"SIGMA_RESEARCH_TRACE": "1"}),
            patch.object(
                research_debug_trace.project_diagnostics,
                "append",
                side_effect=OSError("disk failed"),
            ),
        ):
            research_debug_trace.emit("path", "session", "worker_failed")

    def test_phase_callback_is_best_effort(self):
        observed = []
        diag = RoleAttemptDiagnostics(on_phase=observed.append)
        diag.mark("json_decode")
        self.assertEqual((diag.phase, observed), ("json_decode", ["json_decode"]))
        diag.on_phase = lambda _p: (_ for _ in ()).throw(RuntimeError("trace failed"))
        diag.mark("domain_validation")
        self.assertEqual(diag.phase, "domain_validation")


if __name__ == "__main__":
    unittest.main()
