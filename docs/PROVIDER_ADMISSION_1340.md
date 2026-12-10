# B4 admission continuation — detached candidate

Base e5d16dfa80ba2645b21eec7488b203937eba18c3; dependencies: approved helper
95b2503c34824d66f6f270f2bb1af1ba832f1f22 and B1 interface
1fb63f7fb139dc917a55bb8bdbf21125ed01d071. These dependencies have now landed on main 205b976c; this draft reconciles
only its own changes. Blue #1349 verified session epoch remains a prerequisite.

The new module implements the B1 claim-ID authority interface, durable
attempt intent and settlement using the existing cloud_research transaction
and calls table. A separate versioned table stores funding, claim, binding
digest, exact wire evidence, frozen tariff, bounds and unknown/settled usage.
No new sponsor debit for Vertex or subscription. Existing legacy calls remain
the token and sponsor allowance projection. The new table and legacy row
commit together. No provider I/O in the ledger. A competing claim cannot
reconcile the winning attempt; old unknown cannot replace known settlement.
No raw credentials, wire body, or native state persisted.

Not a production fence yet: provider-specific lifecycle lock integration,
verified session epoch, trusted pricing and policy factory, generic routes,
non-hosted execution path, strict RQ preservation, recovery and domain
projection, complete tests and activation all remain mandatory. The injected
fence must be authoritative; an ordinary read of a credential is insufficient.
No project-wide provider/model pin. Historical records not rewritten.

Important review gate: the current conservative cross-funding dollar cap
rejects a job containing unknown subscription liabilities. Coordinator must
ratify whether a future USD cap excludes subscription allowance by definition;
never infer it was free. Existing historical legacy charge semantics preserved,
and a mixed new dollar-funded attempt must not bypass historical liabilities.
No production activation.

## Follow-up: scoped cap and generic HTTP boundary

Explicit metered caps count metered liabilities only; Personal remains unknown
and not metered, consumes token/call budgets, and may precede a new authorized
metered attempt. All-provider caps refuse unknown Personal exposure. Cap scope
and limit freeze in a durable per-job record; a legacy job cannot opt into
metered scope merely by changing a policy argument. An explicit authorized
reconciliation migration is required for historical jobs or changing the cap.
No inference decision depends on historic provider/model.

The inactive provider router factory calls Blue's verified session epoch
helper (actual browser proof, not supplied identity), checks same-origin
mutations, validates owner/epoch again after trusted snapshot acquisition,
uses the scoped catalog and receipt-backed store, and returns no activation
marker. The injected snapshot fence must use real authorization state and
generation locks; a test double does not establish production credential
authority. Still needed: concrete provider inventory/catalog source, production
mount and exact allowlist, durable receipt quota/retention and recovery, local
admission, legacy projection mutation guards, pricing and cap migration
authorization, full dependency-integrated CI.

Legacy claim-owned calls cannot be directly settled or released by the old
per-call mutation functions. Bulk recovery still needs detail reconciliation.
The HTTP tests use the real inactive router and receipt store with a mocked
session verifier and trusted snapshot fence; no claim of real provider auth.


Bulk legacy recovery mirrors only already-unknown claim projections into
their durable intent row, without releasing or repricing them. Generic
receipt storage has a per-owner bound of 4096 rows and fails closed for new
operations at capacity; existing IDs remain queryable/idempotent. Retirement
requires authoritative proof of expired session epochs before any eviction.
Read-only preflight returns current opaque connection/model/effort, with no
credential or attempt ID, and rejects a changed selection or unavailable
saved preference. Production registration remains gated by real snapshot
resolver and lifecycle locks.


Durable credential-free binding evidence is persisted atomically with the
intent, including original connection/account/project/location/generation
and verified session epoch; historical_binding is owner-scoped audit data,
not a route resolver. Observations retain physical/terminal state, HTTP
status, inclusive input/output/cache/reasoning counts and invalid flag even
when charge remains unknown. Conflicting terminal evidence quarantines the
attempt without releasing its original hold; previously settled evidence is
never repriced. No credential, body or native continuation is persisted.
Pre-existing development-only detail rows without binding evidence fail
closed rather than reconstructing identity from a current connection.


The inactive GeminiAttemptAuthority now resolves actual service access and
compares every immutable provider scope field, reconstructs the server-only
lease for Blue's staged dispatch_fence, and holds the actual auth DB
BEGIN IMMEDIATE role/session check inside the vault lock through claim
reservation. Fail closed until the staged dispatch fence lands. The trusted
policy factory must prove project permission, price/bounds and capability;
it remains an integration dependency. No live calls executed. The auth DB
role fence currently rejects collaborator-only roles not represented by
active auth grants, and requires a valid proof; dedicated local authority
and role/epoch lifecycle tests remain mandatory.


