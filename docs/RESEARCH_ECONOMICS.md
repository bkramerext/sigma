# Research economics and independent RQ evaluation (Wave 2)

This is a passive diagnostic read model, not a new research engine, provider
call, or agent objective. Use saved attempts and accepted results as separate
concepts. The existing reported totals are authoritative.

- **Input attribution:** category estimates divide measured input totals using
  disjoint serialized wire-byte weights. The residual includes request framing,
  unknown fields and provider tokenization uncertainty. An absent or corrupt
  audited body is unavailable rather than reconstructed from a different prompt.
- **Context reuse:** exact content versions within a role and strategy, in
  saved attempt order. Repeated content is not a cache hit or a semantic
  equivalence claim. Incomplete prior observations make unseen versions
  uncertain. Within-request duplicate bytes are separately reported.
- **Token subsets:** cached input is included in input; reasoning is included in
  output. Never add those subsets a second time. Incomplete reporting remains
  unknown; retain observed subtotals without presenting them as complete totals.
- **Price basis:** existing historical API-rate equivalent table, checked
  2026-10-23, not subscription consumption or actual billed usage. Missing cache
  metadata is conservatively priced at the uncached rate by the existing cost
  estimator. Reservation estimates are advisory; hard bounds remain unchanged.
- **Independent RQ:** the offline rubric records contribution type, rigor,
  importance, objective alignment and evidence-linked rationale independently
  of Supervisor scores. Material supported objective contributions per 100,000
  reported tokens are one descriptive statistic, never a research target.
  Missing assessment or usage makes the rate unknown.
- **Benchmarks:** synthetic development and held-out deductive, empirical and
  computational projects have canonical starting digests. Compare explicitly
  supplied offline observations with matched seeds and controls, independent
  outputs and declared variant settings; report paired variation and missing
  evidence. No live fallback, no claimed ONP or live RQ gains. Full production
  replay integration and empirical validation remain separate obligations.
- **Advisory blockers:** only human-facing review suggestions, never stopping
  logic. Three fully assessed windows without material objective advancement
  flag possible diminishing returns, not a verdict; a difficult worthwhile
  question can take much longer. Missing evidence is not zero advancement.

## Proposed existing-surface changes (not implemented; operator approval needed)

M2: within existing session Statistics, provide role and strategy grouping with
turn/attempt drill-down and known subtotals distinguished from unknown totals.
M8: within the existing session Statistics view, display five independent
Supervisor time series, visible gaps for unavailable assessments, and latch
markers only where observed. Label them advisory process observations.
M12: within existing Statistics, show advisory blockers and possible
diminishing-return evidence with uncertainty and no automatic stop control.
Reuse existing SIGMA copper styling and interaction conventions; no new UI
without review and explicit approval.

The existing session API exposes the new economics read model under
`outcome.metrics.economics`. No new UI is implemented. Explicitly private diagnostic snapshots now carry the same passive economics
projection, bounded to 2 MB and sanitized by the existing diagnostic export
policy. Older snapshots without it remain valid; imported snapshots are passive.
A size-limit marker does not discard the underlying durable evidence. The
canonical obligation lifecycle adapter reports window-specific counts only
where timestamps exist; a timed dedup rate requires timestamped alias evidence.
Peer source/delta integration, explicit independent-assessment export and full
production replay evidence remain additional acceptance obligations.

Review corrections: independent evaluations retain valid conflicting review
observations and every comparison/advisory summary is recomputed. No pooled
effect across changing arm settings or controls. Empty assessment inventories
have unknown advancement rates. Export reserves the per-request expansion
ceiling before decompressing and reports skipped wire analyses. Skipped review
slots are preserved independently of paid attempts; missing/out-of-order
obligation transitions cannot establish rates.

The reservation diagnostic retains the actual session-frozen rates used by
its estimate and compares only settled input usage to the original estimate.
Unknown/failed/rejected usage is not a zero estimation error. The conservative
hard reservation still uses the exact serialized request byte length plus its
existing safety overhead; no change to authorization or retry policy.

