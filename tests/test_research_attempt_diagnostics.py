"""Pure provider-neutral failure diagnostics, without response contents."""

import unittest

from pydantic import BaseModel, ConfigDict, ValidationError

from sigma.research_attempt_diagnostics import RoleAttemptDiagnostics


class FixtureOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    claim: str
    count: int


class RoleDiagnosticsTests(unittest.TestCase):
    def test_schema_paths_and_codes_only(self):
        diagnostic = RoleAttemptDiagnostics(phase="domain_validation")
        try:
            FixtureOutput.model_validate({"count": "private-response", "SecretKey": "secret"})
        except ValidationError as exc:
            diagnostic.domain_failure(exc, FixtureOutput.model_json_schema())
        self.assertIn("claim:missing", diagnostic.validation_issues)
        self.assertIn("count:int_type", diagnostic.validation_issues)
        self.assertIn("unknown_field:extra_forbidden", diagnostic.validation_issues)
        summary = diagnostic.summary(200, "terminal")
        self.assertIn("HTTP 200", summary)
        self.assertIn("Provider receipt: terminal", summary)
        self.assertNotIn("private-response", summary)
        self.assertNotIn("SecretKey", summary)
        self.assertNotIn("secret", summary)

    def test_missing_observation_does_not_establish_denial_or_dispatch(self):
        diagnostic = RoleAttemptDiagnostics(phase="admission")
        summary = diagnostic.summary(None, None)
        self.assertIn("Provider receipt not established", summary)
        self.assertNotIn("zero", summary)
        self.assertNotIn("denied", summary)


if __name__ == "__main__":
    unittest.main()
