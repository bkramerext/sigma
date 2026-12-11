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

Registered domain job lifecycles currently admit sponsored API-key funding
only. The Vertex proof is plumbed into the actual registration resolver, but
does not by itself enable Vertex or Personal jobs. Their selectable routes,
job funding policy, and registered domain acceptance must be separately
completed and reviewed. A signed observation authenticates the verifier's
claim, not Google's independent attestation. No positive production evidence
exists here. Until a complete exact generation-count contract is independently
verified, Vertex reserves the entire reviewed input capacity plus output and
the conservative reviewed tariff. No count-based reduction is installed.
