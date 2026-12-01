# Historical calibration: local preparation (no provider calls)

For SIGMA developers and local research operators: use this provider-free
utility to check two genuine historical exports and assemble unsigned inputs
for the initial historical calibration. Four sealed cases are not required.
After independent review and explicit authorization, see the companion
[historical calibration runner](rq_historical_runner.md) for execution.

Preparation never grants permission, retrieves a key,
authenticates people, starts a Session, initializes the campaign journal or
dispatches a request. It does not produce research conclusions. Keep all
originals, sidecars, artifacts, private hashes and identities local.

## 1. Check the two originals

Select a clean independently pinned SIGMA checkout containing this utility.
Create a new canonical absolute private directory outside the checkout,
owner-only (0700), on an isolated local disk, not a shared/cloud-synced
workspace. Use owner-only original copies (0600 or 0400); the utility never
modifies the selected originals. Each original is bounded to 32 MiB of raw
export bytes; larger originals are rejected, not truncated or diagnosed as
corrupt. No symlink, hardlink, device, noncanonical path, same digest, or
input inside the checkout is accepted. Set the variables locally to the
actual paths and independently retained expected digests. A hash calculated
from an untrusted replacement is not an independent commitment.

```sh
umask 077
env -u OPENAI_API_KEY -u SIGMA_RQ_BOUNDED_ARMS_ENABLED \
  uv run --locked --no-sync python -m sigma.rq_historical_prepare \
  --action check --root "$ROOT" --checkout-sha "$CHECKOUT_SHA" \
  --pre-stagnation "$PRE_FILE" --pre-sha256 "$PRE_SHA" \
  --blocked "$BLOCK_FILE" --blocked-sha256 "$BLOCK_SHA"
```

The structural check accepts ordinary v4 product interchange exports (the
actual product decoder validates the zstd/TAR artifact archive and its
checksum, member paths, sizes and inventory) and the previously supported
v1–3 exports. It uses actual lossless product restore into two fresh private
projects, reads the full restored Session roster and verifies the receipt.
Raw export digests remain tied to the exact unmodified input bytes. The
receipt retains original decoded member names/digests; only the product's
existing canonical-to-transitional storage name mapping is permitted for
v4, with the same strict member/content and identity comparisons. Unsupported
content transformations or private diagnostic sections are rejected rather
than discarded. It returns only sanitized stage codes and missing prerequisites.
A failure in one original does not prevent checking the other when the
shared prerequisites are valid.
STRUCTURE_VERIFIED_BOUNDED_INPUT_UNVERIFIED does not establish the actual
scientific stage, a complete projection, permitted sources, or launch
eligibility. Exit 2 is deliberate even when structure is verified.
Return only status codes, never the private artifacts. Shared failures use
a global category; individual exports use their own stage codes.

| Code | Meaning |
|---|---|
| PRIVATE_ROOT_REJECTED / CHECKOUT_REJECTED | Canonical owner-only root or pinned clean checkout failed |
| LOCAL_TRANSPORT_OR_OPT_IN_REJECTED / ORIGINAL_ROSTER_REJECTED | Offline mode or distinct two-export roster failed |
| ORIGINAL_INTEGRITY_OR_PATH_REJECTED | File permissions/path/size or independently retained digest failed |
| EXPORT_DECODER_REJECTED | Product envelope, archive integrity, bounds, or member paths failed |
| PRIVATE_DIAGNOSTICS_UNSUPPORTED | Diagnostic export unsupported; do not strip it |
| HISTORICAL_PROJECT_OR_SESSION_REJECTED | Saved project/session identity, history, active work or liability validation failed |
| RESTORE_DESTINATION_OR_DIGEST_REJECTED | Restore target or exact original digest failed |
| HISTORICAL_REBIND_REJECTED | Copy altered inventory or content beyond permitted identity/storage mapping |
| HISTORICAL_IMPORT_REJECTED / HISTORICAL_RECEIPT_REJECTED | Atomic import or post-copy verification failed |
| EXISTING_CAMPAIGN_OR_OUTPUT_REJECTED / PRIVATE_RESTORE_ROOT_REJECTED | Fresh private preparation destination unavailable |
| BOUNDARY_OR_INDEPENDENT_INPUT_REJECTED / RESTORE_OR_BOUNDED_INPUT_REJECTED / PHYSICAL_PREVIEW_REJECTED | Supplied independent inputs or bounded preview failed |

