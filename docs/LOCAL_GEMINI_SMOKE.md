# Local Gemini composition and smoke acceptance (#1500)

**Status:** automatic local connector candidate, pending exact CI and review.
General release remains closed. Operator authorization is required for live
OAuth, paid inference, IAM/billing changes or hosted publication. No live
smoke is certified.

## Before a candidate is approved

- Record the exact candidate commit and the merged commits for #1496, #1498 and
  #1500, operating system, browser version, CI workflow results, and independent
  review. Do not use a moving branch as evidence for a specific candidate.
- Use the normal checkout-local setup and launch procedure in
  [Local Hosting](LOCAL_HOSTING.md): `./sigma setup`, then
  `./sigma start --navigate`. A clean-install and actual Chrome check are
  separate evidence, not implied by source review.
- Preserve the existing checkout-local ignored configuration and private auth,
  provider selection, and project stores. Back up project bundles and record
  the previously selected provider without copying credentials or logging
  private paths. Do not use a real research project for a first smoke.
- Use real local Google sign-in for identity and workspace tests only after
  explicit OAuth authorization. Do not substitute `--signin`, mock auth, or
  a hosted identity for the verified local account. Existing browse-only and
  local ChatGPT paths must remain usable when Gemini is not configured.
- An administrator must provision the correct Gemini OAuth client, approved
  redirect origin, protected vault key, and the exact permitted Cloud project,
  model, and location according to #1496's reviewed setup contract. The Google
  sign-in client and inference OAuth client are different authorities. Do not
  enable APIs, IAM, billing, or change spending ceilings as part of this smoke.
- #1498 must provide the actual approved local provider entitlement, funding
  policy and current reviewed pricing/token bounds. Metadata discovery and
  an OAuth success alone do not authorize generation. Missing policy or
  unsupported model/effort is a stop condition.

## Ordinary local connector

The candidate uses the existing `sigma.server:create_app` launch path, local
Google identity, the separate Gemini OAuth client and private vault key,
and the server's ordinary funding policy bound to the same registration
object used by the routes. General source release readiness remains false.
The normal configured local launcher validates real identity and administrator
Gemini configuration and mounts both trusted budgets and explicit registration.
Hosted/mock/auto-admin/browser-lab/simulated-sponsor launches retain their
existing experience. The former activation variable is ignored for ordinary
local startup, including old values of 0 or 1; remove it from old configuration
at your convenience. No user activation step is required.

Use the existing local `.env` or shell configuration:

- `SIGMA_CLOUD_AUTH_ENABLED=1`, `SIGMA_CLOUD_AUTH_LOCAL=1`,
  `SIGMA_CLOUD_PUBLIC_ORIGIN=http://127.0.0.1:5173` (or the exact configured loopback origin).
- `SIGMA_CLOUD_AUTH_HOME` (private owned absolute directory),
  `SIGMA_CLOUD_ADMIN_CONTACT_EMAIL`, `GOOGLE_OIDC_CLIENT_ID` and
  `GOOGLE_OIDC_CLIENT_SECRET` (or `_FILE`).
- `GOOGLE_GEMINI_OAUTH_CLIENT_ID`, `GOOGLE_GEMINI_OAUTH_CLIENT_SECRET`
  (or `_FILE`) and `SIGMA_GEMINI_VAULT_KEY_FILE` as described in
  [Gemini OAuth](GEMINI_OAUTH.md). Use a separate OAuth application project.
- `SIGMA_MOCK_AUTH=0`, `SIGMA_LOCAL_AUTO_ADMIN=0`, no simulated sponsor or
  Personal browser-lab mode.

Run `./sigma setup` then `./sigma start --navigate`. Sign in to SIGMA to
open the connector; do not authorize a live grant or dispatch until the
operator checkpoint permits it. The supported registered execution routes
retain their entitlement, budget and payer checks; Personal subscription,
sponsored plan and hosted worker execution remain unavailable in this mode.
There is no fallback to an API key. Existing installations lacking Gemini administrator configuration still open
the new connector dialog with setup guidance; existing execution remains
available without registered selection. Partial configuration fails setup
validation, but a direct launch retains the dialog and existing execution.
Rollback uses the previous known-good application revision, not a user activation
switch; no saved credentials or project data should be deleted.
Setup prints Gemini availability separately from ordinary setup success, even
when all Gemini settings are absent. ChatGPT does not require Gemini setup.
The setup accessor reports prerequisite names, not secret values or proof
of Google entitlement. Use the approved local setup instructions to obtain
and configure these inputs; do not copy credentials from another user.

## Offline first: product and safety checks

Run `./sigma test` and the exact candidate's dedicated provider and browser
workflows. The test fixture must exercise the actual composed application,
not a test-only replacement of the registration gate, workspace or budget
policy. Reuse prior #1341 acceptance where the real code and relevant
contract are unchanged; record the exact test names and commit evidence.

| Area | Evidence required |
| --- | --- |
| Launch and capability | Normal launcher; unconfigured browse-only and local ChatGPT still function; hosted/unsupported registration fail closed; no misleading capability. |
| Identity and setup | Signed-out and signed-in states, real identity-bound workspace, invalid configuration and origin denied; callback access log contains no synthetic code/state/error sentinel. |
| Dialog | Existing pills, account/project staging, cancel leaves saved selection unchanged, commit saves exact choice, dynamic eligible model/effort and durable restart. |
| Execution | Actual registered research/proposal/paper/workspace ingress; immutable accepted evidence and original cap on allowed continuation; exact physical claims and payer/account/project/model attribution. |
| Failure | Normalized usage-limit toast, explicit user-driven fallback only, canceled/unknown charge held and never automatically resent; denied scope or cap before send. |
| Restrictions | Hosted Personal and sponsored-plan authority, independent editorial receipt copy and ambiguous settlement remain explicit gates unless separately verified. |

The initial private-store/default-inactive composition fixture is
`tests/test_local_provider_composition_1500.py`. It does not by itself
demonstrate enabled local execution or actual Chrome behavior.

## Operator checkpoint for live acceptance

After the exact candidate has passed offline gates, obtain explicit approval
for the particular Google account, Cloud project, region, selected model and
effort, and a finite call/token/dollar ceiling. Start with a single smallest
permissible operation; proposed upper bound **one call**, **at most 32,000
total admitted tokens**, and **USD 0.25** internal liability. These are proposed
maximums, not authorization or a guarantee that a model's reviewed request
bounds fit. If the actual conservative wire/output liability cannot fit the
approved ceiling, stop before dispatch and request a revised bounded plan.
Do not silently raise caps, change project, or retry a potentially billed call.

Record redacted account/project/connection identifiers, requested and actual
model/effort, operation and attempt identifiers, admitted and observed usage,
settled amount/funding and outcome. Confirm the provider-side billing project
independently. Any selection mismatch, unknown liability, credential exposure,
unexpected spend, automatic fallback, or workspace mismatch is an abort.

## Shutdown and rollback

Stop with Ctrl+C or `./sigma shutdown`. Restore the prior supported local
configuration and previously selected provider only through its ordinary UI
or approved configuration controls. Do not delete the auth store, receipt
ledger, saved research, or imported history; do not manually edit the billing
ledger to clear unknown claims. Preserve redacted diagnostics and reconcile
uncertain charges before any subsequent execution. Reverting a code change is
not a license to replay a paid operation.

Report each requirement MET, UNMET or UNVERIFIED, with exact head and CI
links. Record any live result and remaining release-gate disposition in
#1341/#1332. No hosted deployment or #1461 architectural cleanup is included.