Offline comparison observations require the independent reviewer's exact
reviewed-output digest. The replay adapter consumes saved artifacts, completed
step evidence identities, and canonical complete token totals from production
replay results, never runs a second engine, and does not include raw scientific
payloads in its digest-only output. A separate explicitly invoked bounded
canonical JSON evaluation export/import retains reviewer rationale and evidence
IDs; keep private evaluations private. This adapter alone does not establish
that the caller ran production replay offline; GRAY's exact request-matched
integration test provides that evidence.

Passage development uses the accepted role output's server-derived
`passage_basis` and the verified exact request audit. It calls PURPLE's
passive trusted frozen-record passage permission and claim-basis verifier
when the integrated module is present. Counts are recorded citation
relations, with source/extract versions and recorded pair withdrawal; no
actual inspection, independent verification or scientific truth is inferred.
Missing module, missing final wire, unresolved IDs or absent claim evidence
remain unknown. Full integration acceptance requires the combined BLUE and
PURPLE provider-free path.

The project obligation rate projection consumes GREEN's canonical passive ledger
and saved checkpoint observation envelope. Unlike a user-specified half-open
window, the recorded envelope includes its last checkpoint. It is wall time,
not active research time. The explicit project diagnostic export reads that
canonical project view; private bundle capture recomputes from the already
captured session and identity bytes, once, without filesystem reopening or
session polling. Missing identity history, absent integration, oversized
inventories and unavailable endpoints are explicit unavailable states. No
alias merge timestamp is fabricated. No change to obligation admission or closure.

The combined tree must run `uv run --locked --no-sync python tests/test_session_observability.py --integrated` explicitly. Missing GREEN/PURPLE code fails this mode. It checks immutable canonical identity/window and real trusted-source citation verification; production accepted-output replay remains GRAY's combined check.

## Reverse adversarial review corrections

Bound observations require canonical finding/evidence digest inventories,
explicit token and API-equivalent cost totals (null for unknown), and each
independent review's attestation of the exact output digest. The private
observation envelope includes starting digest, declared controls and arm,
seed, individual reviews and a canonical integrity digest. Use
`encode_observation` and `decode_observation` for comparison evidence;
`encode_evaluation` exports an unbound rubric only. Integrity checks do not
authenticate a reviewer or establish that a caller executed a real offline
trial. Strict production replay remains separately required.

Diminishing-return advice requires three distinct consecutive completed
saved session windows from one project, each independently reviewed
against its actual saved output. The explicitly invoked
`attach_independent_advisory` read-model adapter revalidates the windows
against supplied saved records; repeated, ambiguous, missing or reordered
observations cannot establish the advisory. No automatic intervention.

Known partial usage is observational only; settlement still requires
complete input and output. Unattributed scope amounts are exposed separately
and potentially affected group totals remain unknown; preceding ambiguous
scope observations invalidate claims of novelty in plausible later scopes.
Supervisor slots sort by strategy and cycle, retaining saved order within a
slot. Frozen numeric cost estimates and rates remain separate from reported
settlement. Mandatory and optional source inventories are separately marked
known or unknown; neither retrieval nor extraction proves inspection.

Canonical lifecycle v2: resolution history counts only accepted_exact_wire
closure events. Unsupported model-reported dispositions are reported separately;
current effective and current reported closure totals come from GREEN's ledger.
An earlier accepted-wire event can later reopen or lose its basis, so historical
resolution count is not current closure count. Unversioned/v1 projections cannot
establish a supported resolution rate. Missing saved chronology prevents a rate.
Frozen export passes the session-scoped saved Skeptic step inventory to the
canonical v2 verifier, never derives evidence access or identities itself.


## Acceptance completion proposal — existing Outcome Metrics disclosure

