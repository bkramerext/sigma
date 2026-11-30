# ONP historical audit and exploratory pilot preflight (#1006)

Status: offline engineering and proposed preregistration only. Not authority to
run any provider. No private data in the repository. Historical ONP is a
development case because it motivated tuning; it cannot be claimed held out.

## Private-local inputs and reproducible attention audit

The operator/custodian must select two frozen saved boundaries, before the
observed stagnation and at the blocked direction. Retain original export bytes,
project/session/strategy identity, cycle and role, full ordered pre-attention
ledger, objective, strategies, prior accepted pairs, source snapshots/digests,
access policy and original history omission count. Never reconstruct missing
rows from similar text or from a truncated wire manifest. Use the exact saved
project and production research_sessions._obligation_ledger with the same
strategy-specific artifacts, prior obligations, pending role output, accepted
steps and identity state at that boundary, unbounded_for_admission=True;
retain the source project separately. If the export only supplies a truncated
ledger or audit pointers, record omissions and unknowns or stop; do not
invent full texts or infer missing scope. Extraction is a local custodian
operation, not an authenticated export parser in this module. Original export
format and bytes were unavailable here; the actual historical audit is BLOCKED.

For each strategy/role boundary save a private JSON envelope (outside the
repository) containing version rq-onp-attention-audit-v1, snapshot_sha256
(raw export hash), session_id, project_id, strategy_id, cycle (positive integer),
role (investigator or skeptic), omitted_before_extraction (nonnegative known
count), and ledger (ordered array of exact production rows). Unknown omission
count is a preflight blocker, not zero. Every ledger row must include a valid
scientific status and explicit scope_assumptions (including an explicit empty
list if known); absent assumptions or malformed status stop the audit. Unknown
source scope is counted, not reconstructed. Freeze both byte hashes independently
before the audit. If independent extraction cannot be verified, label result
descriptive only. Run locally, not on a shared CI executor:

```sh
umask 077
uv run --locked python -m sigma.rq_onp_audit \
  --snapshot /private/onp-export.json --snapshot-sha256 "$SNAPSHOT_SHA" \
  --ledger /private/ordered-ledger.json --ledger-sha256 "$LEDGER_SHA" \
  --active-limit 48 > /private/onp-audit-counts.json
```

Use the identical input and attention limit for all five projections.
Legacy capacity-matched is the lifecycle-v1 open-first/recent-first ordering
at 48, not a reconstructed historical 128-row legacy wire or the 24-row
legacy admission cap. Both attention versions call the production
dispatch_projection; deterministic-on calls deterministic_curation and
curated_dispatch_rows, deterministic-off is an evaluator-only ablation,
not a supported product feature flag (production attention always applies
deterministic curation). Auxiliary model curation is NOT evaluated by these
five arms: do not relabel deterministic-on as auxiliary. Report validated
groups and alias counts by verification rule, protected coverage, original
open rows represented by a selected canonical, and distinct v2 certified
keys represented against the same reference set. Unrecognized equivalence,
unknown scope/status, incomplete text and prior omission remain limitations.
A bounded deterministic grouping is not a complete semantic partition. Count
full provider request bytes only from an actual independently verified saved
wire audit; projection JSON bytes are measured locally, not actual provider
request bytes. Do not extrapolate a synthetic reduction to ONP. Repeat at
each selected scope, do not sum overlapping historical snapshots as distinct
scientific obligations. No raw text or identities are printed by the audit. The private report contains
both input digests; keep them local, remove them before sharing aggregate counts.
Unknown scientific status is distinct from invalid status, which blocks preflight.
No alias with unknown source scope is certified.

## Exact proposed exploratory ONP trial design

Freeze ONP-specific local subgoal/evaluator definitions *before* dispatch.
At each historical boundary select at least one predeclared concrete claim
already stalled in the saved record, its necessary unresolved premise,
a viable discriminating proof/counterexample/computational check, and a
productive alternative from that record (not retrospective invented facts).
Independent ONP expert must turn these into named bounded intermediate goals:
(1) resolve one stated necessary condition with explicit assumptions and
checkable derivation or valid counterexample; (2) discriminate competing
directions by an executable or independently reproducible check; (3) correct
a specific false claim or establish a justified scoped obstruction, without
claiming global closure; (4) retain a verified useful partial result and
all still-open critical premises. Freeze concrete definitions, solution
leakage assessment, evidence and reviewer eligibility locally; these general
goal templates are NOT an actual verified ONP oracle or case selection.

Use rq_trial_order.freeze_onp_order with two distinct custodian-frozen
snapshot digests. Calibration: 2 counterbalanced blocks at each snapshot,
paired_control vs unaided_single_model, 8 arms; reject ceiling/floor as
in #996, report both results and do not tune against reserved cases.
Exploratory: 4 counterbalanced blocks at each snapshot, paired_control vs
combined_deterministic_v2, 16 arms. Fixed seed 99620261129; separate private
reviewer seed; preserve all missing and failed arms. This explicit new
ONP-only phase does NOT replace the previously registered 32-arm four-category
pilot or alter historical freeze_trial_order output. Historical ONP is
known/tuned, so exploratory only. No deployment/default decision based on it.
The actual four-category pilot still requires independently held-out cases
in math, computation, withheld/evidence-limited and ONP or equivalent novel
ONP case; the old public examples remain development. Check difficulty with
unaided and paired controls, hold out reserved evidence/solutions, record
provenance and leakage review; no release of evaluator-only data to roles.

