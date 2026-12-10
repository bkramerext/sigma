# B4 routing and accounting implementation boundary

Issue #1340; authorized bounded implementation by mailbox 20261210102102.
The isolated modules are pure helpers, not active routing, model discovery,
credential access or funding admission. No production imports, API mounting,
database mutation, dependency changes or activation marker. The canonical
trusted attempt binding and usage envelope belong to B1 #1337; these helpers
consume only credential-free inventory projections and scalar usage values.
Do not construct a second competing dispatch identity.

## Additive storage plan (not implemented)

- Per verified owner: selection schema version, revision, requested opaque
  connection ID or null (automatic), last selected ID per provider kind.
  Persist explicit unavailable requests; no reinterpretation as automatic.
- Per owner and connection: separate preferences revision, selected model and
  thinking ID. Do not attach credential material, account tokens or global
  environment overrides. Use compare-and-swap in the eventual write transaction.
- Map existing explicit personal/sponsored intent only when identity/eligibility
  establishes a valid owner-scoped connection; otherwise retain unavailable.
  Preserve the forced/test sponsor policy. A null request resets Auto, not a
  fifth provider.
- Catalog cache scope will include owner, opaque connection, provider family,
  inference principal, billing project/location, credential generation and
  capability revision. Cache only sanitized metadata; bound TTL and size,
  coalesce concurrent discovery and retain transient 429 separately from scoped
  404. No network discovery until A2/B1 provider metadata contracts are agreed.
- Preserve historic sponsor ledger and strict RQ wire invariants. Add an
  independently versioned per-attempt tariff snapshot and normalized receipt
  under transactional ownership/CAS, not a reinterpretation of old receipts.
  Unknown required liability fails closed; subscription usage is not a zero
  dollar charge. Missing or invalid usage retains the existing hold.
- Pricing helpers require explicit child-rate semantics (set equal to parent
  when provider documents inclusive equal pricing); unknown child prices are
  not free, and no tariff is registered here. B1 must establish conservative
  bounds for actual provider wire, including potential billable categories
  outside these text-only token subsets, before use for admission.
- Future generic DTOs match Green's inventory/catalog contract; the
  provider_ui_version:1 activation marker is withheld until all consumers
  support correct per-request binding. Blue owns Gemini OAuth DTOs. No local
  auto-admin, guest, foreign owner or imported connection ID is authority
  for new Gemini admission.

Run `PYTHONPATH=src python tests/test_provider_routing_1340.py` with standard
library only. These tests verify helper behavior, not production dispatch.


## Second isolated increment

The standalone ProviderSettings store creates only its own version-one tables,
with independent owner/connection preferences and selection revisions. It is
not mounted or connected to existing cloud authentication. Initialization
preserves unresolved explicit legacy intent as a blocking field, never Auto.
The future admission adapter must resolve or reject that field; no production
caller yet. The verified connection/pair inputs must come from trusted
server-side checks, never an HTTP request. The cache coalesces scoped tasks,
has bounded entries/in-flight discovery, timeout and transient expiry, and
does not publish invalidated results. No network loader is implemented.
Unknown child tariffs now reject maximum liability; malformed usage flagged
by B1 must be passed as invalid_usage (pending Red's receipt contract).
Tests use only synthetic metadata and a temporary isolated database.


## Third isolated increment

Inventory DTO derives its effective selection directly from the exact
owner-scoped snapshot and remembered selection, not a supplied Selection.
Every ModelEvidence carries an explicit CatalogScope; cache publication,
DTO and choice validation require exact equality, including account,
billing project, location, authorization generation and capability revision.
Mutation receipts use schema v2 (additive v1 migration), owner+operation ID,
opaque verified session generation and request digest. Applied or rejected
receipt and settings update commit in the same transaction. Missing receipt
is unknown, not definitive rejection; a conflicting operation ID cannot
write again. All settings mutations use the single receipt-backed mutate entrypoint.
No production auth/session-generation source or API is mounted yet.

Portability requirement: project/session/paper historical model and provider
are attribution, never a future routing constraint. New operations use
current authorized selection even if historical provider is unavailable.
Dispatched or ambiguous individual attempts keep the exact immutable binding
and reservation; no duplicate call or re-routing. Compatible native context
requires B1 exact scope, otherwise reconstruct from transferable semantic
history; bundle transfer must not grant dispatch authority or import tokens.
Actual domain restart/import integration and real bundle regressions require
B1/B2/B3; the current helper tests demonstrate fresh selection across
unavailable historical provider only, not migrated production callers.


## Fourth isolated increment: preference proof and migration isolation

The preference write accepts freshly established trusted CatalogScope, a
reviewed capability, and evidence for that exact scope; separate unscoped
verified-pair lists are removed. This proves scope consistency, not session
liveness or actual provider access; the eventual router must obtain fresh
scope from the authoritative owner-bound credential resolver and fence
authorization at admission. Settings DB initialization rejects unrelated
table sets, foreign application IDs, and unsupported versions before changing
SQLite metadata. v1 migration preserves selection/preferences and introduces
the receipt table. No shared cloud DB path is permitted.

Portability source audit: research_sessions.py _frozen_session_configuration
(8137) and _apply_live_model_selection (8149, used in several restart/dispatch
paths) already separate live model selection from dispatched calls; B2 must
replace connection identity admission at 9264 and all continuation/restart
paths with new-attempt binding, not compare history against current provider.
papers.py start/restart expected_binding gates around 7443/7940/16513/19088/
19266 and model response check at 12035 need B3 review; actual response model
validation remains per attempt, not historical paper-wide pin. project_bundle
portable_bundle at 172 and project_copy rebase_copy at 190 are transfer
boundaries: keep accepted artifacts and historic provenance immutable, strip
usable native continuation/credential authority, new owner resolves their own
selection. Actual imported session/paper mixed-provider tests remain required
before activation; no edits to these worker-owned paths here.
