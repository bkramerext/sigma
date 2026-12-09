"""Provider-free tests of detector-v1 measurement, not live detector quality."""

import unittest
from dataclasses import replace

from sigma.prose_campaign_ten import ANTIPATTERNS
from sigma.prose_detector import Field, Span, detector_packet, field_digests, inventory, score
from sigma.prose_detector_corpus import development_seed


class DetectorTests(unittest.TestCase):
    def setUp(self):
        self.fields, self.gold, self.controls = development_seed()
        self.keys = tuple(field.key for field in self.fields)

    def evaluate(self, predictions: tuple[Span, ...], *, exact: bool = False):
        return score(
            self.fields,
            self.gold,
            predictions,
            self.controls,
            scanned_fields=self.keys,
            exact=exact,
        )

    def test_identity_and_catalog_coverage(self):
        counts = self.evaluate(self.gold, exact=True)
        self.assertEqual(set(counts), set(ANTIPATTERNS))
        self.assertEqual(len(self.fields), 28)
        self.assertEqual(sum(c.tp for c in counts.values()), 16)
        self.assertEqual(sum(c.controls for c in counts.values()), 14)
        self.assertTrue(all(c.precision == c.recall == c.f1 == 1 for c in counts.values()))
        self.assertTrue(all(c.false_alarm_rate == 0 for c in counts.values()))

    def test_empty_scan_is_not_success(self):
        counts = self.evaluate(())
        self.assertEqual(sum(c.fn for c in counts.values()), 16)
        self.assertTrue(all(c.precision is None and c.recall == 0 for c in counts.values()))

    def test_duplicate_prediction_remains_false_positive(self):
        counts = self.evaluate((*self.gold, self.gold[0]))
        self.assertEqual(counts[self.gold[0].category].fp, 1)

    def test_hard_negative(self):
        counts = self.evaluate((*self.gold, self.controls[0]))
        self.assertEqual(counts[self.controls[0].category].false_alarm_rate, 1)
        self.assertEqual(counts[self.controls[0].category].fp, 1)

    def test_wrong_category(self):
        wrong = replace(self.gold[2], category="empty_ending")
        counts = self.evaluate((wrong,))
        self.assertEqual(counts[self.gold[2].category].fn, 1)
        self.assertEqual(counts["empty_ending"].fp, 1)

    def test_invalid_predictions(self):
        for wrong in (
            replace(self.gold[0], quote="Invented"),
            replace(self.gold[0], category="unknown"),
            replace(self.gold[0], manuscript="other"),
            replace(self.gold[0], start=-1),
        ):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                self.evaluate((wrong,))

    def test_duplicate_gold_rejected(self):
        with self.assertRaisesRegex(ValueError, "Duplicate annotation"):
            score(
                self.fields,
                (*self.gold, self.gold[0]),
                (),
                self.controls,
                scanned_fields=self.keys,
            )

    def test_missing_field_receipt_rejected(self):
        with self.assertRaisesRegex(ValueError, "scanned field"):
            score(self.fields, self.gold, (), self.controls, scanned_fields=self.keys[:-1])

    def test_source_split_and_duplicate_field_rejected(self):
        field = self.fields[0]
        with self.assertRaisesRegex(ValueError, "leaks"):
            inventory((field, replace(field, manuscript="new", split="holdout")))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            inventory((field, field))

    def test_label_free_packet_and_digests(self):
        self.assertTrue(
            all(
                set(row) == {"manuscript", "path", "text", "context"}
                for row in detector_packet(self.fields)
            )
        )
        self.assertEqual(field_digests(self.fields), field_digests(tuple(reversed(self.fields))))
        first = self.fields[0]
        self.assertNotEqual(
            field_digests((first,)), field_digests((replace(first, text=first.text + " "),))
        )

    def test_maximum_matching_not_greedy(self):
        field = Field("m", "f", "development", "body", "abcdefghij")
        category = "forced_contrast"

        def span(start: int, end: int) -> Span:
            return Span("m", "body", category, start, end, field.text[start:end])

        # G0 matches both P0 and P1; G1 matches only P0. A greedy
        # first-choice algorithm can lose a match.
        gold = (span(0, 2), span(0, 3))
        predictions = (span(0, 2), span(1, 2))
        result = score((field,), gold, predictions, (), scanned_fields=(field.key,))
        reversed_result = score(
            (field,),
            tuple(reversed(gold)),
            tuple(reversed(predictions)),
            (),
            scanned_fields=(field.key,),
        )
        self.assertEqual(result[category].tp, 2)
        self.assertEqual(result, reversed_result)
        exact = score((field,), gold, predictions, (), scanned_fields=(field.key,), exact=True)
        self.assertEqual(exact[category].tp, 1)

    def test_context_is_not_scored(self):
        field = Field("m", "f", "development", "body", "A result.", "An empty phrase.")
        self.assertEqual(detector_packet((field,))[0]["context"], field.context)
        hit = Span("m", "body", "empty_ending", 0, 16, field.context)
        with self.assertRaisesRegex(ValueError, "quotation"):
            score((field,), (), (hit,), (), scanned_fields=(field.key,))

    def test_control_alarm_independent_of_false_positive(self):
        field = Field("m", "f", "development", "body", "abcdefgh")
        category = "forced_contrast"

        def span(start: int, end: int) -> Span:
            return Span("m", "body", category, start, end, field.text[start:end])

        result = score(
            (field,), (span(0, 4),), (span(0, 8),), (span(4, 8),), scanned_fields=(field.key,)
        )[category]
        self.assertEqual((result.tp, result.fp, result.false_alarms), (1, 0, 1))

    def test_dense_matching_and_budget(self):
        field = Field("m", "f", "development", "body", "x" * 3500)
        category = "forced_contrast"
        gold = tuple(
            Span("m", "body", category, 0, end, field.text[:end]) for end in range(2000, 3001)
        )
        result = score((field,), gold, gold, (), scanned_fields=(field.key,))
        self.assertEqual(result[category].tp, len(gold))
        with self.assertRaisesRegex(ValueError, "comparison budget"):
            score((field,), gold, gold * 2, (), scanned_fields=(field.key,))

    def test_unicode_code_point_offsets(self):
        field = Field("m", "f", "development", "body", "é🙂 test")
        label = Span("m", "body", "signposting", 3, 7, "test")
        result = score((field,), (label,), (label,), (), scanned_fields=(field.key,))
        self.assertEqual(result["signposting"].tp, 1)

    def test_conflicting_annotations_rejected(self):
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            score(
                self.fields,
                self.gold,
                (),
                (self.gold[0],),
                scanned_fields=self.keys,
            )
