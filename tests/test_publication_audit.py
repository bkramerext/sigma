"""Offline regression controls for publication requirement reconciliation."""

from __future__ import annotations

from unittest import TestCase, main

from sigma.publication_audit import reconcile


class PublicationAuditTests(TestCase):
    def test_nonmandatory_artifacts_are_not_missing(self) -> None:
        for text in (
            "Include tables or illustrations only if they materially improve comprehension.",
            "If useful, include a chart.",
            "Include a worked example when appropriate.",
            "A table may be included.",
            "Tables and diagrams are optional.",
            "Do not include a table.",
            "The paper must not include a diagram.",
            "No worked example is required.",
            "Avoid unnecessary illustrations.",
            "Explain the limitations of the table.",
            "Include a discussion of figures.",
            "Include a table or a chart.",
            "Include a table or explain why it is unnecessary.",
            "Include a table, but only if useful.",
            "If useful, include a table and include a diagram.",
            "Include a table as long as it helps.",
            "Include a table and/or a chart.",
            "The evidence is inconclusive about which chart is useful.",
            "A table is not mandatory.",
        ):
            with self.subTest(text=text):
                row = reconcile(text, {})[0]
                self.assertEqual(row["text"], text)
                self.assertEqual(row["status"], "needs_review")
                self.assertNotIn("was requested", row["note"])

    def test_clear_mandatory_requirements_still_detect_absence(self) -> None:
        for text, kind in (
            ("Include a counterexample table.", "table"),
            ("The paper must include a comparative table.", "table"),
            ("A table of results is required.", "table"),
            ("Tables must be included.", "table"),
            ("Required: a chart.", "diagram"),
            ("Provide a diagram.", "diagram"),
            ("Include a worked example.", "worked example"),
            ("Supply an illustration.", "worked example"),
        ):
            with self.subTest(text=text):
                row = reconcile(text, {})[0]
                self.assertEqual(row["text"], text)
                self.assertEqual(row["status"], "missing")
                self.assertIn(kind, row["note"].lower())

    def test_mixed_clauses_do_not_erase_independent_mandates(self) -> None:
        for text, required, optional in (
            ("Include a table if useful; provide a diagram.", "diagram", "table"),
            ("Do not include a figure. Include a worked example.", "worked example", "diagram"),
            ("Include a table, but diagrams are optional.", "table", "diagram"),
            ("Include a table and optionally a figure.", "table", "diagram"),
        ):
            with self.subTest(text=text):
                row = reconcile(text, {})[0]
                self.assertEqual(row["text"], text)
                self.assertEqual(row["status"], "missing")
                self.assertIn(required, row["note"].lower())
                self.assertNotIn(optional, row["note"].lower())

    def test_presence_never_proves_fulfillment_and_all_mandates_checked(self) -> None:
        paper = {"sections": [{"tables": [{"caption": "Summary"}]}]}
        row = reconcile("Include a counterexample table.", paper)[0]
        self.assertEqual(row["status"], "needs_review")
        self.assertIn("no counterexample table", row["note"])
        row = reconcile("Include a table and a diagram.", paper)[0]
        self.assertEqual(row["status"], "missing")
        self.assertIn("A table exists", row["note"])
        self.assertIn("none was included", row["note"])
        self.assertEqual(
            reconcile("Include a table and provide a diagram.", paper)[0]["status"], "missing"
        )
        full = {
            "sections": [
                {
                    "tables": [{"caption": "Counterexample table"}],
                    "examples": [{"title": "Example"}],
                }
            ],
            "diagrams": [{"caption": "Diagram"}],
        }
        rows = reconcile(
            "Include a counterexample table.\nInclude a diagram and a worked example.", full
        )
        self.assertTrue(all(row["status"] == "needs_review" for row in rows))
        self.assertIn("candidate counterexample table", rows[0]["note"])
        self.assertIn("A diagram exists", rows[1]["note"])
        self.assertIn("An example exists", rows[1]["note"])

    def test_legacy_line_inventory_retained(self) -> None:
        text = "- State the result.\n\n" + "x" * 10_100 + "\n2. Include a table."
        rows = reconcile(text, {})
        self.assertEqual(
            [row["text"] for row in rows], ["State the result.", "x" * 10_100, "Include a table."]
        )
        self.assertEqual(
            [row["status"] for row in rows], ["needs_review", "needs_review", "missing"]
        )


if __name__ == "__main__":
    main()
