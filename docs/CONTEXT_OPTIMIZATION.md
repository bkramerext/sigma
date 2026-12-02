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
