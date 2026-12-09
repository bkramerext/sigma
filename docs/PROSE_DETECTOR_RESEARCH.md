# Prose detector-v1: offline infrastructure and empirical handoff (#1313)

This is a research-only benchmark, not a publication feature or trained detector.
C23 and transfer-v1 are frozen references. Development uses the existing campaigns
and the provisional paired examples in prose_detector_corpus.py. The examples
are synthetic and not independent gold; identity tests cannot show model quality.

## Custody and freeze (before any paid trial)

The coordinator appoints a custodian independent of the author/prompt developer.
The custodian selects sources with documented redistribution permission or
sanitized operator authorization, records original source digests and licenses,
and assigns opaque manuscript IDs and source-family IDs. Group all excerpts,
variants, revisions and translations from a common source in one split. Check
aliases, near duplicates and boilerplate manually; the seal only checks declared
identity and exact editable-text reuse. Do not commit private payloads or labels.
Keep final holdout text and labels outside the prompt developer's access.

Proposed design, subject to independent review: at least 12 calibration sources
and 24 held-out families (six each policy outside ONP, math, engineering and
science), at least 12 natural manuscripts and eight without planted defects.
Seek 30 positive and 30 legitimate negative controls per category across at
least ten families for each sign. Include long and short works, clear and subtle
defects, overlaps, technical terminology and substantive qualifications. Report
natural and planted results separately. No replenishment or retuning after
held-out outcomes. Counts are targets, not evidence of achieved coverage.

Two reviewers independently locate and label occurrences with context, evidence
and reasons; preserve their original span lists and votes before reconciliation.
A third reviewer resolves disagreements where possible. Ambiguous anchors stay
explicit. For multi-passage defects choose one occurrence anchor, with supporting
spans as context. Sharing support across groups is permissible; a span may also
be an independently adjudicated anchor. Support-only hits do not satisfy the
anchor and are separately reported, not counted as decisive FPs; decisive
positive/negative overlaps take priority. Reviewers must adjudicate grouping,
not count several copies of the same occurrence. Positive/negative anchors
that conflict under relaxed matching cannot be sealed. Reviewer identifiers
are attestations, not authentication; record actual expertise and independence.
Without independent humans the labels remain provisional.

Freeze the entire corpus (all splits), annotation and source records, detector,
author and reviewer prompts, model settings, metric/gate rules and seeds using
seal(); store expected SHA-256 with the custodian and verify before evaluation.
Record exact code revision, raw source digests, selected split and exact packet
bytes for each attempt. Field digests alone omit context. The Python API accepts
explicit typed records; there is no provider or CLI adapter, secure custody
service, or authenticated annotation UI. The custodian must manage access.
No run may be declared held out solely because a digest exists.

## Offline evaluation

Run the existing benchmark suite:
```sh
uv run --locked --no-sync python tests/prose_benchmarks.py
```

Use adjudicated_gold() for anchor/support records; evaluate() on one complete
split with exact scanned field inventory. Report both exact and relaxed IoU
>= 0.5, category/document/family counts, micro/macro and defined denominators,
negative control alarms independent of unmatched FP, ambiguity/support
exclusions and densities per 1,000 whitespace-delimited editable words.
An unmatched detection is a disagreement with the gold, not an independently
confirmed semantic error. Bootstrap whole source families, report undefined
draws and sample limitations. Agreement reports raw paired votes at common
anchor candidates; independently discovered spans require stability() on
the original reviewer lists. Repeated_stability() compares complete repeats
of a preselected inventory, with raw count variation derivable from hits.
No estimate of independent model errors is implied. Failed/partial/missing
attempts and unknown costs remain in trial_totals().

Proposed detection gates (not approved): per-category relaxed precision and
recall >= 0.90, overall >= 0.95, hard-negative false alarm <= 0.05, no material
qualification or proof loss. Report exact metrics and intervals as well;
undefined or underpowered cells remain unverified. Zero observed failures
are not proof of zero probability. Document resource bounds and unavailable
scores instead of discarding cases.

## Empirical work reserved for separate authorization

1. Run detector-only trials with independent adjudicated gold and blinded
   evaluators; use distinct models where feasible. Before dispatch, freeze
   attempt/call/spend caps and receive explicit operator approval. Retain all
   receipts, malformed results and failures; no unapproved retries.
2. Compare untreated original, frozen transfer-v1, and zero-default authoring
   with full-document detection/repair/recheck. Keep immutable evidence and
   a moving accepted incumbent; independent fidelity and consequential
   coverage review must gate any candidate. Preserve formal expressions,
   claims, links, tables, figures, necessary caveats and usefulness. Accept
   only improvement with no newly introduced or adjudicated residual defects;
   report failure/acceptance fraction over every planned manuscript, not just
   successes. Do not optimize length or introduce defects to satisfy quotas.
3. Evaluate untouched held-out sources with the frozen methodology, no
   paper-specific retuning. Report all failures and uncertainty.
4. Only after suppression acceptance, preregister tolerance levels and
   response-curve experiments. A tolerance is a policy preference, not a
   calibrated probability. Measure occurrence rates, interactions, repeated
   variability, opportunity denominators and fidelity; never manufacture a
   defect to hit a target. No production integration without review.

The code in this PR implements offline measurement only. Actual natural
corpus selection, human adjudication, approved prompts/gates, live run
receipts, fidelity review, suppression, generalization and probability
calibration remain unmet or unverified and must not be inferred from CI.