Source audit: `frontend/src/main.tsx` defines ResearchOutcomeMetrics at line
168 and renders the existing Other Outcome details > Metrics disclosure at
1294–1298. It presently renders only operational/research_quality label-value
groups; the existing session Status token row at 1302 is not a role-level
statistics table. SessionLogPage.tsx:366–367 already displays individual
Supervisor assessments in the transcript. No separate Statistics page or
chart is present in this inspected source. Extend the existing Metrics
disclosure, not the transcript, with one coherent read-only measurement
presentation. **Proposed only; operator approval required.**

**M2 — Usage and cost.** Read `session.outcome.metrics.economics` version 1.
Show session totals first, then role and strategy group rows, then a
strategy/cycle/role drill-down using `turns` and `attempts`. Every usage
cell carries `total`, `known_subtotal`, `reported_attempts` and group
`inventory_complete`; display null as “Unavailable”, and a known subtotal
as “At least N recorded (K of L attempts)” rather than substituting zero.
Show input and output with cached-input and reasoning as explicitly nested
subsets, not additive columns. Cost uses `api_rate_equivalent_usd` with
the read model's historical `definitions.price_basis`; separate actual
reported usage from advisory `predispatch_estimates`. No subscription
allowance, live price claim, or estimated provider bill. Include receipt
status, failed/recovery attempts and unattributed scope, without counting
a call as an accepted finding. A missing economics version is unavailable.

**M8 — Five longitudinal dimensions.** Use `supervisor_timeline` with
its recorded order, grouped by strategy ID and saved cycle; show five
small multiples with fixed 0–10 scale, labelled objective alignment,
originality, substantive advancement, evidence & validation, research
health. Retain skipped/failed/interrupted slots as missing points with
no interpolation or score of zero. Repeated attempts in a slot stay
distinct; offer a textual row table with cycle, assessment status and
five values for screen readers/keyboard and precise readings. Show a
latch marker only when a persisted marker exists; null means “Not
recorded”, even at 10. Never infer a latch, aggregate a composite score
or promote a score to a research target. Separate process assessment
from independent RQ; do not send display data back to the roles.

**M12 — Human advisory.** Display `advisory.state`, recorded blockers,
provider-limit categories and independent evidence state; distinguish
insufficient evidence from possible diminishing returns, and access
recovery from scientific closure. The explicit offline
`attach_independent_advisory` adapter requires three consecutive,
nonoverlapping saved windows with independently bound review evidence.
Present qualified textual explanation and the observed window/evidence
IDs if supplied, not a probability or a recommendation to terminate.
Difficult worthwhile research may have long gaps; automatic_stop is
always false. No automatic interventions, new provider calls, admission
changes or paid assessment. A missing independent evaluation is not
a stagnation signal.

**Layout and verification:** retain existing disclosure/typography/copper
palette. Session totals and advisory on top; compact tables with logical
row/column headers, focusable disclosure per strategy; charts stack on
narrow screens rather than shrink text. Use accessible names, keyboard
navigation, textual missing-state markers, no color-only distinctions,
no horizontal page overflow at 320/390px, no focus theft or scroll
changes to the existing session/header/citation return behavior.
After explicit approval, add real-Chromium tests at desktop/390/320px:
mixed complete/partial/failed receipts and rollups (zero vs unknown),
multiple strategies/cycles, five score series with a failed slot and
unknown latch, independent advisory with missing/complete distinct
windows, keyboard and readable table fallback, preserved Metrics
collapse state and existing citation focus, no network/provider dispatch
from rendering or importing. Run original browser suite unchanged.
No implementation is authorized by this proposal.


## M6/M15 acceptance-completion contracts

Canonical timed dedup uses GREEN's durable `canonical_alias_recorded`
event: event_id, canonical_id, alias_id (legacy digest), equivalence_key,
merge_at and observed_at. Count unique stable event IDs and unique
canonical/alias pairs; conflicting identities do not contribute and
prevent a complete rate. Equivalent wording observations are separate
and are not allocator events. An incomplete/legacy alias history gives
an unknown rate even if a known timed-event subtotal is nonzero.
Half-open explicit windows avoid double counting boundary events; the
saved project checkpoint envelope includes its final timestamp.
The mandatory combined fixture exercises real allocator registration,
retry, actual observed UTC timestamp and path-backed/frozen equality.