Detached lock-order correction: legacy local_sponsored_principal invokes
_persist_user_state and writes auth DB. Existing _spend_ceiling_decimal,
_global_spend_period and _local_default_admin_global_exempt can invoke it.
Calling any of them under the new auth BEGIN IMMEDIATE can self-deadlock.
FencedRole now carries the SAME auth DB transaction; locked_quota resolves
sponsor eligibility/forced mode/role, per-user allowance and global
window using that connection and explicit environment. FencedQuota passes
the existing private workspace and quota values to the ledger; the global
sum query is pure. The generic legacy fallback remains isolated test
compatibility, not used by the lifecycle adapter. Local signed-in private
workspace supported at this boundary; unauthenticated legacy local route
and collaborator-only grant/lease policy remain explicit separate gates.

## Exact landed Gemini fence and lifecycle tests

Blue #1353 is merged at fde380e3. The lifecycle authority calls its exact
integer-expiry dispatch_fence directly, then real auth DB transaction and
ledger commit. Offline fixtures use actual local auth DB and encrypted Gemini
vault, actual cloud ledger SQLite schema; they test competing auth/vault
writers, revoke-before-admission, stale generation/expiry and settlement
of the original claim after session revocation. No provider calls. The
read-only inventory exploration from detached 1eba8be is not included in
this focused correction batch; production policy and mount remain separate.


## Detached follow-up (not part of #1352)

Real read-only independent provider inventory resolves owner-bound contexts,
Gemini's existing vault metadata under the actual owner lock, and exact scoped
OpenAI model catalog using the current verified context. Vertex has no
approved complete reviewed model/effort and tariff evidence, so no selectable
Vertex model is fabricated. Catalog fingerprints are read-only cache identity,
not credential lifecycle authorization. The source cannot be used as a write
or dispatch fence. The cache tracks cancelled-but-still-running tasks against
capacity, rejects cancellation-suppressed timeouts, and gives advertised-only
rows short TTL. Reviewed OpenAI bounds retain existing conservative
byte+8192, long-context multipliers and cache-write upper rate; Personal has
no tariff. Sponsored allowance remains API-rate-equivalent, not invoice
dollars. Exact pricing, scoped Vertex review, local unauthenticated and
remote Personal worker admission, mutation and project fences, and domain
registration remain activation gates. No live provider I/O performed.


Detached resolver continuation: exact scope travels with fresh read-only
selection; binding_for assigns a new attempt ID and freezes the current
payer. OpenAIAttemptAuthority supports ONLY explicitly configured sponsored
API-key transport, checks exact token fingerprint and mode again under live
auth fence, and never substitutes the sponsor's default plan. Personal
credential_fence re-reads local user-owned ai_store under the same lock as
disconnect, but direct plan transport and remote worker remain blocked until
B1 parity/broker atomic admission. Router no longer re-enters auth resolution
under its future lock-held snapshot fence, and explicit select supplies its
requested connection ID to the fence. A concrete project/lease and settings
mutation fence still needs implementation, tests, and cross-DB lock-order
approval; RouteResolver remains inactive. Operator secret rotation must be
serialized with process lifecycle, no arbitrary dynamic file rewrite during
admission. No activation or live I/O.

# Next bounded increment

This PR does not mount the generic API, select a provider in production, or
change legacy dispatch. Only explicit configured sponsored API-key paths are
currently supported by the new snapshot/authority pair. Default sponsored
ChatGPT plan, local direct plan and broker worker remain legacy pending Red's
transport parity and atomic worker admission; Gemini connection metadata is
scoped under the vault lock, but no selectable model is fabricated without
reviewed Vertex capability and pricing. The project execution/lease fence
and operator secret rotation contract remain activation gates.


## Detached project admission fence

The proposed lock sequence extends the approved vault→auth→ledger fence
to provider lifecycle→project file→collaboration DB→auth DB→ledger. No
await inside the project/auth/ledger critical section. It uses the real
project file mutex, collaboration BEGIN IMMEDIATE, current membership,
immutable project identity, exact run reservation and runner hash, bound
research lease (when shared), and refuses deletion/expired/mismatched
leases. Paper respects current per-run execution reservation and any live
project lease. The exact canonical workspace-relative project locator and
job kind must match the active durable ledger row. No history model/funding
pin, no missing legacy reservation fallback. Domain integration still must
supply exact execution identity and verify lock order against all actual
call sites; inactive legacy routes unchanged. The detached fixtures and
code are not yet verified by CI.

## Detached actual sponsored fixture and monetary precision

Offline fixture exercises real signed-in auth, cached verified model metadata
(no network), scoped preference and route, real project fence and ledger,
credential/mode/owner mismatches and logout before/after claim. Exact integer
ratio nano-dollar conversion uses upward liability and downward cap rounding
independent of Decimal context, with bounded SQLite integers. Legacy REAL
projections no longer divide using ambient Decimal precision. Absent/None
openai_mode is omitted from historical binding JSON, preserving old digests.
The fixture is authored but not yet CI verified.

Reconciled on main 3ec07e8; preserved landed explicit-mode serializer and
binding behavior. New sponsored route explicitly binds api_key; no default
plan activation until enforceable cap evidence. Research operation/job/run
IDs must agree; optional trusted scheduler attempt ID is preserved for
Blue's RoleIdentity. Existing isolated low-level fixtures retain no-project
fence only for compatibility; domain RouteResolver requires execution.
Pinned local Ruff/Pyright and complete checkout are unavailable in the
connector environment, so CI is the execution gate for this increment.