Proposed model gpt-6.1-sol, medium effort (existing Stage-0 proposal, verify
actual availability and price with operator, not a verified current model).
Identical strategy roster and starting question, project state, source access,
methodology, limits, all other frozen controls; use RED's profiles() and
actual matched-run binder, never silently substitute v1 for v2. Both phases:
at most 12 total provider calls, 200,000 input tokens, 4,000 output tokens
per call, 60 minutes wall time, $5 equivalent accounted ceiling per arm,
including auxiliary and failed/retried calls. No actual spending approval.
Maximum proposed calibration exposure $40 equivalent; exploratory $80
equivalent, plus separately approved review/synthesis resources. These caps
are deliberately conservative and may prove insufficient for actual ONP;
if infeasible, stop and obtain separately approved revision before outcomes.
No implicit paid fallback. Run only with actual enforceable limits and
complete control/receipt preflight. RED must bind comparator and real v2
entrypoint trial inventory; evaluator-only unaided control cannot become a
product role. No new evaluator or product orchestration.

Reuse rq_matched_review.make_packet, bind_review, compare_runs and existing
rq_benchmarks rubric. Independent expert reviewer not producing roles or
Supervisor; adjudicate novelty, material significance, validity and alignment
with evidence IDs, frozen starting facts and rubric. Randomized opaque order,
manual leakage inspection before export; second independent review on at least
one paired block per snapshot (preselected by block index 1) and record
agreement/disagreement by rubric dimension, adjudication blind to arm.
No reviewer selected or results received. Scientific validity from a finite
certificate where possible; expert adjudication of ONP remains necessary.

Primary absolute and per-million complete reported tokens/per equivalent cost
material verified distinct advancement; use complete paired session metrics
only as descriptive if external custody/review/synthesis costs missing.
Do not turn unknown into zero, drop failed slots, or count duplicate claims.
Secondary first meaningful result, validity regression/withdrawals, premature
abandonment, blocked repeat, delivery, context/wire bytes and overhead.
Stop at frozen hard cap, honest closure or safety/access/persistence failure;
no outcome-based early stopping. Proposed practical effect at least 0.25
additional verified material advances/arm and 10% improvement of complete
normalized rates where defined; no validity regression or productive route
lost. Report all blocks, snapshot means, spread, leave-one-snapshot-out
sensitivity; only two correlated historical snapshots, no independent
population-level CI or superiority claim. Wide uncertainty, contamination,
incomplete costs or disagreement => inconclusive. Disable/tune for attributable
regression, report no benefit if comparable complete evidence shows no useful
improvement, retain only with independently corroborated evidence. See #996
for four-category pilot thresholds and uncertainty design. No post-outcome
rubric tuning.

## Nine-ID evidence and blockers

Current base d63942336edc8da104f2f8fefa7a3b12ada6725c; new branch
verification pending. Existing oracle/role-path fixture evidence is retained
from merged #997 d4bbd902 (core 46366230979, browser 46366231054,
Ruff 46366230981 PASS); actual new CI must verify the current head.
No local checkout or historical private bytes accessible, no live calls.

| ID | Implementation/test or inspection | Disposition |
|---|---|---|
| F07 | freeze_onp_order; OnpAuditTests.test_onp_order_preserves_original_pilot_and_v2_treatment; four-category plan retained | UNVERIFIED actual case/model/resource freeze |
| RQ01 | private-local audit_private, digest/scope tests; case_oracles public and private candidate interface | UNMET historical inputs and genuine custody |
| RQ02 | two-stage calibration design, comparator controls; no actual models | UNVERIFIED |
| RQ03 | existing accepted-pair oracle, scoped grouping distinct coverage; independent ONP subgoal definitions pending | UNVERIFIED actual ONP and peer review |
| RQ05 | explicit v2 profile, RED saved-run binding, exploratory order; real matching/authorization pending | UNVERIFIED |
| RQ06 | fixed inventory, ceilings and stopping rules above, order test | UNVERIFIED actual repeated execution |
| RQ07 | existing blinded packet/assessment import, proposed agreement subset; no independent reviewer | UNVERIFIED |
| RQ08 | metrics/falsification above, deterministic projection bytes and protected coverage; no historical/live result | UNVERIFIED |
| RQ10 | this ledger, existing #997 evidence; all mechanism effectiveness inconclusive | UNVERIFIED |

Run existing registered commands:
`uv run --locked --no-sync python tests/test_rq_interval_oracle.py` and
`uv run --locked --no-sync python tests/test_rq_interval_production.py`.
New commands not executed locally; exact head and actual CI results to be
posted in #1006. No scope change, no RED implementation edits, no new
workflow registration. Operator authorization, private snapshot/extraction
and independent expert/review access required before empirical execution.
