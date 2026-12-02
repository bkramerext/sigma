# Context compression (#1109)

## Operator-selected design (December 2, 2026)

Operator superseding decision: compression is automatic, with one application-wide
policy and no user settings or algorithm controls. New ordinary sessions freeze
version 3 enabled; historical frozen snapshots (including disabled ones) retain
their original behavior. Obsolete saved user preference fields are ignored and
removed on the next settings save. Bounded research arms remain unmodified.
No new session selects TOON.
Longitudinal compression is separate (#1114).

```text
Ordinary session creation
  -> OptimizationConfig.for_new_session() (version 3 enabled)
  -> immutable session context_optimization_config
  -> research_sessions._role_input_audit / _role_request_payload
  -> wire_context.prepare_input -> pipeline.prepare
     -> structural (strings, records, field names)
     -> headroom_codec (verified lossless arrays, field-order repair)
     -> compact_json only if neither stage saves tokens
     -> original context if no verified benefit
  -> exact prepared wire -> reservation -> independent dispatch verification
  -> verified receipt -> diagnostics + existing evidence/provenance readers
```

The only live scope is ordinary Investigator/Skeptic role contexts. Existing
context admission, evidence guards, role instructions and response schemas
remain unchanged. No bounded-arm optimization, hidden transport middleware,
cross-request dictionary, CCR, lossy truncation or paid comparison inference.
The prepared wire, not a recomputed encoding, is reserved and dispatched.
Preflight quotations remain canonical; actual optimization occurs at audit
preparation. Every accepted stage must demonstrate lower estimated local
tokens, preserve exact non-whitespace JSON lexemes and not increase context
or serialized request bytes. Failed stages retain the preceding verified wire.
Without a functioning tokenizer, preserve the original.

### Selected codecs

- `structural.py`: request-local exact string and object/array interning and
  field-name aliases. Select the best verified beneficial native candidate
  among seven fixed layer combinations. Bounded nodes, depth, entries and
  expansion bytes. No shared research text cache.
- `headroom_codec.py`: pinned Headroom 0.45.0 low-level SmartCrusher
  lossless CSV/schema path, value factoring, explicit field-order metadata
  where needed. No feedback hints, CCR markers, provider clients or ML
  compression. Verify each block and whole envelope. This lower-level path
  needs real replay qualification; the earlier experiment used densify().
- `compact_json.py`: independent lexical verifier and JSON fallback.
- `pipeline.py`: one ordered S -> H pipeline, followed by JSON fallback if
  neither applies. Final v3 framing explains decoding order. The decoder
  does not consult live settings or rerun encoders.
- `mixed.py` and `toon.py`: compatibility for legacy experimental v2 wires and
  historical replay only, not a selectable new-session feature.

Headroom is Apache-2.0 licensed (upstream v0.45.0 LICENSE). The package has a
substantial transitive dependency tree even when its low-level API is used;
we do not claim that API selection eliminates installed dependencies.
Use the pinned optional project extra `context-compression`, resolved into
the existing uv.lock before acceptance. The hosted Docker build provisions
this extra and prewarms the public tokenizer vocabulary; it sets
HEADROOM_OFFLINE=1 before importing Headroom. This is an offline safety
prerequisite, not a second user-facing feature switch. Do not deploy an
unresolved lock or substitute an unreviewed package version.

### Experimental evidence (not production validation)

Historical local replay of 326 requests from 12 research projects:
16,527,705 o200k_base estimated baseline tokens. Original experimental
Headroom integration rejected 578 otherwise recoverable field-order changes.
After strict field-order repair all 578 were verified. Across all 16
permutations, JSON -> structural -> Headroom saved 3,910,582 tokens (23.66%);
structural -> Headroom saved 3,907,452 (23.64%) before JSON fallback.
Headroom added 547,368 tokens of savings over the best fixed native-only
pipeline and benefited 230 requests. The per-request oracle added only 628
more tokens, so runtime permutation searching is unjustified.
TOON added negligible incremental savings and was eliminated for new work.
All experimental final reconstructions passed; no provider calls.

These measurements precede production framing, decoder bounds, escaped-wire
size gates and the lower-level Headroom adapter. Reproduce actual savings with
the production implementation; do not attribute the experimental figures to
the committed runtime until replay confirms them. Proxy token estimates are
not verified GPT-6 counts, billed usage or evidence of comprehension/RQ/PQ.

### Reproducible qualification

Install from the resolved, reviewed lock and run:

```sh
uv sync --locked --group dev --extra context-compression
export HEADROOM_OFFLINE=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
export OTEL_SDK_DISABLED=true
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_context_optimization_v3.py' -v
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_context_optimization_integration.py' -v
PYTHONPATH=src .venv/bin/python scripts/benchmark_context_compression.py --require-headroom \
  docs/evaluations/increment_7/exports/provider-requests.jsonl
```

For the operator's private corpus, supply all exported baseline JSONL paths
to the same replay script. Run separately with --workers 1 and --workers 32
to measure latency/CPU and peak process RSS under concurrent preparation.
The harness requires a positive real Headroom compression control when
--require-headroom is supplied, verifies every final representation and
reconciles actual intermediate token/byte counts. It emits only numeric
metrics and project file stems. No private context is committed or sent.
Token vocabulary may be initialized before the replay network guard; no
provider inference is involved. Existing CI also exercises old compatibility
tests and historical replay. A successful scratch run is not a substitute for
exact-current-head CI or Docker qualification.

### Diagnostics and known limitations

Aggregate savings derive from hash-verified confirmed role receipts only;
recorded per-stage deltas are reconciled with reconstructed intermediates.
No double credit or provider billing estimate from bytes. Provider usage
remains separate. Shared structural dictionaries cross context categories;
their actual compressed byte attribution/reuse is unknown, not fabricated
from the larger decoded JSON. Evidence and source readers receive the exact
decoded canonical context. Private diagnostic exports decode first and omit
malformed/unavailable or protected compressed text rather than leaking an
opaque payload. Algorithm names are not user settings.

Production replay at 87a25af95a3eb86286715d8266bfa15532d36674 (operator-run):
326 requests, 16,527,705 -> 12,827,506 estimated tokens (22.3879% saved).
Structural saved 3,343,795; Headroom 352,857; JSON fallback 3,547.
All 326 reconstructed; identical aggregate results at 1 and 32 workers.
Serial wall 128.27 s, CPU 127.70 s, p95 0.656 s, RSS 336.58 MiB;
32 workers wall 105.41 s, CPU 148.33 s, p95 12.366 s, RSS 846.89 MiB.
The real Headroom control passed and the 19 targeted tests passed on the
identical implementation immediately before the lock-only commit. The lock
resolved 85 packages. Concurrency cost and dependency footprint are review
risks. The latest policy-only change requires fresh tests and CI.

Outstanding qualification: review the dependency diff, qualify Docker build
and offline behavior, obtain adversarial review and current-head CI, and
obtain operator disposition of comprehension/RQ/PQ limitations. No new
paid model calls without explicit approval. The automatic policy does not override historical frozen sessions or bounded arms.
