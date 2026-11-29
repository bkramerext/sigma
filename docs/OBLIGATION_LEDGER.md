# Obligation ledger projection (ONP O1–O11)

This is a backend read-model contract, not a new UI or a claim of improved RQ.
Use `sigma.research_sessions.project_obligation_ledger(path)` to read saved
obligations and their original observations without allocating IDs, performing
provider work, or editing accepted history. The project-local alias state and
existing artifacts remain authoritative. Legacy unknown timestamps and basis
availability are not invented. A review is a model-reported judgment, not an
independently verified result. An unchanged source failure is not evidence of
scientific refutation.

The proposed operator-reviewed view is a read-only expansion of existing session
history (no new UI implemented): counts by status, an obligation's source
references and historical dispositions, and a list of prerequisite IDs and
currently blocking prerequisites. Use existing SIGMA disclosure and tooltip
patterns; show omitted/missing history explicitly. Preserve access to the
original artifacts and do not grant citation permission simply by navigating
to a pointer. The view would not rank research or incentivize closure rates.
Operator approval and real browser verification remain necessary for O11.

Equivalence is conservative and scoped: finite request-operator paraphrases
with identical proposition bodies and case-sensitive assumptions. No fuzzy
semantic matching, no model calls, no equivalence inferred from approximate
embedding similarity or overlapping words. Original texts and historical
identifiers remain available in the source. The copy hook migrates legacy
project-dependent digest aliases while maintaining independent local namespaces.
Unknown propositions stay separate; no universal logical equivalence is claimed.

Importance is advisory from already recorded objective-impact assessments. New
optional dependency declarations use only supplied obligation IDs and a specific
rationale, reject unknown references and cycles, and cannot close dependent
issues automatically. Each addressed obligation still needs an independently
supplied, eligible evidence reference and specific justification. Saved legacy
claims without adequate provenance are unverified, never independent proof.

Resource tradeoff: read-only history projection visits saved artifacts and
observations once, plus identity lookup and dependency validation. It is
intentionally not sent as a full per-turn prompt. The existing bounded context
ledger remains bounded by the existing context limits; original history stays
in saved records. Project copies preserve prior aliases; legacy incomplete
information and ambiguous collisions are not fabricated. Native whole-process
memory and combined integration evidence remain subject to CI and final replay.


## Recorded versus supported disposition (projection version 2)

`reported_counts` preserves saved disposition claims. Effective `counts` and
`status` distinguish a currently supported closure from a merely reported
closure. `accepted_exact_wire` means the completed saved Skeptic output
matches the review and the integrity-checked request provides the required
basis under the applicable catalog. It is not independent scientific proof.
`accepted_basis_unavailable` includes old records with no adequate request
audit. Retraction or invalidated prerequisites block current support without
erasing the recorded disposition. No new provider work is performed.

Offline callers supply frozen session-scoped Skeptic steps via
`accepted_steps`; without them the view is conservative. The bounded
prior-session snapshot prioritizes supported prerequisite rows alongside open
dependents. Missing/omitted prerequisites cannot enable closure. Chronology
uses timezone-aware saved artifact times, and unknown cross-session ordering
is disclosed rather than inferred from session creation order.

Operational source blockers retain pending and historical attempts, distinguish
same-version access recovery from a different/unknown version, and never
convert recovery into scientific resolution. Access notes with an explicit
immutable source ID, version digest and cause digest may share a conservative
identity; unqualified prose is not assumed to refer to the same source.
No additional mandatory structured output is introduced.


## Timestamped canonical alias events (M6 producer)

The existing atomic identity member now stores `alias_events` keyed by a stable
SHA-256 event ID (canonical compact ID and original legacy digest). It records
the actual UTC allocation transaction time only when a new distinct
unambiguous digest joins an established group. No event for a group's first
identity, identical retry, legacy registration already present, or rebased
copy aliases. The stored original alias ID and event ID/time survive copy and
export. A strategy-ID rebase updates the event's group reference against the
authoritative copied group map, retaining its original equivalence key, event
ID, alias digest and timestamp. Events with a group mismatch or a timestamp
before recording started are rejected; a clock regression cannot commit such
an event. Later ambiguous aliases remain in saved event history but are excluded
from supported measurement. No historical times are backfilled. This measures
actual canonical alias recording, not when a proposition was first uttered.

The passive v2 projection appends `canonical_alias_recorded` events to the
matching row's `alias_observations` with `event_id`, `canonical_id`, `alias_id`,
`equivalence_key`, and identical aware `merge_at`/`observed_at` timestamps.
`equivalent_original_observed` remains a separate text-observation event, not
a timed merge. `alias_history_complete` is false for pre-instrumentation
history, known ambiguity, or events without a saved projected obligation.
`alias_history_recording_started_at`, `ambiguous_alias_event_count`, and
`unmapped_alias_event_count` qualify the inventory. Count distinct supported
event IDs within the chosen window even if coverage is incomplete, but do not
claim a complete deduplication rate from incomplete history. No new prompt
fields, provider calls or live clocks in the read path.

## Unified Persistent Research Knowledge proposal (O11 + E11)