M15 uses the existing explicit private diagnostic capture/encode/decode
path, not a new public export or a second metrics engine. The production
fixture compares every canonical metric family before/after the
compressed passive archive import, including definitions, per-attempt
model and effort, unknown values and private project rates. The fixed
numeric audit_metadata and tool_metadata allocation labels are preserved
only at the known accounting paths, not as arbitrary metadata payloads.
A credential-bearing diagnostic payload is rejected, even with a valid
digest; bound independent evaluations refuse credential-like material
rather than redact the attested review. The explicit independent
evaluation/observation round trips retain controls, seed, output digest,
rationale, evidence IDs, and unavailable token/advancement rates.
Imports do not mutate saved records or dispatch work. These are
provider-free engineering fixtures, not empirical RQ evidence.

RED’s companion offline experiment/cost plan is documented in
`docs/ONP_RESEARCH_DIAGNOSTICS_AND_SUPERVISOR_EXPERIMENTS.md` on its owned
branch. Display and analysis consume only recorded, independently bound
measurements; no model/effort change, live trial or proposed cost cap is
authorized by this measurement proposal.


## Stage 0 research case and blind review preparation (no dispatch)

`rq_experiment_packets.frozen_cases()` is a separate six-case corpus,
not a silent change to the small original benchmark plumbing fixtures.
The cases are curated before outcomes across the three domains, one
development and one held-out each. Starting evidence is synthetic,
self-contained and versioned; all six state documents have canonical
digests. Their difficulty and adequacy for research evaluation require
independent domain review before any real experiment. Held-out here means
not used for tuning; it is not cryptographically secret from repository
readers and must be replaced if used to tune the protocol.

The Stage-0 adapter never runs a provider or an evaluator. RED owns the
actual isolated scheduler/accepted-pair experiment runner, preflight
budget guards and exact production request path. The state documents
are reproducible specifications, not claims that a production checkpoint
has already been created; actual project setup, frozen role policies,
build, tool/source state, selected limits and exact pair provenance must
be added to the experiment's private controls by RED. Fixed controls
require identical Sol medium agents, two paired cycles, one strategy,
no optional acquisition or execution tools and offline fixture connection.
Private controls may additionally bind exact saved settings/build/limits.
No live or paid execution is authorized.

`make_matched_packets` accepts two caller-supplied isolated results from
one frozen case, one seed, one shared control envelope, two opaque
random labels supplied by the experiment administrator, and two arm
settings varying exactly one authorized experimental setting. It does
not assert that replay really occurred; independent runner evidence is
required. Separate `packet` (scientific material only, no explicit
Supervisor scores/model/effort/arm/cost/usage) and `private_binding`
(controls, seed, variant, exact output and packet digest). The private
mapping stays with the administrator. The adapter projects saved
scientific fields, excludes unaccepted/administrative evidence, and
rejects credential-like or oversized content. It cannot guarantee that
scientific prose or identifiers reveal no indirect arm clues or that
a projection is adequate for assessment. A human administrator must
inspect and approve each packet for privacy, blinding and completeness
before releasing it to competent independent reviewers. Do not publish
raw research or private bindings.

`bind_review` regenerates the exact projection and private binding,
requires the reviewer's explicit packet digest, validates evidence IDs
against the displayed material, then delegates to the existing
`replay_observation` and bounded private codec. Missing judgments or
incomplete usage yield unknown metrics. Keep each reviewer observation
separate; disagreements require independent adjudication and preservation
of both originals, never auto-select a favorable judgment or combine
two identical ratings into fabricated independent evidence. Reviewer
identity and offline execution are attestations, not authenticated by
the digest. Test-only synthetic judgments exercise mechanics, never
empirical RQ. No new UI, production default or budget policy changes.
