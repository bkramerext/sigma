# Context optimization — candidate evaluation (#1109)

This first increment implements compact JSON and a provider-free measurement
harness. It does not enable optimization on live research sessions or change
existing settings, evidence accounting, or dispatch. TOON and the mixed-format
round trip remain to be implemented after verifying the dependency and format.

- `sigma.context_optimization.compact_json`: validated lexical whitespace removal;
  original number lexemes, escaped strings, keys and array order are retained.
- `sigma.context_optimization.prepare_context`: explicit immutable configuration,
  safe fallback, optional tokenizer and signed measurement. It accepts a context
  string, never a credential or provider transport.
- `scripts/benchmark_context_optimization.py`: read-only replay of captured
  provider-request JSONL files; output contains metrics, not research text.

Run the focused tests from a checkout:

```sh
PYTHONPATH=src python -m unittest discover -s tests -p test_context_optimization.py
```

Replay the existing historical corpus without any provider calls:

```sh
PYTHONPATH=src python scripts/benchmark_context_optimization.py \
  docs/evaluations/increment_7/exports/provider-requests.jsonl
```

Byte measurements are not token measurements. If a separately installed
`tiktoken` is available, an explicit `--encoding` option enables local token
estimates for that encoding; it may fetch vocabulary data. The selected
encoding is not assumed to be an exact match for SIGMA's current model IDs.
Without one, token estimates are null. These first measurements cover only the
context text, not instructions, schemas, provider framing or actual cost.

Next: verify TOON on uniform record blocks; benchmark the four configurations;
then integrate at the canonical context and exact-wire preparation boundaries.
Freeze settings at session creation and carry the same prepared wire through
reservation, validation, logging and dispatch. Do not introduce hidden HTTP
compression. Runtime losslessness is a hard gate; empirical model quality and
research capacity will be evaluated on a Pareto frontier as directed by #1109.

## Increment 2 — compact JSON research integration

The experimental Compact JSON checkbox is available in User Settings → Model.
Per-user preferences are validated by the existing settings API and frozen in
new ordinary research sessions as `context_optimization_config` (version 1).
Legacy/all-off sessions and bounded experiment arms retain their original wire.
The canonical context guard remains unchanged; only the final role input text
is compacted. The same deterministic preparation occurs during exact-wire
reservation/audit/dispatch. The existing saved audit records baseline and final
context/request bytes and status; these are **prepared-request** metrics, not
proof of dispatch. Token estimates remain null until a compatible tokenizer is
available. No session aggregation or UI savings line is claimed yet.

TOON remains an evaluation candidate, not an installed dependency or a selectable
live encoder. The official Python implementation is documented at
https://toon-format.readthedocs.io/en/stable/ and exposes dumps/loads. A mixed
representation requires auditing all consumers of the exact JSON input before
live use. Compact JSON retains JSON parsing compatibility.

## Increment 3 — selective TOON evaluation

The optional official Python codec is pinned for evaluation to
`toon-format==1.2.0` (MIT, Python >=3.10, TOON specification 4.4, no mandatory
transitive dependencies). It is imported only on explicit candidate use.
Install it in a disposable benchmark environment, not the production SIGMA
runtime. Missing/wrong versions are reported as unavailable.

`mixed.py` uses a versioned, unambiguous JSON envelope with separately framed
TOON strings for uniform top-level primitive-valued record arrays. It verifies
each block and the whole mixed context; excludes nonfinite/duplicate-key data
and detects decimal precision loss. Every unchanged proof/source string is
retained. Select blocks by net token improvement if an explicit tokenizer is
available, otherwise by UTF-8 byte reduction (not a token estimate). The final
gate includes the entire mixed-format explanation and envelope.

The replay script now reports all four candidate configurations with matched
baseline metrics, per-request statuses, codec version and selected fields.
A missing codec never masquerades as zero-loss, successful TOON. The optional
real-codec test must run with the pinned package before qualification; skipped
is not passed. Nested record groups are not yet eligible; no live TOON toggle
or change to the provider wire has been introduced by this increment.

## Indigo review corrections (increment 4)

