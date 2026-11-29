# Wave 2 context policy (v3)

The new policy is frozen for newly started paired sessions. Previously saved
sessions retain their historical policy and response schema. The final
provider request—not the historical index or a manifest pointer—remains the
authority for artifact, step, computation and passage citation permissions.

* Complete current peer output is protected from routine compaction. The
  actual complete request is bounded; an unfit mandatory packet fails safely.
* Historical candidates are scored deterministically by exact lexical overlap,
  materiality (including negative findings), explicit retrieval and recency.
  No semantic equivalence, correctness or consensus is inferred. Original
  artifacts remain immutable. Derived notes may be deduplicated exactly.
* Retrieval is bounded to accepted same-strategy history, earlier terminal
  sessions in the same project, and the existing authorized frozen source
  service. Cross-strategy continuation remains explicitly approved. No model
  call, live network fallback or acquisition authority is introduced.
* Causal request IDs bind session, strategy, originating role/slot and request.
  The exact request audit records redacted retrieval outcomes before dispatch.
  A different source digest/version on retry is reported, not substituted.
* Context and wire byte counts are distinct from token counts. The audit stores
  the actual serialized body and its hash; optional history is compacted
  against both constraints. Final representation counts and catalog qualify
  initial selection diagnostics. Legacy data does not acquire invented audits.
* Strict role schemas omit only procedural lists for which no eligible input
  exists. Their compatibility defaults are empty lists; a nonempty response
  referencing an absent procedure is rejected. Passage IDs never enter the
  artifact or obligation-closure namespace.
* Substantial Skeptic prose and argument summaries have expanded character
  ceilings. API-key mode retains the existing reviewed model output ceilings,
  currently 128,000 tokens; ChatGPT transport retains its provider-controlled
  generation limit. Existing budget reservation and explicit clipped-response
  recovery remain unchanged. Character ceilings are not token predictions.

## Caching investigation (C9)

OpenAI's [Prompt caching guide](https://developers.openai.com/api/docs/guides/prompt-caching)
describes automatic caching of matching exact prompt prefixes on supported
API models. Identical instructions and schema are stable components, not
proof of an identical provider-internal prefix: dynamic context, provider
serialization and model/transport behavior also matter. The v3 audit records
a digest of the model, instructions and schema, excluding changing user
context, for offline comparison. No cache directives, prewarming, repeated
paid probes, or artificial research restrictions are introduced. Existing
reported cached-token usage is distinct from this digest. The extent of
caching or savings for SIGMA's API, ChatGPT, and private transports is
unmeasured. This policy makes no live research-quality or cost-improvement
claim.

## Remaining integration verification

The saved passage lookup and citation validator are PURPLE-owned additive
interfaces. If the module is not integrated, external passage lookup reports
unavailable and passage citations fail closed. Integration requires
provider-free passage, retry, export/import and combined-policy verification.
No independently authorized live acquisition is implied. Cross-source text
pooling and broader semantic deduplication are deliberately not enabled
without exact provenance and behavioral evidence. Local checkout/formatter
are unavailable in the worker executor; exact-head CI is required.

## Reverse-review corrections

Versioned retrieval outcomes bind the first known digest or passage IDs, even
when an earlier outcome was unavailable. A later contradictory bound outcome
cannot authorize replacement. Retrieved passages compete with optional history
at the outer wire guard. Exact derived note reuse retains row IDs and original
saved text; complete peer arguments, requested originals and trusted source
passages are not pooled. Frozen prior-session and optional peer relevance use
lexical overlap behind materiality and retain legacy defaults. Exact non-passage excerpts may share a dispatch-only source text pool across
uploaded evidence and retrieved method notes; identity, version and extraction
metadata remain on each source row. Trusted passage rows remain unchanged,
so no text alias can grant passage permission. Broader trusted-passage pooling
remains unverified pending a compatible permission contract.

The private Personal worker RPC serializes the wrapper separately; its gateway
posts the decoded payload through httpx `json=`. The pinned httpx 0.28.1
encoder uses compact non-ASCII UTF-8; the provider-free test compares its
actual encoded request bytes with SIGMA's audited bytes. The gateway's
ASCII-escaped 1 MB validation bound is separate and conservative; no provider
call or permission change is involved. Durable pre-compaction and final
source inventories store bounded identifiers/reasons, not retrieval targets;
unidentified and over-limit entries are explicitly counted. The provider's
manifest remains bounded.

PURPLE's exact-version source-extract request and explicit reported-inspection
subset are now available through the v3 role schema and caller. These fields
are absent from old schemas and inactive passage procedures. Supplied source
versions remain authoritative; self-reported inspection is not independent
verification. Combined real-service and scheduler tests remain required.

### Acceptance-completion additions

The v3 outgoing assembler consolidates redundant static citation and methodology instructions without changing the historical schema path. It reconsiders exact derived-note pooling after portfolio assembly, excludes protected full current-peer and requested-original rows, and retains distinct near-equivalents. The source pool can also represent a trusted passage's exact text and context span; it retains every passage ID, source ID, version, hash, and coordinate. The independent trusted validator must grant exactly the same permissions before and after pooling, otherwise the literal text is retained. Missing or altered aliases fail the trusted validation. No alias confers closure or independent verification.

For Personal inference, the worker now measures and forwards the same compact UTF-8 provider body; the separately bounded RPC wrapper includes the opaque binding and timeout, not provider credentials. The provider-free test routes the actual backend RPC through the actual worker HTTP application into a fake upstream, comparing the received bytes and SHA-256 to the exact role audit under Unicode, escaping, schema and budget pressure. Both RPC size gates and the role wire guard remain active. Byte counts are not token measurements.

The bounded peer-input access comparison derives counts only from a unique completed same-strategy peer's integrity-checked saved request. It supplies no previously unseen targets or source identities, does not assert inspection, and never classifies a disagreement from counts. The actual paired scheduler fixture distinguishes a substantive counterexample with full current-peer access from an unresolved missing premise, requests historical material from both roles, resumes after a persisted pause, and retains substantial accepted derivations/reviews while refusing to promote a clipped response. PURPLE's separate mandatory combined fixture exercises fake-authorized external acquisition from both roles. No live provider, acquisition, RQ or cost measurement is implied by these scripted checks.
