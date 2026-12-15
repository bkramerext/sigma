# #1547 Gemini recovery handoff

Base: a117059f736347131e6ac25abd3ef41188f6d295. Separate branch fix/1547-gemini-recovery; #1546 and the operator's stashes were not changed.

## Diagnosis and implementation

The callback holds the owner vault lock across token exchange and identity validation. A concurrent status read therefore legitimately receives local 409 busy. The registered transport discarded its structured code and treated it as final failure. Separately, begin() can return an owned pending grant while the transport required a new attempt/URL. Both paths failed before project discovery. These are reproduced local protocol failures, not evidence that the original screenshot came from Google or that every 409 is busy.

The transport now retains only allowlisted codes and bounded stage diagnostics. Only explicitly idempotent Gemini reads retry proven 409 busy, with six attempts, abortable capped backoff and jitter. No mutation, authorization start, consent, commit, cancellation, disconnect or inference is resent. Busy start recovers via a new browser-bound read-only resume endpoint; an existing staged grant is reused without a new Google prompt. Persistent conflicts identify their next step. Existing session leases, callback state/cookie/PKCE/OIDC checks and pending-grant ownership remain in force.

Project search and authorized manual entry retain the server's IAM/API/billing validation. Publisher catalog requests now use X-Goog-User-Project from the exact verified account/project binding, scoped only to the publisher GET. The staged catalog shares the existing exact reviewed model/Thinking parser. The dialog requires an explicitly chosen compatible pair before switching provider. Commit revalidates the live staged project/catalog, fingerprints the pair, and writes the pair and selected slot in the same existing CAS/receipt transaction. Empty or malformed catalogs cannot produce a usable connection or change the old payer. Publisher metadata plus reviewed compatibility establishes selection eligibility; it does not prove generation entitlement, and no inference is used to probe it.

## Executed verification

- Gemini backend: 35 passed, including held callback/status busy, owned pending resume, invalid/empty catalog, incompatible Thinking, atomic pair persistence and idempotent/conflicting replay. Existing tests cover stale identity, grant expiry/revocation, discovery pagination/denial, project permissions and encrypted storage.
- Catalog: 2 passed. Settings: 13 passed. Local bootstrap: 2 passed. Local provider composition: 15 passed.
- Frontend protocol/error/backoff + provider contract tests: 15 passed. TypeScript and production frontend build passed. Pyright: zero errors. Repository Ruff check and format check passed.
- Actual Chrome/React with production HTTP transport, synthetic Google/API fixture: six recovery scenarios passed (normal account chooser with transient status busy; staged resume; busy-start recovery; non-busy 409; listing denied with verified manual entry; empty catalog with no commit). No external requests or inference. The real backend is exercised independently by the HTTP/service tests; the browser fixture is not a live Google OAuth test.
- Existing actual browser provider session-generation regression passed, including stale reads/writes/receipts, journal isolation, explicit None/reconnect/disconnect, pending cancellation and legacy setup.
- Browser pilot inventory and CI inventory checks passed; new browser case is registered in the existing browser job. Full ./sigma test is running, not yet claimed complete. No remote CI was used as an intermediate debugging loop.

## Acceptance limits and smoke

Code and deterministic browser recovery evidence are MET. The operator's current real Google callback, project list and model selection on this candidate are UNVERIFIED. No credential reset/deletion, Google IAM/API/billing changes, project creation, deployment, live or paid inference occurred. Existing Personal/Sponsored and Primary/Secondary state is retained until explicit verified slot selection. No known external Google gate has been demonstrated on this candidate. If Google requests new consent during smoke, the operator must choose the intended account and approve Cloud access once; SIGMA sign-in is separate. Do not infer a Google permissions problem from local 409 contention.

Use Connect in the Model provider dialog, resume/authorize the account, choose the returned project or enter an authorized project ID, then explicitly select an available Gemini Model and compatible Thinking. Verify the selected account/project and persisted pair without sending a prompt. Draft only; live acceptance and independent review remain open.