Compact JSON uses representation-matched byte attribution in the existing
research metrics. Optimized paid role attempts reuse the audited exact wire for
actual reservation and transport; the saved audit binds the original canonical
wire digest and reserved wire digest, including the ordinary hard-ledger row.
Preflight quotations remain estimates, and dispatch rechecks the original
canonical evidence/guard path without calling the encoder. This does not enable
TOON in live research. Mixed evaluation rejects noncanonical formatting controls
and exact numeric lexeme changes, validates the strict JSON type domain, contains
optional codec initialization failures and records signed marginal deltas.

Native lifecycle, CI, real-codec replay and tokenizer validation remain required.

## Second Indigo review corrections (increment 5)

The compact request verifier now checks typed and exact lexical equivalence of
canonical and prepared context (only insignificant whitespace may differ), and
requires exact outer request equality after restoring the original input field.
Both pre-reservation preparation and saved-wire recovery use this independent
verification; no encoder rerun at dispatch, no modification of reserved bytes.
Mixed decoding validates strict JSON types, finite values and named uniform
arrays before returning. Offline replay measures the actual intermediate JSON
stage for each arm and caches counts of identical texts per source request,
including unavailable counts. Per-block eligibility/rejection/selection counts
remain visible when other blocks apply. These changes have not yet been verified
by the full repository test suite or official-codec corpus replay.

## Increment 7 — confirmed-receipt savings diagnostics

New ordinary sessions persist the effective compact-JSON setting even when off;
legacy and bounded sessions remain distinguishable. The existing passive research
economics projection now attributes bytes only to hash-verified confirmed role
receipts, verifies the canonical baseline digest and actual serialized sizes, and
credits each attempt identity at most once. The summary exposes measured and
unmeasured coverage, applied and fallback attempts, and separate context and
whole-request byte savings. The existing private diagnostic economics export
includes the same projection. Research Diagnostics shows the new disclosure
only when compact JSON is enabled. Token savings deliberately remain unavailable
until compatible counting is validated; no byte-to-token conversion is used.

## Automated qualification before operator testing

The separate Context optimization verification workflow exercises the three
focused test modules in the locked SIGMA environment and installs the official
TOON 1.2.0 and tiktoken 0.14.0 packages only in its disposable runner. It checks
that the actual packages import, requires full matched historical replay coverage,
checks every row's signed stage accounting and publishes numeric-only replay
results. The explicitly chosen o200k_base count is a local **proxy estimate**,
not a verified encoding for SIGMA's GPT-6 model IDs or a provider bill. Zero
measured savings is a valid result; no candidate is qualified simply because its
code exists. This separate validation workflow avoids disturbing Yellow's existing
CI shard assignments. No paid provider calls are made.

The historical structural screen found 17 primitive-only top-level groups
(34 rows, approximately 16 KB of compact JSON) in the 21 archived requests;
32 additional nested source-reference groups were present. Candidate eligibility
now allows uniform top-level records with arbitrary valid nested JSON values.
The official encoder selects its native nested or tabular representation. This
is eligibility expansion, not evidence of token savings; strict domain,
round-trip, exact numeric and full-prompt net-benefit gates remain unchanged.

## Experimental live screening integration

Version 2 freezes both independent flags (legacy version 1 remains supported).
The Model settings checkbox controls a named optimizer, not a live global switch.
`wire_context.prepare_input` applies the requested representation; the role engine
independently verifies its source equivalence before reservation and again when
recovering exactly the reserved bytes. Mixed v2 carries the original field order,
allowing exact reconstruction of the canonical input string. Native source,
obligation, peer-lineage, Supervisor and metrics readers now decode that same
representation. TOON blocks are charged to their actual context category but
per-record reuse is unknown, not estimated from decoded JSON sizes. Private
exports decode mixed text before redaction and omit unavailable/unsafe encodings.

Optional local counting uses tiktoken 0.14.0 with an explicitly labelled o200k_base
proxy for the currently unmapped GPT-6 IDs. Missing packages or vocabulary mean
unknown token estimates, never a byte-to-token conversion. The confirmed-receipt
projection includes per-stage bytes, signed proxy token deltas and coverage. This
is still experimental until the official codec, native transport and export tests,
matched corpus replay, and ordinary CI pass. Do not run manual live inference
before the automated gates are cleared.