NO_GO_REJECTED remains the overall result if either original fails, even if
the other structurally verifies. On rejection inspect locally; keep partial
outputs for diagnosis and use a new private root for a new attempt. Do not edit, trim or reconstruct the originals. A later saved
snapshot cannot be truncated to impersonate an earlier stage.

## 2. Supply independent preparation inputs

The same command with --spec and --spec-sha256 can check full actual bounded
previews. Use independently retained input hashes. The utility will not
infer a stage, source policy, objective, original inventory, rubric, model,
pricing, reviewer consent or credential fingerprint. No need to hand-build
eight physical slots. A reference below is exactly
`{"file":"single-local-filename","sha256":"independently-retained-raw-sha256"}`.
All reference files are directly beneath ROOT, owner-only, single-link,
bounded regular files. JSON is strict (no duplicate keys/NaN). Raw source,
custody and scientific-sidecar files are never rewritten.

The independently committed preparation specification has exactly these keys:

| Key | Required local value |
|---|---|
| version | rq-historical-prepare-v1 |
| stages | exact pre_stagnation and blocked keys, each an input reference or null |
| runtime | explicit preview/budget configuration below, or null |
| credential_digest | independently provided bounded credential fingerprint, or null; not bearer key |
| custodian | actual independent custodian identity reference, or null |
| reviewer_seed | preregistered integer, or null |
| review | explicit review declaration below, or null |
| campaign | exact aggregate ceilings below, or null |

A stage input is exactly:

| Key | Value |
|---|---|
| stage, original_sha256 | exact stage name and independently pinned raw original export digest |
| project_id, boundary_session_id, boundary_session_sha256 | independently confirmed original project, latest saved Session ID, exact decoded original Session member byte digest (using the historical export decoder; the raw export digest separately binds the original envelope) |
| strategy_id | selected original primary strategy, first in independent logical starting roster |
| inventory | ref: complete independently audited original-space inventory of the five HISTORY_FIELDS |
| starting | ref: full original-identity logical scientific starting input |
| access | ref: existing bounded_live access record, exact source digest and explicit false acquisition/tools/synthesis flags |
| source | ref: actual raw canonical source snapshot, not a fabricated empty source |
| custody | ref: actual independent custody evidence |
| evaluator, scientific_sidecar | refs below, or both null pending evaluator |

The custodian verifies actual saved stage and completed cycle/role boundary
from contemporaneous original records. The utility checks exact original
latest Session bytes, project and strategy IDs and the attested stage
mapping. It cannot authenticate custody or infer that research was truly
stagnating. The five inventory fields are prior_session_findings,
prior_session_obligations, prior_session_failures, approved_continuations,
initial_question_provenance. Use the original record audit, not a projection
derived from the same candidate preview. For the starting schema use
rq_matched_comparator.scientific_starting_input plus the two provenance
fields from rq_historical_input.freeze_history_projection, in original
identity space. Existing ports check actual source bytes, complete
history/omission metadata, strategy roster and inverse identity mapping.
External methodology/supplied evidence/compiler work or omitted/unknown
history under the current bounded mode are rejected; never remove them.

The evaluator reference points to exact JSON keys version
(rq-historical-evaluator-input-v1), stage, case_id, evaluator_id, objective,
advances (existing array of distinct {id,criterion} rows), and
scientific_sidecar_sha256 (exact raw hash of independently retained
scientific_sidecar). The objective must equal the actual original objective,
not a new formulation. Before outcomes, the independent evaluator records
evidence/oracle, validity, novelty/materiality, full success, useful
negative/correction and method/discard criteria in the private sidecar.
Never expose hidden answers to producing roles. The existing strict
freeze_case and freeze_case_protocol implementations freeze the two
historical cases and exact eight slots, not new rubrics. Do not fabricate
reviewers, case criteria, consent or objective.

The runtime object has exactly model, reasoning_effort, session_settings,
total_output_token_limit, deadline_at (absolute UTC, at most 60 minutes from
preparation), expected_limits (the actual seven existing campaign.LIMITS
keys: call_limit, input_token_limit, output_tokens_per_call,
total_output_token_limit, cost_limit_usd, input_price_per_million,
output_price_per_million), pricing_reviewed_at (independently reviewed
timezone-aware timestamp), schedule_seconds (eight positive prospective
wall-time estimates in exact frozen order, or null), contingency_seconds.
The utility checks explicit catalog model/effort and pinned repository rates
against the independently provided rates and actual preview ledger; it does
not verify current market rates. It rejects mismatched settings, unsupported
strategy selection or scientific input, and infeasible cumulative schedule.
The four unaided slots reserve the exact actual comparator wire on copied
ledgers without dispatch. Future paired wires, actual latency, costs and
scientific success remain unverified. Missing estimates are NO_GO. A common
frozen deadline must fit the serial order including contingency; a shorter
actual run is not guaranteed. Do not extend approved deadlines or retry
consumed allocations. Keep preparation unapproved until actual inputs ready.

