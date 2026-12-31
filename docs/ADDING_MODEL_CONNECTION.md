# Adding a model connection

Campaign [#1461](https://github.com/bkramerext/sigma/issues/1461). This is an incremental maintainer guide for the existing implementation, not a replacement architecture. Baseline: `6411c041373134a9ecadcc3c2babc2bf49acb792`. Direct user-funded OpenAI API conformance is pending the core/configuration extension; Claude and Orchestrator are design targets, not supported connections.

## Extend the existing path

1. **Connection and credentials.** Extend the existing owner-scoped discovery and credential fence in `provider_inventory.py` and the appropriate credential authority (OpenAI: `provider_openai_authority.py`). Keep connection identity, provider/model identity, credential mechanism, authorization generation and payer separate. For ChatGPT, account sign-in and API key are methods of the same displayed provider, but distinct committed connections. Do not reuse an operator/sponsor key as a user credential, expose plaintext in inventory, add arbitrary endpoints or make ambient credentials authoritative.
2. **Catalog and selection.** Reuse `provider_routing.py` (`CatalogScope`, reviewed capabilities and evidence), `provider_settings.py` (slot-specific preference CAS) and `provider_router.py` (authenticated snapshots). Advertised models are not generation proof. Preserve Primary/Secondary slot semantics and capability-specific effort/mode. Existing Gemini project selection and Sponsored behavior remain intact. Use the existing SIGMA dialog, select, toast and pill conventions.
3. **Binding and admission.** Extend `provider_resolver.py::binding_for` and existing policy composition in `provider_registration.py`/`provider_resolver.py::reviewed_policy` only where necessary. `InferenceBinding` is immutable per physical attempt; use `AttemptAuthority`, `CredentialLease`, `WireAdmission`, `AttemptReceipt` and the existing durable admission/settlement path. Credential scope, owner, selected connection, revisions, model, mode and payer must still match at claim; unknown settlement retains original liability. Do not change historical binding digests.
4. **Transport and capabilities.** Reuse the existing `prepare_openai`/`dispatch_openai` path for direct OpenAI API, and existing Vertex path for Gemini. New native protocols belong behind the integration boundary, not inside scientific scheduling. Keep Pydantic AI inference-only; schema validation, cancellation and normalized usage must be demonstrated on real admission paths with synthetic I/O. A multi-vendor service must distinguish connection/operator identity from the actual model vendor, including any auto-selected model evidence.
5. **Portable state.** `provider_pmt.py` provides semantic display metadata, not dispatch authority. Preserve accepted project/session/paper state when choosing a different PMT, and preserve original actual funding, usage and receipts. Never serialize secrets or relabel earlier attempts from the current selection. Unknown or conflicting attempts cannot be replayed by changing methods.

## Baseline delta, not a second abstraction campaign

The following narrow source measurement at the baseline is a repeatable indicator, not a count of all provider dependencies or a claim of completed migration. From the repository root:

```sh
for file in research_role_ingress research_auxiliary_ingress paper_inference; do
  printf '%s: ' "$file"
  grep -Ec '^[[:space:]]*(if|elif)[[:space:]].*binding\.(family|kind)' \
    "src/sigma/$file.py"
done
```

| Existing integration ingress | Explicit branch lines | Native Vertex import |
| --- | ---: | --- |
| `research_role_ingress.py` | 5 | yes |
| `research_auxiliary_ingress.py` | 1 | yes |
| `paper_inference.py` | 2 | yes |

These are execution integration seams, not evidence that scientific scheduling itself needs rewriting. Existing OpenAI and Vertex native dispatch functions, managed native allowance and registered metered admission are deliberately distinct until equivalent proof exists. The direct API-key blocker is concrete: baseline `binding_for` admits ChatGPT only with native account transport and Personal funding, while API-key transport is accepted only for Sponsored. `provider_openai_authority.py` likewise distinguishes native Personal and Sponsored. Extend these existing boundaries to represent direct user funding; never just remove a native-auth check or relabel a sponsor connection. Re-measure on the integrated candidate and record actual added/removed dependencies, justified remaining branches and adapter-only extension footprint. No speculative cleanup or new registry is justified by these counts alone.

## Offline acceptance using existing fixtures

Use fixture-only synthetic credentials and MockTransport, never an actual key or paid request. Add direct user-key coverage to the existing registered tests rather than mocking away resolver, claim or settlement. Preserve the signed-in HTTP and SQLite evidence.

| Existing fixture | Required extension / control |
| --- | --- |
| `tests/test_provider_sponsored_route_1340.py` | Real registered research claim, paper continuation and auxiliary job paths; exact user funding versus sponsor, original cap and receipt, accepted replay and unknown hold. |
| `tests/test_provider_personal_registered_1340.py` | Preserve subscription-native positive control; a direct API key must not satisfy Personal native allowance authority. |
| `tests/test_registered_vertex_compiler_resume_1338.py` | Existing signed-in mixed-slot compiler/first-role and unknown hold controls; add direct API-key selection, no automatic payer substitution, wrong owner and stale credential generation before claim. |
| `tests/test_registered_workspace_chat_http_1341.py` | Preserve semantic intent across provider changes and reject duplicate/unknown workspace execution. |
| `tests/test_native_paper_auxiliary_claims_1512.py` | Preserve native token holds and original funding; direct metered API is not a native allowance. |
| `browser_checks/dual_pmt_settings.py` and `browser_checks/provider_ui_1335.py` | Real dialog method selection once G supplies its contract; independent slot PMTs, no key readback, unchanged approved pills, cancel/stale CAS, existing Test model and explicit funding switch. |

For each newly supported path assert the exact physical send count, authorized connection and payer, immutable binding, normalized usage, cap reservation/settlement, unchanged accepted scientific history and zero secret exposure. Rotate/remove the synthetic key and reject stale selection/credential generation before dispatch; a previously accepted result remains readable and an unknown hold remains held. Validate import/export independently of the current PMT. Future synthetic direct/aggregated adapter acceptance must use the same production authority path, not a stand-in dispatcher.

Run the existing pinned Ruff check and format, Pyright, focused fixture suites and actual browser acceptance through repository CI. Record the exact tested commit and results. The above inventory and test matrix are source-grounded baseline work only; no new adapter acceptance or live entitlement is established by this document.

## Gateway extension recipe (readiness candidate #1611)

For a later explicitly authorized gateway integration, supply a `GatewayProviderRegistration` to `ProviderRegistration` at trusted server composition, not a runtime endpoint setting. Provide the code-owned `GatewayResponsesAdapter` (`prepare` freezes exact bounded wire; `send` uses only its fixed HTTPS endpoint and normalizes terminal usage and served identity), an owner-scoped credential fence from the existing key custody mechanism under a distinct namespace, the principal and authorization generation, and reviewed `CandidateTariffs` plus named `ReviewedCapability` descriptors. For named models, registration can list multiple reviewed efforts and freezes a singleton model/effort/tariff set per attempt; a different or unverified served model or effort is not acceptable. Do not invent an effective-effort attestation; a model without sufficient terminal evidence is not presently eligible for the existing scientific history contract. Supply an owner-keyed registration factory (return no registration for an unconfigured owner; return an equivalent immutable registration while its reviewed configuration remains current, and synchronize updates with the credential fence). Selection and pre-claim checks reject replacement or removal of the captured registration, even when credential and saved-selection revisions are unchanged. Supply a reviewed maximum billable input capacity and, where appropriate, a trusted adapter-owned input-bound calculation within that capacity. Wire-byte limits and reviewed token bounds are distinct: the trusted gateway authority revalidates the latter before claiming, and the ledger and replay proof retain both. The gateway headroom calculation reserves against that maximum; the adapter must enforce the actual model's context and output constraints. The synthetic routing alias is opt-in (`expose_routing_alias=True`) only to prove the future multi-candidate envelope; leave it disabled for named-only integration. `provider_gateway.py` owns selection and pre-send identity/tariff checks; `provider_registration.py` composes the existing resolver, claim and settlement path. Keep the existing provider UI and scientific workflow unchanged in readiness. Later product label and key provisioning require explicit approval. Extend the fixture-only adapter tests with the actual adapter wire/terminal cases and use the existing signed-in registered ingress tests for domain acceptance. No real credential or endpoint is included in this candidate.
