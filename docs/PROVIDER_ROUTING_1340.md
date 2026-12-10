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