**Proposal only; explicit operator approval required before UI/API coding.**
Co-authored contract with PURPLE's source-quality assessment (issue #942).
Existing surface audit at green combined candidate 961f99bc:
`frontend/src/main.tsx` ResearchWorkspace renders Current understanding before
the session list (2381); ResearchSessionContents renders expandable Research
artifacts (1276–1285), including open obligations and model-reported
dispositions. Outcome provenance already identifies owning artifact/session.
`revealEvidence` (2150) opens the owning session, evidence disclosure and
artifact, focuses it and announces the location; reuse it, don't create
parallel navigation. `ProjectDescriptionEditor.tsx` 270–324 has accessible
Source Material disclosure and editable evidence rows; session source warning
already reveals it. Preserve that behavior and its guest restrictions.
Current Understanding is a synthesis, not the canonical ledger; do not
repurpose Research Standards or existing editable source controls.

**Placement and interaction.** One collapsed "Persistent research knowledge"
disclosure immediately after Current understanding and before the existing
session list; two stacked subsections, Obligations and Source quality. No
new route, dialog, menu, polling loop or mandatory workflow. Header summary
shows effective open/blocked/addressed totals plus an explicit unavailable
state; expanding loads one authorized project-scoped passive snapshot.
Use existing meaningful session/collaboration revision refresh, no live
provider work. Preserve expansion/focus on refresh and ignore stale responses
after project switches. Show a short status list and optional status/strategy
filter (view-only, default all); expand a row for original observation
history, aliases, chronology, advisory importance, specific justification,
prerequisite IDs and blocking prerequisites. Distinguish reported disposition
from effective supported closure; include retracted/superseded and unknown,
reopening and invalidation reason. Dependency links reveal the corresponding
ledger row; source links use existing evidence pointer/revealEvidence only
when same project and authorized original available. Never turn pointers into
citation permissions. No scoring, priority enforcement or editing.

**Source quality.** Session-scoped read-only rows keyed by source ID + content
SHA-256 + extract SHA-256; recorded retrieval/publication times or unknown.
Separate transport (retrieved/unavailable/unknown), substantive extraction
(adequate/partial/inadequate/unknown and typed reason), saved-extract remainder
(unavailable remainder/no known truncation/unknown), and inspection provenance:
distinct exact supplied passage IDs, reported cited/claimed-inspected subsets,
independent verification not established. No coverage percentage without a
known same-version denominator; no-known-truncation does not mean complete.
Keep old/retracted/contradictory versions visible as historical evidence
without permitting new use, and show acquisition attempt/recovery separately
from scientific closure. Optional sources remain session-specific, never
auto-added to editable Source Material. Match existing source row only with
exact version/session attribution, not a URL that may have been edited.

**Read contract (proposed, no endpoint added).** Existing GET
`/api/projects/current-understanding?path=...` and
`/api/projects/research-sessions/{session_id}?path=...` in api.py expose
existing views; neither is the full project ledger. Add a single authorized
GET `/api/projects/persistent-research-knowledge?path=...` only after approval.
Reuse `project_obligation_ledger(path)` for canonical v2 rows, counts,
reported_counts, original/disposition/alias histories, source refs, dependency
graph, observed_window and acquisition blocker history. Add source-quality
rows from frozen saved session `supplied_evidence_compilation` sources and
source_readiness plus `optional_external_evidence`/requests; PURPLE
`source_readiness()` and accepted-wire passage basis are the trusted producer
seams, not browser inference. Project/source scope and accepted exact
version validated server-side; no raw private request bodies, credentials or
unapproved external URL fetching in response. Use existing project access
checks and guest policy; private project data never leaks via a guessed ID.
Bound response/row text and paginate via stable snapshot cursor if necessary;
return explicit omission/unavailable counts and original references rather
than silently dropping data. API response carries project ID, snapshot
revision, coverage flags and two independently qualified subsections.
No mutation and no inference from omitted records. Exact source projection
fields/route security and payload limits must be reviewed with PURPLE before
implementation.

**States and accessibility.** Loading announcement via role=status,
retryable sanitized error, empty project versus unavailable history explicitly
different; retain known partial rows with unknown coverage indicator.
Missing/withheld originals render disabled text and explanation, not dead
links. Retracted and blocked labels visible in text; no color-only cues.
Native details/summary or existing accessible button with aria-expanded and
aria-controls, semantic lists, heading order, visible focus, keyboard
Enter/Space, keyboard-accessible source links, no forced focus on refresh.
320px width: stacked rows, wrap long IDs/math/text, no horizontal overflow;
existing workspace scrolling, no new nested scroll trap. Read-only guest
access restricted to authorized sample content.

**Acceptance after approval.** Add provider-free browser checks alongside
`browser_checks/current_understanding.py`,
`browser_checks/epistemic_integrity.py`, and
`browser_checks/source_material_735.py`. Test current/recorded counts,
unresolved→blocked→accepted-addressed→reopened/retracted, dependency links,
two equivalent originals and distinct conflicting propositions, missing
legacy times and partial/unavailable history, empty/load/error/retry and
project-switch races, keyboard/focus/announcements and 320px layout. Exercise
existing artifact reveal (exact session/artifact, focus and viewport),
source warning reveal unchanged, same URL different content versions,
changed/disabled/removed source, partial extraction, missing/retracted/
contradictory source, exact supplied/cited/claimed-inspected IDs and unknown
coverage. Verify guest/foreign-project denial, no provider/acquisition or
project mutations on view/filter/expand, and unchanged original bytes.
Existing browser checks stay intact. O11/E11 remain partially met until
operator approval, authorized UI implementation and actual browser evidence.
