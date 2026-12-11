# Detached provider release policy

This is a server-only composition contract, not authorization to activate
provider registration. The existing release gate and all dispatch-kind
restrictions remain in force.

## Operator inputs

- Explicit approved actor, SIGMA project ID, canonical workspace-relative
  locator and operation class for each grant. A research grant covers Start
  and Resume; the durable ledger pins the first trusted cap tuple. The policy
  does not authorize project membership or provider selection.
- For each grant, explicit cumulative call/token/dollar ceilings, cost scope,
  request/response byte limits, output-token limit and timeout. No default
  grant. Repeated jobs are additionally constrained by live workspace quota.
- Explicit global and user sponsored spend ceilings, window, and user token
  budget. Existing sponsorship grants, forced mode, membership and credential
  fences still apply; no local default is accepted at this bootstrap boundary.
- For Vertex, an independently approved verifier, private verification key
  and fresh authenticated successful-generation observation for the exact
  SIGMA owner/project, connection, Google subject, billing project, location,
  authorization generation, model and effort. Observations expire within
  five minutes; ambiguous, missing, stale or mismatched observations deny.
  The signing key is never supplied by an HTTP request or persisted here.
  The signer must independently establish generation access; IAM, catalog
  listings and countTokens are not sufficient. No live probe is authorized
  by this change. The verifier and key must be provisioned externally.
- Separate operator approval, reviewed lifecycle support for each provider
  and domain, and offline acceptance before enabling any new route.

Use `prepare_release_components(private_state_directory, grants=...,
vertex_source=...)` only from an approved server bootstrap. Its registration
and budget policy are detached; neither installs routes or changes the
release gate. The caller must validate private storage and explicitly compose
the returned components. No production grants or keys are shipped.

## Remaining boundaries

Vertex source proof is rechecked against the verified connection scope
during catalog selection and against the exact SIGMA project before
execution and at the lock-held preference fence. Global settings metadata
does not authorize any project. An expired or absent proof cannot enable a
Gemini connection. With a Vertex verifier configured, registered execution
requires explicit selection; Auto cannot safely establish a competing
credential's current health inside the selected credential's lock. The
sponsor-only composition retains its existing Auto behavior.

Neutral research and auxiliary job lifecycles and Vertex domain adapters
are wired for offline acceptance. An independently reviewed signed observation
is still required; no production verifier or live grant is supplied.
Until complete generation-count coverage is independently verified, reserve
the entire reviewed input capacity plus output and conservative tariff.
No count-based reduction is installed.

Personal remains unavailable: OpenAIAttemptAuthority rejects direct plan
transport (wire parity) and remote personal-worker transport (broker-side
atomic admission and disconnect fence). A personal_worker flag cannot supply
those authorities. No fallback to sponsored credentials is allowed. The
release gate remains closed.

## Auto admission (staged follow-up)

A configured Vertex verifier permits Auto only if priority is recomputed at
the durable claim under the same owner Gemini vault, project, auth and settings
locks. Gemini uses its existing credential fence; a sponsored Auto attempt
acquires the competing Gemini vault before the project/auth/settings/ledger
sequence. A newly eligible higher-priority connection denies the stale attempt,
never redirects it. Explicit selections retain exact revision fencing. The
operator must serialize sponsored configuration rotation with process lifecycle.
Personal is still excluded; direct plan wire compatibility and remote broker
atomic claim/disconnect/receipt ownership remain separate implementation gates.
