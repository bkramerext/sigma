# SIGMA — Orchestrator abstraction readiness campaign

**Status:** Proposed kickoff plan; awaiting operator approval. No implementation or worker dispatch has started.  
**Date:** 2026-12-25  
**Parent:** [#1461](https://github.com/bkramerext/sigma/issues/1461)  
**Specification:** [Orchestrator compatibility design](ORCHESTRATOR_COMPATIBILITY_DESIGN.md)  
**Reviewed baseline:** main d363e0a7bbd7d122bd43214e94ced49c61fcadda and stabilization PR #1603 5b7fa8c97f58351934018273fe783597b263e8cf. Re-pin the approved, stabilized implementation base at kickoff.

## 1. Objective and finish line

Make the later Perplexity Orchestrator integration a **quick-in/quick-out adapter exercise**. Do necessary abstraction work **before** integrating the real service. The subsequent provider implementation must not require a second round of changes to scientific features, shared admission, billing or history.

This is not a code-quality, refactoring, modernization, simplification or general provider-neutrality campaign. Do not change working code because another representation would be cleaner. A production change must trace to a specific, documented Orchestrator incompatibility and an executable acceptance test. Preserve intentional legacy paths even if they are asymmetric. Stop when the adapter extension contract is proven.

The preparatory campaign does **not** implement a Perplexity connection, recruit another provider, add its real API endpoints or key handling, make network calls, enable a new provider in the UI, purchase credits, change budgets or deploy. A synthetic gateway is a test instrument, not a product backend. The existing architecture in #1461 remains the foundation.

## 2. Readiness delta (only the missing pieces)

| ID | Concrete requirement from the specification | Preparation (no vendor implementation) | Proof of readiness |
|---|---|---|---|
| A | One gateway connection and payer can serve many vendor-qualified model IDs using the same Responses protocol. | Add the smallest explicit extension to trusted connection, credential generation, protocol and funding identity registration. Retain existing native identity/serialization paths. | Two synthetic vendor-qualified models behind one isolated key/connection; independent direct OpenAI and Gemini connections still resolve and bill exactly as before. |
| B | Fixed non-OpenAI HTTPS endpoint; shared Responses body and terminal SSE, with some forbidden fields and model-specific restrictions. | Make an explicit registered adapter dispatch seam at existing execution ingress/composition points. Transport policy is code-owned and allowlisted, not a user-configurable or generic proxy URL. Gateway adapter can own wire preparation, response/error normalization and claim policy while reusing proven helpers. | Synthetic transport verifies exact serialized body, fixed host/path, lease, bounded output, one send, SSE completion/incomplete/cancel, strict error isolation and existing direct-path wire equivalence. |
| C | Gateway's tier-scoped model list has opaque model IDs, model-dependent effort/schema/modality and context limits, separate from credential source. | Extend existing inventory/catalog/settings capability contract only where fixed provider assumptions block a new connection. Reuse existing owner-scoped key custody and dual PMT settings with a separately namespaced key. Permit descriptor-provided model/effort labels and key-only connection type with truthful supported capabilities. | Synthetic model A/B capabilities, wrong owner, stale revision, rotation, removal, catalog invalidation and both-slot independent selection. New model doesn't require a global model catalog rewrite. |
| D | Responses metering includes billable cache writes, cache reads and reasoning; rates may change by context band or service tier. | Extend only the metered receipt/policy contract and immutable tariff evidence needed for these extra buckets and reviewed rate bands. Preserve old pricing formulas and historic bindings/receipts. | Synthetic usage fixture proves exact input/read/write/output charge, higher context band, worst-case reservation and no double-counting. Missing/invalid usage preserves unknown liability. Legacy fixtures and stored evidence retain exact digests and values. |
| E | Optional gateway Auto chooses the served model and sometimes effort at execution time; same-model deployment failover remains within one gateway request. | Prepare the generic bounded requested-versus-served evidence hook and candidate-set cost envelope. Auto itself stays disabled; no decision engine, routing rules or UI. For a named model, preserve existing exact-model checks. | Synthetic Auto intent with two reviewed candidates and a default: reserve maximum liability, settle actual verified candidate tariff, record observed served ID/effort without rewriting requested intent; reject a served model outside the set and retain uncertain liability. |
| F | SIGMA must perform its own scientific workflows and preserve them across provider changes. | Pass the adapter through existing production registration/admission/dispatch/settlement entrypoints. Add only missing test fixtures and thin integration-boundary calls. Preserve domain schema validation and portable checkpoints. | Synthetic gateway actually returns accepted Investigator/Skeptic results and a paper continuation, plus an auxiliary and workspace/chat operation. Existing application paths, not a mocked abstraction or test-only bypass, own authorization and persistence. |

E is intentionally included in the preparation because otherwise native gateway Auto would reopen binding and accounting after initial integration. It is a minimal future-use evidence shape tested with two synthetic models, not speculative routing machinery. If the operator explicitly excludes Auto from the future product scope, remove E rather than implementing it gratuitously.

## 3. Pinpointed source changes and boundaries

Source references below are at the inspected stabilization candidate. Inspect the corresponding current accepted files when implementation begins; do not rework changes already present.

- **Identity and dispatch:** `inference_adapter.py` currently restricts Family/Kind/Funding to the existing transports and checks endpoint/model equality. `provider_resolver.py` builds only OpenAI/Vertex bindings, invokes their credential authority and pricing, and defaults the non-Vertex branch to OpenAI. `provider_registration.py` has Vertex-specific capability construction. Add a narrowly explicit typed adapter registration path, not a plugin platform. New registration can carry distinct connection identity, protocol family, model ID and payer; neither protocol compatibility nor model prefix confers existing provider authority.
- **Ingress only:** `research_role_ingress.py`, `research_auxiliary_ingress.py`, `paper_inference.py` and existing registered workspace/composition consumers have direct typed native dispatch at their integration boundary. Introduce only the common callable or route data those boundaries require to call the new adapter. Do not merge/factor the working OpenAI or Vertex implementations, touch adaptive logic or redesign scientific data.
- **Selection:** `provider_routing.py`, `provider_inventory.py`, `provider_settings.py`, `provider_router.py`, `provider_pmt.py`, and the existing UI contract have closed provider lists and display assumptions. Add the minimum extension point for a new owner/key-scoped, multi-model connection and reviewed catalog, preserving the actual three existing provider choices, saved preferences and rendering. No visible Orchestrator row in preparation. No new dropdown, pill, workflow or appearance.
- **Accounting:** `UsageObservation` and `Tariff` in `inference_adapter.py` and `provider_accounting.py` have read-cache and reasoning child buckets, not priced writes. `AdmissionPolicy` in `provider_admission.py` currently stores a single reviewed tariff and calculates its liability. Extend the existing immutable proof with any required optional cache-write counts/rates and candidate tariff snapshot; validate bounds/actual model jointly under the same claim. Existing _binding_json, _receipt_digest, _receipt_from_row, tariff serialization and old rows require careful format/version compatibility; absent new fields must not alter historical hashes. No dual ledger or new billing subsystem.
- **Persistence:** A new candidate/observed-model version may need additive storage; prefer existing versioned evidence where sufficient. No schema bump merely for cleanup. If unavoidable, demonstrate real migration/reopen/old-row behavior, preserve every historical digest and amount, provide rollback compatibility and keep current stabilization schema behavior unchanged. Do not require users to repair old data.

For every touched production file, the PR handoff must identify its A–F requirement and actual proof. Remove a change only if it is unsupported by a specific need; do not pursue deletion/reduction metrics, style cleanup or broad before/after architecture inventories.

## 4. Work allocation (proposed three-worker cap)

Retain the last authorized B/C/P capacity; do **not** reactivate or add workers until kickoff. Reconcile their actual mailboxes, assignments and any unpushed work first. Park/finish earlier work explicitly rather than create competing ownership.

| Worker | Package | Outputs |
|---|---|---|
| Cyan | A+B+C: trusted registration, connection/catalog, dispatch seams | Own the integration branch. Freeze a small working typed interface early, implement real registered extension path and keep existing native routes/fences unchanged. Integrate Blue's bounded handoff, own the aggregate branch and CI. |
| Blue | D+E+F: metered proof, bounded served-model evidence and conformance | Work on an isolated patch branch, first fixture and additive accounting delta; own admission/receipt persistence/arithmetic/tests. Coordinate only necessary shared types with Cyan, and prove representative real ingress with synthetic I/O. Deliver exact patch or blob handoff to Cyan; never write the integration branch. |
| Purple | Independent adversarial review | Review interface and actual diff concurrently with implementation/CI. Check legacy exact-wire/hash/receipt behavior, identity/payer separation, bounded candidate pricing, key egress, unknown holds, all negative cases and absence of speculative cleanup. No production source writes. |
| SIGMA coordinator | Scope and integration | Confirm the stable base, publish complete mailbox directives and acceptance list once, settle small shared contract decisions, batch all failure corrections per owner, independently verify exact head and integration. No feature-scope growth while verification runs. |

**Collision rule:** Cyan owns shared inference/selection data contracts and registered ingress; Blue owns accounting/admission/persisted receipts and conformance. If Blue needs an optional field in Cyan's file, agree its exact semantics first and have Cyan implement it once. Freeze that interface as soon as tests use it. One integration PR (draft until ready); Blue's isolated patch is not an independent release PR. Purple reviews changed heads as work becomes available. If a necessary source change conflicts with ongoing #1603 or its successors, park the specific overlap rather than rewrite or rebase through an unaccepted candidate.

## 5. Milestones and verification

### Gate 0 — Stability baseline

- Finish or explicitly dispose of current stabilization PRs, notably #1603 and relevant stacked candidates. Obtain operator-accepted main/launch point; no merge into an unverified stable path.
- Record exact main SHA, current workflow outcomes, relevant operator smoke outcomes and supported legacy wire/history fixtures. This is a short baseline check, not another audit of the whole repository.
- Publish one authorized scope in #1461 and focused worker handoffs. No other tickets or unrelated fixes unless an evidenced blocker requires a separate operator decision.

### Gate 1 — Adapter contract

- A–C in a consolidated candidate. Register one synthetic gateway through the actual production composition seam using fixture-only credentials and injected mock transport.
- Prove two exact model IDs/effort profiles share a connection and payer, the adapter receives bounded wire and produces a terminal normalized receipt, and the existing providers use their original endpoint, credential and selected model.
- No UI activation, real provider credentials, external requests, arbitrary runtime URLs or fake catalog success.
- Purple reviews the exact source in parallel. Do not keep extracting abstractions afterward.

### Gate 2 — Ledger and application proof

- Complete D–F. Demonstrate the metered cache read/write/uncached buckets, input size price bands, reasoning subset, actual candidate tariff and conservative reservation. Retain original liability for invalid/missing receipt, timeout and nonterminal stream. Verify stopped sessions/resume retain saved findings and old holds without duplicate dispatch.
- Use existing signed-in registered HTTP and SQLite fixtures (e.g. test_registered_vertex_compiler_resume_1338.py, test_registered_adaptive_research_http_1341.py, test_provider_sponsored_route_1340.py). Execute the actual ingress/resolver/claim/settlement, with mocked I/O only at the provider edge, not the authority itself.
- Representative synthetic workload: compiler + paired roles -> saved result, Resume using preserved history, paper continuation -> actual PDF output path, workspace/chat and a registered auxiliary. Prove predictable deny for unsupported schema/effort/model or illegal payer/slot. Verify old accepted project artifacts and hashes remain readable. Existing broad registered suites cover unmodified paths; no separate new full-repository rewrite.
- Run current pinned Ruff check **and** format check, Pyright, focused tests, `./sigma test`, required browser checks and all applicable exact-head CI. Wait for all workflows/shards terminal, consolidate corrections once per round, independent exact-head review. No gate weakening, live/provider spend, hidden migration or user troubleshooting. Missing local runner is disclosed, not a pass.

### Gate 3 — Handoff / stop

The campaign is DONE only when the synthetic gateway can be removed from test fixtures or replaced by a real adapter without touching:

- scientific prompts/policies, research/adaptive loops, paper generation, context and artifact formats;
- shared identity, selection, budget/admission, receipt/settlement or history contracts;
- any existing provider's native dispatch, credential handling, expectation or default.

Require a small **drop-in recipe** that lists exact registration declarations, gateway-owned adapter functions, key namespace, capability/tariff descriptor, UI label and focused fixtures needed later. Demonstrate the recipe by reviewing the synthetic gateway's isolated adapter/registration delta (no domain or core changes). A future concrete protocol surprise can justify its own localized compatibility repair; do not anticipate features absent from the documented specification.

Merge only after exact-head CI, independent review, and current stabilization-preserving acceptance. Verify updated main and record the final SHA. Stop the campaign: no tidy-up pass, deprecation pass, speculative integration or endless additional synthetic providers.

## 6. Subsequent actual Orchestrator exercise

Once the preparation is accepted and the operator explicitly authorizes real integration, one small implementation PR should:

1. Implement the Perplexity bearer-key adapter, metadata/catalog query and fixed official Responses endpoint using the proven recipe; add a separate owner credential namespace and existing dialog label.
2. Supply reviewed model/effort, schema, token bounds and metered pricing descriptors. Named-model support first; native Auto can use the prepared hook if requested. Provider-specific details remain in the adapter.
3. Run existing focused conformance/CI and operator-authorized bounded field verification: actual generation (not just listing), saved Gemini/ChatGPT regressions where relevant, real Orchestrator research findings, Resume and representative paper/auxiliary operations, then merge only if all gates pass.

Outcome: one new service adapter and existing registration/configuration. No new abstraction campaign or broad changes to SIGMA research. Exact duration cannot be guaranteed without the implementation and real account/tier evidence. Time saved should come from the prepared extension contract, not fewer safety or functional checks.

## 7. Non-negotiable scope controls

- Every production hunk maps to A–F and a required observable behavior. No aesthetics, naming/style cleanup, module reorganization, framework substitution, refactor for hypothetical providers, or new platform feature.
- Preserve current behavior, accepted history, credentials, funding sources, ledger and limits; keep old binding/receipt encodings stable. No global fallback/retry policy changes.
- Official Orchestrator API spec is the concrete forcing function; do not design against an invented gateway. [Responses](https://docs.perplexity.ai/api-reference/gateway-responses-post), [models and pricing](https://docs.perplexity.ai/docs/orchestrator/models), [routing](https://docs.perplexity.ai/docs/orchestrator/routing-and-reliability), [reasoning and caching](https://docs.perplexity.ai/docs/orchestrator/reasoning-and-caching).
- Work begins only with operator kickoff and a named stable base. No assignments, code, CI or production activation are authorized merely by committing this plan.
