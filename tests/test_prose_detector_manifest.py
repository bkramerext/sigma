"""Provider-free corpus seal, adjudication and provenance regressions."""

import unittest
from dataclasses import replace

from sigma.prose_detector import Field, Span
from sigma.prose_detector_manifest import (
    Annotation,
    Protocol,
    Source,
    Vote,
    adjudicated_gold,
    seal,
    verify_seal,
)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.fields = (
            Field("m1", "source1", "holdout", "p1", "An empty ending."),
            Field("m1", "source1", "holdout", "p2", "An earlier claim."),
        )
        self.source = Source(
            "m1", "fictional fixture", "original", "science", "synthetic", "reader"
        )
        self.anchor = Span("m1", "p1", "empty_ending", 0, 16, "An empty ending.")
        self.support = Span("m1", "p2", "empty_ending", 0, 17, "An earlier claim.")
        self.row = Annotation(
            self.anchor,
            (self.support,),
            (Vote("r1", "positive", "repeats"), Vote("r2", "positive", "empty")),
            "positive",
            "r1",
            "Redundant conclusion",
        )
        self.protocol = Protocol("detect", "author", "review", "model", "rules", "gates", 19)

    def digest(self, *, protocol: Protocol | None = None):
        return seal(
            self.fields,
            (self.source,),
            (self.row,),
            protocol if protocol is not None else self.protocol,
        )

    def test_group_support_does_not_count_as_second_occurrence(self):
        gold = adjudicated_gold(self.fields, (self.row,))
        self.assertEqual(gold.positive, (self.anchor,))
        self.assertEqual(gold.negative, ())
        self.assertEqual(gold.ambiguous, ())
        self.assertEqual(gold.support, (self.support,))

    def test_disagreement_requires_distinct_adjudicator(self):
        row = replace(
            self.row,
            votes=(self.row.votes[0], Vote("r2", "negative", "substantive")),
        )
        with self.assertRaisesRegex(ValueError, "independent adjudicator"):
            adjudicated_gold(self.fields, (row,))
        gold = adjudicated_gold(self.fields, (replace(row, adjudicator="r3", verdict="ambiguous"),))
        self.assertEqual(gold.ambiguous, (self.anchor,))
        self.assertEqual(gold.positive, ())

    def test_no_duplicate_reviewers_or_unanimity_override(self):
        with self.assertRaisesRegex(ValueError, "distinct reviewer"):
            adjudicated_gold(
                self.fields, (replace(self.row, votes=(self.row.votes[0], self.row.votes[0])),)
            )
        with self.assertRaisesRegex(ValueError, "unanimous"):
            adjudicated_gold(self.fields, (replace(self.row, verdict="negative"),))

    def test_invalid_group_and_duplicate_anchor(self):
        with self.assertRaisesRegex(ValueError, "supporting span"):
            adjudicated_gold(
                self.fields,
                (replace(self.row, support=(replace(self.support, category="signposting"),)),),
            )
        with self.assertRaisesRegex(ValueError, "Duplicate annotation"):
            adjudicated_gold(self.fields, (self.row, self.row))

    def test_seal_is_order_independent(self):
        self.assertEqual(
            self.digest(),
            seal(
                tuple(reversed(self.fields)),
                (self.source,),
                (replace(self.row, votes=tuple(reversed(self.row.votes))),),
                self.protocol,
            ),
        )

    def test_changed_protocol_or_source_rejected(self):
        digest = self.digest()
        verify_seal(digest, self.fields, (self.source,), (self.row,), self.protocol)
        for protocol in (
            replace(self.protocol, detector_prompt="new"),
            replace(self.protocol, gate_rules="new"),
            replace(self.protocol, order_seed=20),
        ):
            with self.assertRaisesRegex(ValueError, "has changed"):
                verify_seal(digest, self.fields, (self.source,), (self.row,), protocol)
        with self.assertRaisesRegex(ValueError, "has changed"):
            verify_seal(
                digest,
                self.fields,
                (replace(self.source, commission="different reader"),),
                (self.row,),
                self.protocol,
            )

    def test_cross_split_duplicate_text_and_reference_rejected(self):
        field = replace(self.fields[0], manuscript="m2", family="source2", split="development")
        source = replace(self.source, manuscript="m2", reference="other source")
        with self.assertRaisesRegex(ValueError, "Exact text leaks"):
            seal((*self.fields, field), (self.source, source), (self.row,), self.protocol)
        with self.assertRaisesRegex(ValueError, "multiple families"):
            seal(
                (*self.fields, replace(field, text="Different text")),
                (self.source, replace(source, reference=self.source.reference)),
                (self.row,),
                self.protocol,
            )

    def test_conflicting_relaxed_anchors_cannot_be_sealed(self):
        negative = replace(
            self.row,
            anchor=replace(self.anchor, end=15, quote=self.anchor.quote[:15]),
            votes=(Vote("r1", "negative", "valid"), Vote("r2", "negative", "valid")),
            verdict="negative",
        )
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            seal(self.fields, (self.source,), (self.row, negative), self.protocol)
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            verify_seal(
                self.digest(), self.fields, (self.source,), (self.row, negative), self.protocol
            )

    def test_support_can_also_be_an_independently_adjudicated_anchor(self):
        other = replace(self.row, anchor=self.support, support=(self.anchor,))
        gold = adjudicated_gold(self.fields, (self.row, other))
        self.assertEqual(gold.positive, tuple(sorted((self.anchor, self.support))))
        self.assertEqual(gold.support, ())

    def test_missing_source_or_protocol_rejected(self):
        with self.assertRaisesRegex(ValueError, "source record"):
            seal(self.fields, (), (self.row,), self.protocol)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            self.digest(protocol=replace(self.protocol, gate_rules=""))
