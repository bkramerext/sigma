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
(integer list), reviewer_seed. New registration uses rq-matched-run-v3:
adaptive revision 1 plus a per-arm verification_dependency_version map.
Only combined adaptive attention-v2 arms pin verification-result-v1; every
other arm requires the field to be absent from admission and terminal result.
The saved arm must match the pin exactly. Historical v1/v2 protocols and
digests can still be reconstructed by the existing APIs, but neither version
pins this verification behavior; do not use them to qualify new comparisons.
The operator must capture actual queued admissions and terminal raw records
without modifying them. No command synthesizes an admission.

Additional commands use the same --spec and --out flags: arm-config takes
arm and seed (v3 includes the required verification marker or null);
onp-order takes order (path), expected_order_sha256 and stage. Historical
v2 and current v3 bind the same canonical ONP order without changing its digest.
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

## Pilot-readiness accounting and baseline boundary (#1017)

The existing T114 draft, `scripts/t114_cumulative_dry_run.py`, plans opaque
paired slots and audits retention. It does not start research or persist
a baseline. T146's actual `sigma.increment22_baseline.dispatch_turn` invokes
a caller-supplied transport under the shared hard ledger and retains uncertain
reservations; its historical four-turn runner used caller-managed transcript
and ledger files. The matched comparator above is independent sampling or
one unaided response, **not** a competitive persistent single-role baseline.
The existing architecture-profile suite now also exercises the T146 dispatch
boundary with caller-saved/reloaded history and ledger, separate arm state and
ambiguous refusal; this is a fixture, not an autonomous longitudinal runner.
A shared aggregate reservation across multiple SIGMA sessions, equivalent tool
permissions and persistence/recovery of both actual arms remain prerequisites.

An optional compare trial may supply `recorded_overhead` (private JSON path)
and `expected_overhead_sha256` (independently retained canonical digest).
The inventory must bind version `rq-recorded-overhead-v1`, run_sha256,
packet_sha256 and review_sha256 to the exact rebuilt run/packet/review and
include categories retrieval, tool, synthesis and independent_review, each
with inventory_status (complete or unknown) and calls. Each call supplies
call_id, purpose, status, cost_bound_usd and the ledger's settled input/output
counts or held input_token_bound/output_token_reservation. A settled receipt,
when retained, supplies receipt (private provider response object) and its
canonical receipt_sha256; receipt usage must agree with settlement. Missing
receipt or provider receipt identity is unknown. IDs, receipt identities and
receipt hashes cannot be reused across trials.
Do not supply zero for absent evidence. A complete empty inventory is a
custodian assertion, not proof of no spend; non-provider tool cost is not
measured by a provider ledger.

The report adds a session purpose/status partition, separate external
categories, treatment known/held totals, separately reported independent
reviewer usage and aggregate post-hoc cap-overrun detection. It does not
declare a combined pre-dispatch cap, actual charge, authenticated custody,
complete experiment denominator or empirical effect. External treatment
known/held spend over the registered cap disqualifies session comparison;
recorded rates are not a substitute for authorization. The private external
receipt inventory is never exported in a blinded packet or report.

### Persistent single-role fixture adapter

The Coordinator authorized a narrow offline persistent adapter on #1017.
Use the existing `comparator-plan` command with kind
`persistent_single_role`, sample_count (total turns), seed (registered slot)
and session_turns (two or more positive per-session counts summing to
sample_count). It freezes the same scientific input, model/effort, access
and starting-state digests, aggregate shared hard ledger and wall allowance.
It deliberately does **not** dispatch tools or contact providers.

With the existing workflow command, use `baseline-fixture-status` or
`baseline-fixture-step` and the same protocol/expected_protocol_sha256,
admission, comparator, expected_plan_sha256 and private journal directory.
The status operation initializes or reconstructs the journal without any
transport; next_request_sha256 identifies the exact next request. The step
operation additionally takes fixture (a private file containing that
request_sha256 and a recorded response object). No command constructs a
provider client. Use a new private directory for each independently assigned
arm; do not copy a journal to retry a stopped arm. Journal reservation and
result files are exclusive-created, fsynced, and replay-validated under a
process lock. Exact requests and responses stay private. An unresolved
reservation at restart becomes unknown with full held liability and no retry.
Prior accepted responses carry into subsequent scheduled sessions.

