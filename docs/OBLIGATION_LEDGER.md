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
