# Auxiliary PMT policy and acceptance (#1514)

Scope: #1510 D; reviewed against candidate 221c6dc399ba0b024c56e819a6ec72b913c51b7d.
The policy is declarative. It does not grant model access, replace a funding
identity, mutate Primary/Secondary preferences, or authorize an attempt.

## Task inventory

| Task / existing boundary | Policy |
| --- | --- |
| Saved-paper ELI5 (`paper_eli5.py`, paper auxiliary identity `eli5`) | Eligible for a reviewed lower-tier Medium pair. Existing saved PDF digest, explanation validation, cache and actual attempt attribution remain mandatory. |
| Saved-paper Markdown formatting (`paper_preview_markdown._format`, schema `sigma_paper_preview_markdown`) | Eligible. This is formatting immutable extracted text, not paper revision or proposal preview. Preserve headings, math, original title/abstract and completeness checks. |
| User-requested plain/Markdown conversion (`text_conversion._convert_text`) | Eligible only on the actual inference branch. Keep source digest, exact authored request journal, existing same-format no-call path, verified cache, receipt, cancellation and replay semantics. |
| Already-authored Markdown/plain, cached ELI5, title/abstract extraction, filenames, listing metadata, provider summaries | Existing deterministic rendering/extraction/readback; no new inference. Do not relabel stored provenance. |
| Scientific paper planning, evidence reduction, body generation, revision, proofreading, scoring, reference compilation | Retain configured Primary. These change or assess substantive content. |
| Investigation, Skeptic, Supervisor, co-investigation, brainstorming, strategy proposal/suggestion/agentic, saved research Q/A, curation and scientific source interpretation | Ordinary role PMT rules; no auxiliary substitution. Supervisor is Secondary, not a cheap auxiliary review. |

Inventory inspected the registered role/auxiliary and native paths in
`provider_registration.py`, `research_sessions.py`, `papers.py`,
`paper_inference.py`, `paper_eli5.py`, `paper_preview_markdown.py`,
`text_conversion.py`, and `text_views.py`. In particular a generated title
or conclusion within a substantive response is not a separately cheap task.
No independent title/summary inference task was established by this inventory;
unknown tasks default to the configured PMT. Deterministic transformations
must not silently replace semantics-preserving conversion of arbitrary prose
and mathematics.

## Reviewed mapping

The existing `model_catalog.py` and
`research_sessions.TOKEN_PRICES_PER_MILLION` tables (October 2026 reviewed
OpenAI rates) and `provider_vertex_models.VERTEX_MODELS` table (December
2026 reviewed global standard Vertex rates) establish these price tiers.
No new provider price claim or capability ordering is inferred from a name.

| Configured model | Candidate models in preference order |
| --- | --- |
| gpt-6-astra | gpt-6.1-sol, then gpt-6-luna |
| gpt-6.1-sol | gpt-6-luna |
| gemini-4-argon / gemini-4-carbon | gemini-4-neon, then lower-priced Flash/Hydrogen candidates below |
| gemini-4-neon | gemini-3.5-flash, gemini-3.7-flash, gemini-3.8-flash, gemini-3.6-flash, gemini-4-hydrogen |
| Other models | No automatic change |

Adjacent cheaper reviewed price tier first; candidate ordering is a bounded
policy decision, not a quality benchmark. Each mapping lowers both reviewed
input and output rates, with no higher cache rate. A reviewed tier is not
account availability. Medium is required on the exact selected connection's
current catalog, along with normal structured-output/streaming capability
and availability evidence. No substitution of an unavailable configured
Primary, no switch to another provider/connection/payer, and no inference
probe. If no valid lower-tier candidate exists, retain the original model
**and** thinking. This safe default remains provisional per #1510.

Sponsored API-rate-equivalent estimates are not invoices; Personal
subscription dollars remain unknown. Actual admitted tariffs and receipt
usage, not this mapping, govern accounting.

## Integration contract

`auxiliary_pmt.derive_auxiliary_pmt(pmt, task, *, scope, models, require_streaming)`
returns the same semantic provider and sponsorship metadata with only the
derived model/thinking changed. `choose_auxiliary_pair` is the pure
underlying choice. C owns the trusted PMT resolution, slot preferences and
dispatch fence: authorize Primary first, choose with same-connection
server-owned catalog, preserve original saved preference/revisions, and
recheck effective pair and original preference under the real admission
fences. Do not use the derived pair as the saved-preference CAS. No task or
client-supplied boolean grants an entitlement. All existing bound,
capability, funding, credential, replay and publication guards remain.

For eligible native and registered tasks, use the actual effective model
and effort in configuration, wire, provenance, and immutable attempt/receipt
metadata. Text conversion representation freshness must compare the intended
effective PMT, not falsely label a derived representation stale against the
configured Primary. Historical result replay uses its original receipt, not
today's derived policy. No receipt or saved scientific checkpoint may be
repriced or relabelled.

## Acceptance ledger (work in progress)

- Pure mapping: `tests/test_auxiliary_pmt_1514.py` covers exact reviewed
  tier mapping, strict rate inequalities, exclusions, unavailable original,
  unavailable/wrong-scope/stale/throttled/streaming/Medium candidates, and
  same-model thinking preservation.
- Actual integrated role routing, native/registered auxiliary wire and
  receipt/provenance, same/different providers and same/different PMT,
  master, absence vs unavailable, swap, in-flight attempts, portable
  session/paper continuation, Brainstorm and historical transcript,
  sponsor metadata and old projects: **pending combined A/B/C/D heads**.
- Browser acceptance belongs to #1537 (Yellow). Do not duplicate or
  preempt that lane.
- #1495 live availability/authorization limitations are not waived by
  offline verification. No paid/live inference.

This document is an inventory and interface handoff, not a release claim.