The transport-injected adapter reuses T146 dispatch_turn and its shared
ledger; it saves that exact reservation before invoking the fixture, compares
settlement against the existing ledger helpers and never rewrites prior
records. It is not an authorized live runner. The SIGMA-side aggregate guard
across multiple saved product Sessions, tool execution/source parity,
blinded baseline packet integration, external receipt custody and measured
longitudinal results remain unverified.

A recorded fixture with a mismatched next-request digest is rejected before
reservation or transport. The preflight also reports a budget-cap stop if
even the next conservative reservation will not fit. The journal is a
private POSIX filesystem mechanism (local lock and fsync), not an
authenticated or rollback-proof store; independent custody and retention
remain mandatory.

Treatment external settlement and held cost must be at least the equivalent
amount under the frozen arm rates. Higher recorded liability is retained;
reviewer cost remains separately recorded and its price basis unverified.
Known saved provider response IDs (including audit response IDs) fence external
receipt reuse across all submitted trials. Missing saved response identities
leave disjointness unverified, even if the supplied external inventory is complete.

### Optional external request-cap evidence (v2 inventory)

The existing compare command also accepts rq-recorded-overhead-v2. A retained
provider request may supply request_body (exact UTF-8 JSON text) and
request_body_sha256 (SHA-256 of those exact bytes). The evaluator validates
the digest and observes the positive integer max_output_tokens field of a
Responses-style request. Duplicate JSON fields and nonfinite JSON constants
are rejected as ambiguous or invalid.
Unsupported or missing caps remain unknown, but independently observable
input-byte bounds and minimum input liability are still checked. It reuses
the frozen treatment ledger reservation helper on an empty ledger to
identify a request that could never fit even in an empty arm. A requested cap
above the frozen ceiling, reported usage above the request cap, or an unknown
hold below the reconstructed reservation disqualifies session comparison.
Reviewer resources remain separate. Raw requests never appear in the report;
only observed cap values, missing counts and violations do. Historical v1
inventories retain their previous interpretation. This is a post-hoc audit
of independently retained evidence, NOT verification of actual pre-dispatch
ordering, concurrent combined headroom, non-provider tool computation or
custody. The complete combined enforcement gate remains false.

### General case expert adjudication (offline)

The optional compare case may instead use `rq-general-case-v1`, frozen before
outcomes using `sigma.rq_case_adjudication.freeze_case(definition)`. The
definition contains exactly version, case_id, category (onp, mathematical,
computational, evidence-limited), partition (development,
historical_exploratory, sealed_candidate), objective, evaluator_id (versioned
expert rubric identifier), rubric (existing rq-independent-v1), advances
(list of distinct {id, criterion} objects), starting_state_sha256,
access_sha256, source_snapshot_sha256 and custody_commitment_sha256. The
function adds the canonical sha256. Register that digest as case_sha256;
starting-state and access digests and actual admission objective must match.
Source and custody hashes are declarations, not authenticated provenance.
Never include evaluator-only answers in researcher inputs or public files.

The administrator separately provides the frozen case criteria to the blinded
reviewer. In the existing human assessment rows, additionally supply
reviewed_case_sha256, advance_id (one predeclared ID per finding, or null)
and advance_verdict (supported, unsupported, unknown, not_applicable).
Supported requires a new/refined/corrected material objective contribution
with supported rigor, citing its own committed Investigator/Skeptic pair.
Unsupported names a predeclared advance that the finding fails to establish;
not_applicable names no advance. Unknown or missing assessment suppresses
the entire count. The existing packet digest and human reviewer identity
binding still applies. Duplicate assessment rows, mismatched case or evidence,
and unbound committed pairs are rejected; accepted later withdrawals remove
advances. Multiple valid findings for the same advance count once. Distinct
criterion definitions and reviewer independence require actual custodian/expert
judgment; a digest cannot certify either. The report includes a descriptive
general_rq_advance_count and adjudication status, separate from deterministic
finite certificates. No general-case primary comparison rates are emitted
until a separate complete aggregate denominator and empirical eligibility
gate exists. This is not authorization or a claim of live research quality.