The review object has exact keys reviewers (distinct actual opaque IDs),
consents (ID -> reference to the actual independently retained consent
record), producers (explicit producing/tuning identity references disjoint
from reviewers), blocks (four ordered rows with case_key, block, primary,
secondary; secondary is null except one complete matched block), limits
(exact seven campaign.LIMITS; one call reserved per human review, not an
actual provider call). Each consent record has version
rq-historical-review-consent-v1, reviewer_id, phase historical_calibration,
protocol_sha256 (the exact frozen two-case protocol), qualified true,
independent true, prior_answer_exposure false, consents true. Obtain the
unsigned draft protocol before seeking scope-specific consent; old consent
cannot be reused after a case/criterion change.
These declarations must be genuinely checked by the custodian, not generated
by the utility. Metadata cannot authenticate real people, aliases, consent,
expert qualifications or lack of leakage. The native review validator
requires primary for each slot and secondary for both members of the same
matched block, distinct from primary. Explicit producer/tuner identities may
not also be evaluator or reviewer identities. Review allocations are ordered
by a domain-separated deterministic rank from the preregistered reviewer
seed, protocol digest and review slot ID, independently of treatment or input
block order. This does not guarantee adjacent counterparts never occur by
chance or that real reviewers cannot infer treatment. No reviewer is executed
or assigned
invented credentials.

The campaign object has exact positive integer keys total_cost_nanos,
total_calls, total_input, total_output. Allocation must fit the existing
max $40 total / $32 treatment / $8 review, <=$4 per treatment, <=12 paired
calls, <=200k input, <=4k output/call, <=48k total output, comparator one call.
These are hard ceilings, not actual charges or authorization. Human review
time/fees unknown. Treatments first in exact frozen order, followed by
preassigned human review allocations.

## 3. Prepare unsigned native inputs

Run only after the independent inputs are available. Reuse the original
variables from step 1 and actual independently retained spec reference.
No API key, live consent or bounded-arm enablement is needed.

```sh
env -u OPENAI_API_KEY -u SIGMA_RQ_BOUNDED_ARMS_ENABLED \
  uv run --locked --no-sync python -m sigma.rq_historical_prepare \
  --action prepare --root "$ROOT" --checkout-sha "$CHECKOUT_SHA" \
  --pre-stagnation "$PRE_FILE" --pre-sha256 "$PRE_SHA" \
  --blocked "$BLOCK_FILE" --blocked-sha256 "$BLOCK_SHA" \
  --spec preparation-input.json --spec-sha256 "$SPEC_SHA"
```

The check action never validates full assembly, even with a supplied review
or campaign declaration. Draft status explicitly identifies those supplied
but unvalidated inputs and the remaining assembly.

If required inputs are missing, the utility can create two verified private
draft contexts and an unsigned draft protocol trio when feasible, reports
NO_GO_INPUTS_OR_APPROVAL_PENDING, exit 2. No fake binding or credential.
For a complete candidate it creates four independent restored physical
projects per stage in prepare-projects, validates actual preview, logical
history and exact binding for all eight, validates the ten review allocations
and entire campaign, writes the existing eight native JSON artifacts,
eight private slot context sidecars and finally unsigned-preparation.json
with exact artifact references, scope commitments and projects root.
UNSIGNED_CANDIDATE_PREPARED (exit 0) means only that offline preparation
succeeded. All launch/custody/science/enforcement flags remain false.
There is no authorization.json, consent, runnable run-spec, journal, review
claim or result created by this utility. Serial deadline feasibility is
rechecked after all candidate files are written, immediately before the
completion marker. Failed partial output is not usable as a complete
candidate; never overwrite it.

Only after independent real custody/reviewer/model/rate and budget
verification, separate phase-specific authorization and fresh deadline
feasibility may the operator/custodian use the unsigned artifact references
to create the existing exact native authorization manifest and independent
consent/run-spec in accordance with rq_historical_runner.md. Keep the
independently expected digests separately; the utility's own artifact hashes
are not authorization. The actual runner must use the recorded private
projects_root and identical environment/settings; its existing preflight
still returns NO_GO, and actual execution is a separate explicit decision.
No later phase, budget extension or scientific outcome is authorized.
