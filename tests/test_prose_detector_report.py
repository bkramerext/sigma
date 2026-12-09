"""Provider-free detector report, resampling and failure-accounting tests."""

import unittest

from sigma.prose_detector import Field, Span
from sigma.prose_detector_corpus import development_seed
from sigma.prose_detector_manifest import Annotation, Gold, Vote
from sigma.prose_detector_report import (
    Repeat,
    Trial,
    bootstrap,
    evaluate,
    repeated_stability,
    reviewer_agreement,
    stability,
    trial_totals,
)


class ReportTests(unittest.TestCase):
    def test_document_family_and_micro_macro_counts(self):
        fields, positive, negative = development_seed()
        report = evaluate(
            fields,
            Gold(positive, negative, ()),
            positive,
            scanned_fields=tuple(field.key for field in fields),
        )
        self.assertEqual((len(report.documents), len(report.families)), (28, 14))
        self.assertEqual((report.micro.tp, report.micro.fp, report.micro.fn), (16, 0, 0))
        self.assertEqual(report.macro["recall"], 1)
        self.assertEqual(report.macro_defined["recall"], 14)
        self.assertEqual(report.predicted_per_thousand, report.gold_per_thousand)
        self.assertEqual(sum(row["forced_contrast"].tp for row in report.documents.values()), 1)

    def test_ambiguous_only_excluded_but_decisive_overlap_retained(self):
        field = Field("m", "f", "development", "body", "abcdefghijklmnop")
        category = "forced_contrast"

        def span(start: int, end: int) -> Span:
            return Span("m", "body", category, start, end, field.text[start:end])

        gold = Gold((span(0, 4),), (span(4, 8),), (span(8, 12), span(12, 16)))
        report = evaluate(
            (field,),
            gold,
            (span(0, 4), span(4, 12), span(12, 16)),
            scanned_fields=(field.key,),
        )
        self.assertEqual((report.ambiguous_labels, report.ambiguous_hits), (2, 2))
        self.assertEqual(report.excluded_hits, 1)
        self.assertEqual((report.micro.tp, report.micro.fp, report.micro.fn), (1, 1, 0))
        self.assertEqual(report.micro.false_alarms, 1)

    def test_bootstrap_by_family_is_deterministic(self):
        fields = (
            Field("m1", "a", "development", "p", "one"),
            Field("m2", "b", "development", "p", "two"),
            Field("m3", "b", "development", "p", "three"),
        )
        labels = tuple(
            Span(field.manuscript, "p", "signposting", 0, len(field.text), field.text)
            for field in fields
        )
        report = evaluate(
            fields,
            Gold(labels, (), ()),
            labels[:1],
            scanned_fields=tuple(field.key for field in fields),
        )
        self.assertEqual(report.micro.recall, 1 / 3)
        interval = bootstrap(report, "recall", draws=200, seed=3)
        self.assertEqual((interval.lower, interval.upper, interval.families), (0, 1, 2))
        self.assertEqual(interval, bootstrap(report, "recall", draws=200, seed=3))
        missing = bootstrap(report, "recall", category="forced_contrast", draws=20)
        self.assertEqual((missing.lower, missing.defined_draws), (None, 0))

    def test_stability_duplicate_and_empty(self):
        fields, positive, _ = development_seed()
        hit = positive[0]
        result = stability(fields, (hit,), (hit, hit))
        self.assertEqual(result[hit.category], 0.5)
        self.assertIsNone(result["signposting"])

    def test_failure_accounting(self):
        result = trial_totals(
            ("a", "b", "c", "d"),
            (
                Trial("a", "complete", 2, 500),
                Trial("b", "partial", 1, None, "timeout"),
                Trial("c", "failed", 0, 0, "invalid"),
            ),
        )
        self.assertEqual(
            (result.complete, result.partial, result.failed, result.missing), (1, 1, 1, 1)
        )
        self.assertEqual(
            (result.calls, result.known_cost_micros, result.unknown_cost_trials), (3, 500, 1)
        )
        with self.assertRaisesRegex(ValueError, "Invalid trial"):
            trial_totals(("a",), (Trial("a", "failed", 1, None),))

    def test_support_only_detection_does_not_satisfy_anchor(self):
        fields = (
            Field("m", "f", "development", "p1", "claim"),
            Field("m", "f", "development", "p2", "repeat"),
        )
        anchor = Span("m", "p2", "empty_ending", 0, 6, "repeat")
        support = Span("m", "p1", "empty_ending", 0, 5, "claim")
        result = evaluate(
            fields,
            Gold((anchor,), (), (), (support,)),
            (support,),
            scanned_fields=tuple(field.key for field in fields),
        )
        self.assertEqual((result.micro.tp, result.micro.fp, result.micro.fn), (0, 0, 1))
        self.assertEqual((result.support_hits, result.excluded_hits), (1, 1))

    def test_reviewer_agreement_uses_original_votes(self):
        field = Field("m", "f", "development", "p", "one two")
        category = "forced_contrast"
        rows = (
            Annotation(
                Span("m", "p", category, 0, 3, "one"),
                (),
                (Vote("a", "positive", "yes"), Vote("b", "positive", "yes")),
                "positive",
                "a",
                "agreed",
            ),
            Annotation(
                Span("m", "p", category, 4, 7, "two"),
                (),
                (Vote("a", "negative", "no"), Vote("b", "positive", "yes")),
                "ambiguous",
                "c",
                "disagreement",
            ),
        )
        result = reviewer_agreement((field,), rows)
        self.assertEqual(result[category].fraction, 0.5)
        self.assertEqual(result[category].compared, 2)
        self.assertIsNone(result["signposting"].fraction)

    def test_three_repeat_fixture_and_missing_receipt(self):
        fields, positive, _ = development_seed()
        hit = positive[0]
        keys = tuple(field.key for field in fields)
        repeats = (
            Repeat("r1", (hit,), keys),
            Repeat("r2", (hit, hit), keys),
            Repeat("r3", (), keys),
        )
        result = repeated_stability(fields, repeats)
        self.assertEqual(len(result), 3)
        self.assertEqual(result[("r1", "r2")][hit.category], 0.5)
        self.assertEqual(result[("r1", "r3")][hit.category], 0)
        self.assertEqual(result, repeated_stability(fields, tuple(reversed(repeats))))
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            repeated_stability(fields, (repeats[0], Repeat("r2", (), keys[:-1])))

    def test_no_partial_field_score(self):
        fields, positive, negative = development_seed()
        with self.assertRaisesRegex(ValueError, "scanned field"):
            evaluate(fields, Gold(positive, negative, ()), (), scanned_fields=())
