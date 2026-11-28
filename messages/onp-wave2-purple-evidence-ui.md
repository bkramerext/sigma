# PURPLE Wave 2 — evidence readiness display proposal (not implemented)

Existing Project → Source Material is implemented in `frontend/src/ProjectDescriptionEditor.tsx`:
the existing list uses GET `/api/projects/evidence`, disclosure chevron, attachment/link rows,
standard SIGMA tooltips, enable/edit/remove controls, and responsive established styles.
The Session source warning already links to this pane; the Session Outcome Research Standards
subsection is methodology rather than subject evidence. Do not repurpose it as scientific verification.

The existing session read API publishes `supplied_evidence_compilation` (via `_public`).
New compilation checkpoints include `source_readiness` with stable IDs, transport status,
extraction state and reason, version/extract digests, and recorded dates; unknown remains null.
Optional-source advisory projection uses the same field meanings. Exact passage lookup is
version-bound, not a scientific claim of completeness. Inspection counts remain unknown
unless accepted role/audit evidence establishes actual supply and citation.

Proposed, subject to explicit operator UX approval: augment existing Source Material rows,
not a new panel, with one concise secondary text line per latest exact matching source version.
Examples: "Retrieved · adequate extract", "Retrieved · headings only", "Not retrieved · access
denied", "Legacy · extraction quality unknown". Do not show a stale session's status as the
current edited source. Distinguish extracted text from actually dispatched/cited passages;
never call the latter independent verification. Use existing tooltip convention and preserve
touch/keyboard access, compact widths and the existing warning link. An optional session-specific
summary can use existing disclosure semantics, without a new control, if approved.

No frontend change in this PR. E11 remains incomplete pending operator discussion,
implementation approval and actual browser verification. No live model or acquisition calls
were made. No assumption that lower token volume or better research quality has been measured.
