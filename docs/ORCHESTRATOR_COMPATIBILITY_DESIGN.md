# SIGMA — Perplexity Orchestrator compatibility design

**Status:** Proposed design; no implementation or release authorized by this document  
**Reviewed:** 2026-12-25  
**Parent:** [#1461](https://github.com/bkramerext/sigma/issues/1461)  
**Source baseline:** [main at d363e0a7](https://github.com/bkramerext/sigma/tree/d363e0a7bbd7d122bd43214e94ced49c61fcadda) and [#1603 at 5b7fa8c9](https://github.com/bkramerext/sigma/tree/5b7fa8c97f58351934018273fe783597b263e8cf). All findings are source/specification review, not live conformance.

## 1. Decision

**High protocol compatibility, partial integration compatibility, unverified operational compatibility. Proceed directly to a bounded Orchestrator integration after stabilization, not a second abstraction campaign.**

Perplexity provides one authenticated inference gateway for multiple model vendors. Its Responses endpoint is a particularly close match to SIGMA's existing direct OpenAI requests. SIGMA can own scientific orchestration (research, adaptive roles, paper generation, conversation, context and publication), while Perplexity owns deployment selection within the requested model. A new model connection should be an extension of SIGMA's existing contract, authorization, catalog, metering and dispatch, not a new research engine or switch to Perplexity's Agent API.

The main limitation is not text generation: existing code conflates the transport/connection, model identity and payer in a few enforced boundaries. An aggregated service also introduces cache-write charges and optional model selection after admission. Treat these as bounded integration requirements. There is no reason to change research strategy, artifact format, adaptive logic or paper generation policy to add Orchestrator.

**Recommended first release:** user-funded Orchestrator, exact catalog model, reviewed capabilities, standard service tier, existing Primary/Secondary slot UX. All applicable SIGMA AI-facing operations must work with the selected model before it is presented as ready. Provider-side failover between deployments of that model is already provided by Perplexity. Native gateway Auto is a separate optional increment after the financial and provenance proof in section 6, not a requirement to ship fixed-model integration. No silent change of model, connection, payer or slot.

Keep the current stable paths untouched until an isolated, independently reviewed implementation is ready. This design does not approve production credentials, real provider calls, spending, migrations, merge or deployment.

## 2. Specification compatibility matrix

| Area | Provider capability | SIGMA compatibility / disposition |
|---|---|---|
| Authentication | Bearer API key for a Perplexity API project | **Adapt.** Reuse existing owner-scoped credential custody and generation fences; add a distinct gateway credential namespace. No implicit use of an OpenAI or Google credential. |
| Core wire | Responses, Chat Completions, Messages for text models; Gemini format for Google models | **High.** Prefer Responses for one common text path; no additional SDK required for the existing guarded HTTPX transport. Do not route to the separate Agent API. |
| Model IDs | Vendor-qualified, e.g. openai/gpt-6-luna, google/gemini-3.8-flash, anthropic/claude-sonnet-5-5 | **Adapt.** Preserve exact catalog IDs as opaque strings; do not strip the prefix or resolve into direct OpenAI/Vertex accounts. A prefix is not necessarily the original model vendor (e.g. hosted open-weight models). |
| Discovery | GET /orchestrator/v1/models and per-model lookup; tier-scoped catalog and base rates | **Adapt.** Existing inventory/capability cache is reusable. Catalog alone does not prove generation or organization/ZDR access and omits some required limits. Merge reviewed details with live catalog. Do not hard-code a permanent model roster. |
| Text, JSON, schema | Responses text and JSON formats; JSON Schema adherence varies across models | **High with qualifications.** Keep the complete frozen domain contract and validate every dependency-bearing output locally. Exclude incompatible models from eligible structured roles. |
| Thinking | reasoning.effort, model-specific allowed values and effective behavior | **Adapt.** Capability-driven Thinking menu. Do not send SIGMA Pro mode or assume none means no thinking. Treat reasoning tokens as part of the output budget. |
| Streaming | Native Responses event stream; terminal completed, incomplete or failed events | **High.** Reuse bounded SSE parsing where proven equivalent; handle reasoning event variants, failure after headers, incomplete and missing terminal events. No assumption that a slow thinking stream has stalled. |
| Conversation | Stateless API; complete inputs each request; no server-stored continuation | **High for portable state.** SIGMA already owns semantic history. Use fresh context and omit previous_response_id, item references, background and store=true. Native reasoning continuation is optional and model-scoped; not portable. |
| Paper production | Responses supports text inputs; files/video rejected on this format | **High for text-based paper generation.** Existing paper payloads serialize text and schema, with SIGMA producing the final PDF. Raw PDF/file/video inference is not automatically compatible. Prove every supported modality separately; no lossy hidden conversion. |
| Caching and usage | Input includes cache reads and writes; output includes reasoning. Some writes charged above ordinary input tariff | **Material gap.** Add gateway-specific usage/pricing evidence; never run through direct OpenAI tariff assumptions. |
| Deployment routing | Gateway selects and can fail over across deployments of the same model | **High.** One authorized SIGMA call is one external gateway attempt. Provider's internal deployment retries are not separate SIGMA requests. |
| Auto model routing | perplexity/auto chooses model per request, with optional custom routes and automatic reasoning | **Separate increment.** Requested and served models differ; bounded candidates, actual model/effort and tariff attribution must be supported. |
| Cancellation / replay | Transport failure or cancelled stream may have already produced billable tokens; no verified exactly-once replay mechanism | **Adapt.** Preserve known receipts and unknown liability, avoid blind client replays. Reuse ordinary SIGMA recovery for the next admitted attempt. |
| Privacy / capabilities | Default gateway processing differs from direct providers; ZDR may exclude some models | **Adapt.** Respect account model/access policies and existing explicit connection selection. store=false is not independently verified ZDR. |

Specific documented exceptions matter. The Responses reference rejects file/video inputs and server-state fields. A documented DeepSeek Pro variant rejects structured output; a documented Hydra variant may return invalid JSON despite requesting a schema. Some models normalize different effort values to the same behavior. These are concrete reasons to treat capabilities as model-specific and validate research output in SIGMA, not reasons to introduce separate research workflows. [S1–S6]

## 3. SIGMA source assessment and requested extension footprint

The following boundaries remain explicit in both reviewed source lines (not a claim that all migration acceptance is complete). Link targets are the #1603 source snapshot; the corresponding main code was inspected for the principal binding/catalog/dispatch constraints.

| Source seam | Actual current limitation | Proposed localized change |
|---|---|---|
| [inference_adapter.py:29–140](https://github.com/bkramerext/sigma/blob/5b7fa8c97f58351934018273fe783597b263e8cf/src/sigma/inference_adapter.py#L29-L140) | Family, Kind and Funding are closed unions. Binding validates only OpenAI and Vertex combinations. | Add one explicit gateway identity and legal funding combination, with model ID independent of protocol. Preserve byte-for-byte legacy identity/hash serialization. |
| [inference_adapter.py:553–827](https://github.com/bkramerext/sigma/blob/5b7fa8c97f58351934018273fe783597b263e8cf/src/sigma/inference_adapter.py#L553-L827) | HTTP Responses endpoint is hard-coded to api.openai.com; terminal model must equal binding.model; Personal/native authority and Pro attestation are provider-specific. | Add an Orchestrator-owned preparation/dispatch policy for the fixed official endpoint; reuse only demonstrably common body, SSE and response helpers. Do not parameterize the existing direct endpoint with arbitrary configuration or loosen native checks. |
| [provider_resolver.py:88–177](https://github.com/bkramerext/sigma/blob/5b7fa8c97f58351934018273fe783597b263e8cf/src/sigma/provider_resolver.py#L88-L177) and [provider_resolver.py:602–667](https://github.com/bkramerext/sigma/blob/5b7fa8c97f58351934018273fe783597b263e8cf/src/sigma/provider_resolver.py#L602-L667) | Binding, authority construction and reviewed policy distinguish OpenAI/Vertex only; non-Vertex goes through direct OpenAI authority and tariff. | Explicit gateway authority plus gateway bounds/tariff, using current admission/ledger and selection fences. No accidental else-branch fallthrough. |
| [provider_routing.py:12–200](https://github.com/bkramerext/sigma/blob/5b7fa8c97f58351934018273fe783597b263e8cf/src/sigma/provider_routing.py#L12-L200), provider_inventory.py, provider_settings.py | Kind order, catalog family and committed preference are constrained to existing connections. | Extend existing descriptors, inventory/catalog and preferences. Add no parallel registry, settings DB or vault. Preserve current defaults and explicit-only selection; avoid automatic provider promotion. |
| [provider_api_key.py](https://github.com/bkramerext/sigma/blob/5b7fa8c97f58351934018273fe783597b263e8cf/src/sigma/provider_api_key.py) | The existing registered_api_key owner record is the direct OpenAI credential. | Reuse existing authenticated storage/rotation/revocation mechanics with a separate Orchestrator record and opaque identity/generation. Never overwrite the OpenAI key. |
| [research_role_ingress.py:275–375](https://github.com/bkramerext/sigma/blob/5b7fa8c97f58351934018273fe783597b263e8cf/src/sigma/research_role_ingress.py#L275-L375), research_auxiliary_ingress.py, [paper_inference.py:575–654](https://github.com/bkramerext/sigma/blob/5b7fa8c97f58351934018273fe783597b263e8cf/src/sigma/paper_inference.py#L575-L654) | Integration-side branches dispatch OpenAI or Vertex directly. | Expose the same typed, authorized gateway dispatcher at these ingress seams and existing workspace/chat composition. No changes to scientific scheduling, role definitions, prompting semantics, accepted artifacts or publication policy merely because a new vendor is available. |
| [provider_accounting.py:20–153](https://github.com/bkramerext/sigma/blob/5b7fa8c97f58351934018273fe783597b263e8cf/src/sigma/provider_accounting.py#L20-L153) and [inference_adapter.py:142–191](https://github.com/bkramerext/sigma/blob/5b7fa8c97f58351934018273fe783597b263e8cf/src/sigma/inference_adapter.py#L142-L191) | Usage and tariffs handle cache reads/reasoning but lack priced cache writes. | Gateway-owned normalization and tariff arithmetic; make additive shared usage/receipt fields only if persistence requires them, legacy defaults/hashes intact. |
| provider_registration.py, provider_pmt.py, frontend/src/provider-ui-contract.ts, ProviderUi.tsx | Registration, display labels and UI provider enumeration are closed. | Add one new connection to existing dialog, slot selection and historical label rendering; actual served model recorded separately from transport. Preserve pill geometry and current interactions. |

The exact filename and type names are implementation choices to confirm against the accepted stabilization base. Possible new files are inference_orchestrator.py (wire policy/dispatch), provider_orchestrator_authority.py (credential/policy fencing), and a small gateway catalog/pricing module. Avoid creating new layers simply to reach a file-count target. Existing supported ingress, authority, ledger and persistence contracts remain the foundation. New provider-specific logic belongs in integration seams, not scientific policy.

## 4. Proposed execution contract

Logical flow (not new independently deployed services):

```mermaid
flowchart LR
  F["Existing SIGMA features"] --> R["Existing resolver and PMT"]
  R --> A["Existing attempt admission / budget ledger"]
  A --> D["Orchestrator wire adapter"]
  D --> P["Perplexity Responses endpoint"]
  P --> N["Normalized response + actual model + usage"]
  N --> S["Existing settlement"]
  S --> V["Existing schema/domain validation"]
  V --> C["Existing accepted result and checkpoint"]
  R -. existing paths unchanged .-> E["Direct OpenAI / native ChatGPT / Gemini"]
```

Identity separation (illustrative, not a replacement data model):

| Concept | Example | Scope |
|---|---|---|
| User-selected connection | Orchestrator, owner-scoped opaque connection ID | Selection/billing boundary |
| Issuer / payer | Perplexity project API credits, user-funded | Credential generation and liability |
| Wire protocol | Responses over fixed Perplexity HTTPS host | Adapter detail |
| Requested model | Full catalog ID, such as anthropic/claude-sonnet-5-5 | Frozen before admission |
| Requested effort/mode | Reviewed effort, ordinary mode | Frozen before admission; no claimed Pro |
| Served model and actual effort | Exact response model and verified effective effort, if exposed | Observed outcome, not rewritten request |
| Physical attempt | Existing unique operation/attempt/claim, byte hash, bound tariff revision | Durable receipt, original funding/settlement |
| Domain artifacts | Existing portable findings, paper checkpoints and conversation | Never carry keys or incompatible native continuation |

The adapter must enforce the official URL https://api.perplexity.ai/orchestrator/v1/responses; send bearer credentials only there, disable redirects/environment proxy inheritance and automatic SDK retries, freeze the serialized request and claim it once, enforce existing byte/time/output limits, sanitize errors and IDs, and record response observation before scientific acceptance. Reuse the current exact-wire and once-only claim invariants rather than adding another request lifecycle.

Use existing text inputs and validated response contracts. For structured requests use reviewed text.format JSON Schema or a reviewed JSON/instructions path retaining the full schema and local validation. A response that is malformed, incomplete, refused or fails the domain schema must not become a finding. It may still be a financially known completed attempt. Never map the reasoner's text to the final answer, silently truncate context or reduce a user's configured output budget. Include an explicit output limit (reasoning included). If a model's effective capabilities do not fit the requested operation, report clear action-oriented status and allow an eligible configuration without resetting unrelated controls.

## 5. Catalog, UX, credentials and metering

**Catalog.** Discover models from the authenticated /models endpoint without generation. Intersect with reviewed, revisioned per-model profile: exact effort mapping, text/structured support, context/output limits, modalities, streaming and pricing (including input-size thresholds and cache premiums). Model list is evidence of advertisement/tier, not proof of ZDR, generation, or strict schema compliance. Unknown models remain unverified until reviewed. Cache by owner, connection, credential generation and profile revision. Invalidate only affected selection on key rotation/catalog changes. Existing valid selection stays usable during metadata refresh; no flickering controls or silent downgrade.

**UI.** In the existing Model provider dialog: Provider = Orchestrator, then API key, Model and Thinking. No account chooser or Pro checkbox when unsupported. Use existing compact controls and pill geometry; show selected gateway and model vendor/name without adding a different provider screen. Render saved key as an equal-length mask using server-returned length only; no key readback. Model list may display groups/labels, but use exact IDs. Summary alone shows transient status; inputs remain stable. Test model is an actual representative, bounded generation through the production admission path, followed by structured output validation. An advertised catalog or a 200 with no usable result is not success. The displayed success is scoped to the tested model/effort/capability profile; comprehensive feature parity is established separately by acceptance testing. Do not expose settlement jargon or require the user to resolve old internal test state. Tests of changed saved selections are new appropriately authorized operations, not replays of old uncertain claims.

**Credentials and privacy.** Store write-only keys in the existing owner system, separate from other providers; redacted logs/errors, protected export and no arbitrary base URLs. Preserve same owner, workspace, slot CAS, connection, credential generation and live access policy at claim. A Perplexity key reaches third-party models through its gateway; never represent this as direct ChatGPT or Google billing. ZDR is an organization configuration, not inferred from a model list or store=false. Do not change provider/retention route without authorization. No account credit purchase or pricing-cap adjustment.

**Metering.** Use frozen reviewed rates for the gateway, never direct-provider rates. For Responses, let I be total input tokens, R cache reads, W cache writes, O total output including thinking, Q reasoning subset. Validate nonnegative integer counts, R+W <= I, Q <= O, and expected cap. For reviewed text tariffs, where reasoning uses the regular output rate:

```text
cost_usd = ((I - R - W) * input_rate + R * read_rate
            + W * write_rate + O * output_rate) / 1_000_000
```

If a model has separate reasoning pricing, replace the last term with (O-Q)*output_rate + Q*reasoning_rate. Use Decimal arithmetic and reviewed rate band for measured context, including billed cache-write premium and applicable service-tier multiplier. Missing counts are unknown unless equal rates or other specific proof make the missing split irrelevant. An HTTP response is not sufficient proof of zero usage.

Before dispatch reserve the maximum admitted input/output and highest applicable per-token rates, including cache writes. Require a defensible input upper bound (reviewed tokenizer/limit or conservative context capacity) and real explicit output ceiling, not byte count relabeled as tokens. Standard/default service tier only in initial release; no flex/priority or long-lived caching knobs. Account for documented automatic cache-write charges even when omit cache options. Reject a configuration with no verifiable bound; obtain user direction only for a genuinely necessary budget change. Report actual cost with known usage; retain conservative original liability for missing, contradictory or nonterminal usage. Do not imply published base rates alone are a safe spending ceiling. [S4–S6]

## 6. Optional gateway Auto — not in fixed-model milestone

Perplexity can choose a different model per request using perplexity/auto. This is different from SIGMA choosing a different connection. The API returns the served model and routing headers; its default policy uses models that may be unavailable by tier, and compatibility filtering does not guarantee model-specific schema validity. This explains why a transparent end-to-end substitute is unsafe under today's exact binding and model equality checks. [S2–S4]

To enable it safely:

1. Freeze an explicit reviewed candidate universe, default model and compatible custom routes in the admitted intent. Check every candidate against workspace entitlement, privacy rules, capability, effort and context/output requirements. Do not admit unrestricted default Auto until its candidate universe and worst-case pricing can be bounded.
2. Reserve the maximum conservative cost envelope across every candidate including default/fallback and rate bands. If any candidate lacks a proven bound, omit it before dispatch or leave Auto unavailable.
3. Preserve requested model=perplexity/auto in the original intent, distinct from the observed served catalog ID and actual routing evidence. Validate the latter belongs to the frozen set; settle with the served model's frozen tariff and measured usage. If the ID or usage is missing, ambiguous or out of set, preserve evidence and liability; do not rewrite the binding or accept incompatible output.
4. Optional automatic reasoning must not be combined with explicit effort. Store requested Auto and observed effort/default as separate fields; no assertion of a numeric reasoning amount from an effort label.
5. Media requests can route to the default model and individual schemas can still be rejected. Verify the actual returned scientific contract, keep portable semantic context and do not replay model-native reasoning across vendors.

No changes to research adaptivity, role scheduling or global provider fallback are needed. Auto may follow in a separate reviewed change or milestone after named-model acceptance.

## 7. Recovery and acceptance

**Recovery:** Gateway handles documented same-model deployment failover internally. SIGMA should not issue duplicate HTTP requests after an uncertain dispatch, including after user Stop. An authenticated definitive non-billed rejection (e.g. documented 429) may use the existing policy for bounded backoff/new attempts, subject to Retry-After, available budgets and safe classification. Do not infer no charge solely from missing tokens, a timeout, 5xx, a lost stream or a browser error. Retain old observations, saved findings and holds; let eligible new work proceed under the remaining authorized session limits without requiring the user to interpret an internal attempt ledger. Stop only for a genuine session limit, unrecoverable configuration or lack of remaining authority; explain what remains actionable. Preserve evidence, no fabricated settlement or automatic payer substitution. [S2,S5,S6]

### Acceptance matrix (new provider, not mocked dispatcher)

| Gate | Required evidence |
|---|---|
| Connection and selection | Actual signed-in routes: owner isolation, valid/invalid/rotated key, stale revision, catalog invalidation, explicit slot selection and swap; no secret readback/export. |
| Physical transport | MockTransport checks fixed host/path, exact bytes and authenticated lease; one claim and external send; no credential leak or redirect; legacy endpoint bytes unchanged. |
| Model compatibility | Representative supported models from at least two vendors; structured responses, ordinary text, SSE/slow thinking, incomplete/refusal/invalid schema, invalid model/effort, catalog and access mismatch. |
| All AI-facing operations | Exercise registered compiler, Investigator/Skeptic/Supervisor, Brainstorm, restart, research auxiliaries/strategies and curation, workspace/chat, Q&A/ELI5, text conversion, paper generation and real PDF output through existing application entrypoints. Audit remaining registered consumer inventory and explicitly account for any modalities not supported. |
| Settlement | Read/write/uncached, reasoning, context rate bands, correct payer, output limit, missing/excessive usage and original receipt; verify billable incomplete result, unknown hold, explicit resume and no duplicate dispatch. |
| Mixed provider | Both PMT directions with existing ChatGPT/Gemini; preserve saved findings, paper checkpoint, accepted history and portable export/import. |
| Regression | Exact-head pinned Ruff check and format check, Pyright, targeted tests, full SIGMA CI and browser verification; independent adversarial review. |
| Field confirmation | Only after operator authorizes bounded live spend: actual owner-key model discovery, actual structured generation, short real research session that saves findings and can Resume, and representative AI-facing operations serving selected model. Confirm costs against available receipts. CI and a successful connectivity test alone do not establish live compatibility. |

### Delivery order and safe rollout

- **0 — Design only (current):** reviewed vendor contracts and SIGMA source; no production change. Do not reopen the stabilization campaign for speculative abstractions.
- **1 — Isolated named-model integration:** after stable base accepted, one branch; add the connection/authority/catalog and a Responses adapter, typed normalized metering, existing UI registration, representative offline fixtures together. Reuse existing direct OpenAI and Vertex code without changing their semantics. Start with a reviewed subset of models that support the complete required text/structured workload.
- **2 — Evidence:** expand to all real ingress paths and mixed-provider regressions. Integrate no new model until supported capabilities, bounds and evidence exist. Keep feature unavailable to ordinary users until release acceptance, no default promotion.
- **3 — Authorized field acceptance:** confirm real generation and research findings, Resume, paper and auxiliary operations. If no real account is available, mark live acceptance unverified rather than claim readiness.
- **4 — Optional Auto:** only after separate candidate-envelope/provenance and regression tests. Other gateway protocols, native media, tools outside SIGMA, image/video generation, Agent API, and further abstraction are non-goals unless an actual requirement warrants them.

Rollback: a disabled or unconfigured Orchestrator connection must leave existing providers, native account paths, project data and selected slots functional. Version any genuinely new persisted receipt fields additively; preserve backwards-readable historical evidence and avoid destructive schema migrations. If a schema evolution requires a database migration, test upgrade/reopen/rollback against actual shapes before release; do not use a downgrade on an incompatible user database. No spontaneous production rollout.

## 8. Open questions and confidence

- Which concrete gateway models support the exact current research and paper schemas, effort controls and response limits on the operator's API tier? Vendor docs show wire compatibility, not SIGMA domain success.
- Which input-bound method and gateway pricing evidence are sufficient under existing SIGMA monetary policy without impractical full-context reservations? Prove against actual supported request contracts and avoid guessing cache or reasoning costs.
- Are any currently shipped registered AI consumers dependent on raw files/video or server-native continuation beyond the inspected text paper/research paths? Audit the real consumer inventory and scope unsupported features explicitly before marking a model ready.
- Is automatic model/effort selection wanted for the first release? Recommendation: named models first, automatic deployment reliability already provided by the gateway; bounded Auto afterwards.

**Confidence:** high for the documented common Responses wire and stateless text; moderate for localized integration design; no live/model-tier or end-to-end operational proof. No estimate of percent code reuse is asserted without an implementation diff. Preserve the operator's stability boundary.

## Specification and architecture references

- **S1 —** [Perplexity Orchestrator quickstart](https://docs.perplexity.ai/docs/orchestrator/quickstart): endpoints, credentials, formats, state.
- **S2 —** [Routing and reliability](https://docs.perplexity.ai/docs/orchestrator/routing-and-reliability): model vs deployment routing, candidate compatibility, failures and streams.
- **S3 —** [Responses API reference](https://docs.perplexity.ai/api-reference/gateway-responses-post): permitted parameters, typed SSE, response/usage shape and errors.
- **S4 —** [Model catalog and pricing](https://docs.perplexity.ai/docs/orchestrator/models); [List Models API reference](https://docs.perplexity.ai/api-reference/gateway-models-get): known capabilities/exceptions, usage tiers, rate bands, cache premiums.
- **S5 —** [Reasoning and caching](https://docs.perplexity.ai/docs/orchestrator/reasoning-and-caching): supported effort mappings, output ceiling, usage buckets and model-specific continuation.
- **S6 —** [Orchestrator FAQ](https://docs.perplexity.ai/docs/orchestrator/faq); [Projects and billing](https://docs.perplexity.ai/docs/getting-started/projects): access, credit, unsupported features, limit and failure behavior.
- **SIGMA —** [Provider-agnostic architecture](https://github.com/bkramerext/sigma/blob/d363e0a7bbd7d122bd43214e94ced49c61fcadda/docs/PROVIDER_AGNOSTIC_ARCHITECTURE.md), [Adding a model connection](https://github.com/bkramerext/sigma/blob/d363e0a7bbd7d122bd43214e94ced49c61fcadda/docs/ADDING_MODEL_CONNECTION.md), [#1461 controlling scope](https://github.com/bkramerext/sigma/issues/1461).
