# Offline matched trial operator workflow (#1005)

This is an **offline** local evaluator. It does not start SIGMA, authorize a
provider call, or perform live research. Keep all inputs and outputs in a
private directory outside this checkout; no ONP exports or raw provider
payloads belong in GitHub or chat. Review packet envelopes contain a private
binding; reviewers receive only the `packet` object, never the full envelope.

Run the actual production fixture validation:

```sh
uv run --locked --no-sync python tests/test_rq_combined_architecture.py
uv run --locked --no-sync python tests/test_rq_architecture_profiles.py
```

For each command below, create its JSON spec locally. Paths are local files,
not URLs. Retain the registered SHA independently before any dispatch;
a digest alone does not establish custody. Use independently held source and
access snapshots. Actual private corpus materialization, authentic receipt
custody, live model calibration, total experiment overhead and operator
authorization remain separate gates.

```sh
uv run --locked --no-sync python -m sigma.rq_matched_workflow register --spec register.json --out protocol.json
uv run --locked --no-sync python -m sigma.rq_matched_workflow packet --spec packet-spec.json --out envelope.json
uv run --locked --no-sync python -m sigma.rq_matched_workflow compare --spec compare-spec.json --out report.json
uv run --locked --no-sync python -m sigma.rq_matched_workflow comparator-plan --spec plan-spec.json --out comparator.json
uv run --locked --no-sync python -m sigma.rq_matched_workflow comparator-replay --spec replay-spec.json --out comparator-report.json
```

Register spec fields: admission (actual captured queued saved-record JSON),
case_sha256, starting_state_sha256, access_sha256, arms (profile names), seeds
(integer list), reviewer_seed. Registration pins new adaptive revision 1;
historical protocol v1 can still be reconstructed by existing APIs. The
operator must capture actual queued admissions and terminal raw records
without modifying them. No command synthesizes an admission.

Additional commands use the same --spec and --out flags: arm-config takes
arm and seed; onp-order takes order (path), expected_order_sha256 and stage.
The latter binds the independently retained exploratory order to the frozen
stage snapshot and block numbers 1..4, with the exact paired/v2 arms.
Review-export takes trials (each with local envelope, admission and result
paths) and rebuilds each packet before emitting only visible packets in opaque order. These commands do not start or authorize runs.

All other specs specify protocol (path) and expected_protocol_sha256
(independently retained). Packet spec additionally specifies arm, seed,
admission and result paths. Export only the visible packet from the returned
envelope for independent review; retain the private mapping and packet hash.
Compare spec optionally specifies case (local frozen exact-oracle case JSON)
and trials (list). Each trial has envelope, admission, result, assessments
(paths), reviewer_id, reviewer_packet_sha256. The assessment file is a JSON
list of evidence-linked rubric rows with reviewer_kind=human, reviewer_id,
finding_id, kind, rigor, importance, alignment, rationale, evidence_ids and
reviewed_packet_sha256. Failed and missing slots are retained; unverified
denominators are not comparative results. No case or no verified cap means
no primary comparable rate.

Comparator-plan spec also requires admission, kind (unaided_single_model or
independent_sampling), sample_count. Its exact frozen starting_input and
plan are written locally. Comparator-replay spec additionally specifies
comparator (path to that output), expected_plan_sha256 and samples (path
to list of locally recorded receipt_id, input_sha256, model, effort,
input_tokens, output_tokens, output). No provider is called; receipts remain
unattested fixtures. The comparator does not yet participate in a unified
cross-arm empirical report. All outputs are owner-only, exclusive-create
files; no overwrite. On rejection no private diagnostic is printed.

See rq_acceptance_yellow.md for preregistered falsification rules. Do not
enable any defaults on fixture success. A lower-context result is not a
scientific gain. Actual trial authorization remains with the operator.
