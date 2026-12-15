# Gemini OAuth and project selection (Wave A, #1334)

Gemini authorization is a separate Google Cloud OAuth grant, not SIGMA
Google sign-in. The connection service accepts only a verified SIGMA
member/admin, uses that owner's encrypted grant store, and allows the
primary or a secondary Google account to authorize the Cloud scope.
A browser session-bound state, HttpOnly cookie, PKCE S256 and verified
OIDC nonce/subject protect the one-time authorization callback. The
access-token UserInfo subject must match the signed ID token. The
popup returns static completion HTML; the browser polls authenticated
same-origin endpoints for status. No credential is returned to the UI.

## Configuration prerequisites (not deployed)

Run `./sigma setup` for local configuration diagnostics and assisted OAuth setup.
On a terminal, accept the default **Set up Gemini? [Y/n]** prompt or skip.
The ordinary launcher supplies local-auth mode, loopback origin and default private
storage. Setup saves missing external OAuth credentials in owner-only files under
that root, with a protected manifest; explicit environment and checkout .env
settings take precedence. It creates the default 32-byte vault key only if absent
and no existing vault data requires recovery. It never rotates existing keys.
Noninteractive setup does not prompt. The actual sign-in and Gemini grants remain
user actions after launch.
 These checks do not
contact Google or establish actual model access. Optional Gemini configuration
may be omitted entirely for a non-Gemini installation; if supplied, complete
all administrator prerequisites. Shell values take precedence over checkout
.env (including explicitly empty values).

* Create a **separate Google Cloud OAuth application project**, not merely
  another client within the existing SIGMA sign-in project. Google token
  revocation can remove all grants for an OAuth application project.
  Register the exact redirect URI:
  <configured SIGMA origin>/api/ai/auth/callback/gemini.
* Configure GOOGLE_GEMINI_OAUTH_CLIENT_ID and
  GOOGLE_GEMINI_OAUTH_CLIENT_SECRET (or its supported _FILE variant).
  The service rejects the sign-in client's project-number prefix.
* Provision SIGMA_GEMINI_VAULT_KEY_FILE as an absolute path to a
  distinct 32-byte binary AES key, mode 0600, outside the vault directory.
  Protect and back up this key separately from the encrypted grant files.
  The service uses the private cloud-auth root's gemini-vault subdirectory
  (0700), not a research workspace, bundle, environment ADC or shared
  service-account credential. Existing SIGMA identity is unchanged.
* Configure OAuth consent, authorized test users and verification as
  required by Google. The Cloud scope grants broad OAuth access, bounded
  by the consenting user's IAM; do not use it for unrelated Cloud actions.
  Callback handling clears the ASGI query before response start. Verify
  redaction using sentinel values at every ingress, proxy and access-log
  layer before enabling hosted authorization. Hosted use fails closed
  until SIGMA_GEMINI_CALLBACK_LOGGING_VERIFIED=1 is set by the operator.
  Existing authenticated local Google mode uses the same flow; unsigned
  local development and the cookie-less local auto-admin shortcut require
  real SIGMA sign-in first. Hosted configuration remains unverified.

## Callback logging release gate

The app clears the callback query at response start. The offline router
fixture observes the ASGI request target at that point and verifies that
sentinel state and code do not appear in the response. This is not a
test of a deployed ingress, actual Uvicorn access logger or Vite proxy.
The checked-in Dockerfile starts Uvicorn with its default access logging;
host Caddy, direct host Caddy and container Caddy proxy API traffic,
and local Vite can proxy it. Their static files do not establish the
effective deployed logging configuration.

Before setting SIGMA_GEMINI_CALLBACK_LOGGING_VERIFIED=1 for hosted use,
the release owner must:

1. Identify every active ingress/reverse proxy, application process,
   request tracing/error collector, and log forwarder. Configure query
   omission/redaction for the exact Gemini callback path, including
   rejected requests and upstream failures. Never use real OAuth codes
   for verification.
2. In the intended configuration, exercise the callback with distinct
   synthetic state/code sentinels, including invalid state, missing
   session, wrong Origin/Host and forced upstream error responses.
3. Inspect all effective access/error/trace logs and forwarded copies
   for both sentinels. Verify the callback response has no-store and
   no-referrer, and no token/code/state. Retain sanitized evidence of
   the test without the sentinels or other secrets.
4. Record tested configuration/commit and explicit release signoff.
   Repeat after logging or proxy changes; unset the gate if verification
   is absent or stale. For local live authorization, verify Vite/local
   server logging first as well.

No deployment or live authorization was performed in Wave A.

## HTTP contract

All selection/status operations use authenticated same-origin POST and
the existing SIGMA window/session headers. GET connections is read-only.
POST /api/ai/gemini/start uses an empty JSON object body and returns
authorization_url and attempt_id, or an owned, still-valid pending_id and
account_label for a staged grant. A busy start is never automatically resent.
POST resume is an idempotent, browser-bound recovery read; it returns an owned
staged grant or a specific recovery error, without opening new consent.
POST status returns authorizing/project_selection/denied/failed/expired;
project_selection includes pending_id and account_label. POST projects
returns projects, discovery_status, manual_allowed, confirmation_required.
POST catalog requires pending_id, project_id, location. It verifies the staged
project and returns only the intersection of live publisher metadata with
reviewed exact model/Thinking capabilities. Publisher metadata is scoped with
X-Goog-User-Project to that verified project; no generation request is made.
It is selectable catalog evidence, not proof of generation entitlement.
The registered dialog requires an explicit compatible pair before committing.
POST commit-selection requires model_id and thinking_id, rechecks the live
catalog and commits the pair and slot selection in the same CAS transaction.
Its durable receipt fingerprint includes both fields.
POST verify requires pending_id, project_id, location. It validates the staged
account/project without confirming a connection or mutating the provider
selection; the response echoes project_id and location and returns IAM/API/
billing validation with inference explicitly unverified. It may refresh the
pending grant using the existing owner-locked token rotation rules. Cancel
remains available, and confirm repeats validation rather than trusting the
browser's previous response.
POST confirm requires pending_id, project_id, location. POST cancel
accepts exactly one attempt_id or pending_id. POST disconnect accepts
connection_id. GET connections returns public metadata only.
Use the existing session header on the initiating window; callback reads
the original window's scoped cookies. Polling can temporarily return 409
while an authorization operation holds the per-owner lock. Only proven 409
busy responses on idempotent status/discovery/verification/catalog/recovery
reads receive bounded abortable backoff (six attempts, at most about seven
seconds of backoff). Other conflicts are surfaced without retry. Mutations,
consent, commit and inference are never retried by this recovery helper.

Project search uses Resource Manager v3 projects:search, bounded pagination
and manual entry when listing is unavailable. Confirmation checks
aiplatform.endpoints.predict and serviceusage.services.use with
testIamPermissions; where visible, checks active project, Vertex API
and billing state. Missing visibility is explicitly unknown; known disabled
service/billing or missing permission blocks confirmation. This never
enables an API, edits IAM, changes billing, lists models or invokes inference.
An IAM check is not proof a particular model or location is accessible.

Connection IDs are opaque and stable for an owner/account/project/location.
Credential generation changes on explicit account reauthorization, not
ordinary refresh; access returns server-only token and binding metadata.
Disconnect removes only the selected connection and erases its local
account credentials when no other confirmed connection uses them.
Cancel and expiry discard only local pending state. No operation sends
a Google grant-wide revocation request: this could invalidate another
SIGMA owner's grant for the same Google subject. remote_revoked is
always false. A user may separately revoke this application's access in
their Google account; that action can affect other connections.
Routine refresh synchronizes aliases of the same refresh token within
one owner's locked record. Google's cross-owner refresh behavior and
actual OAuth lifecycle remain unverified.
No automatic fallback or dispatch exists in this Wave A service.

## Verification and references

MockTransport + locally signed fixture JWT tests:
uv run --locked --no-sync python tests/test_gemini_connection.py
The dedicated CI workflow runs this suite in a network-isolated namespace.
No live authorization, IAM probes, billing changes or paid inference
were performed. Production OAuth consent, callback deployment/log
configuration, real model/endpoint access, and integrated mixed-provider
dispatch remain unverified and subject to later release gates.

Google reference contracts:
- https://developers.google.com/identity/protocols/oauth2/web-server
- https://developers.google.com/identity/openid-connect/openid-connect
- https://docs.cloud.google.com/resource-manager/reference/rest/v3/projects/search
- https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/access-control


### Durable connection mutations (activation prerequisite)

Confirm and disconnect require a client-generated canonical UUIDv4 `operation_id`.
Authenticated GET `/api/ai/gemini/operations/{operation_id}` returns the terminal
receipt (`applied` or `rejected`) or `unknown`. An absent or busy receipt is not a
rejection; clients must not automatically retry a mutation. The owner lock
serializes writes; the encrypted vault replacement commits the receipt and
connection change together, fsyncs the file, replaces it, then fsyncs the parent
directory. A lost response after replacement is reconcilable by reading the
receipt. Receipts are owner- and verified-session-epoch-scoped and bind the
operation action and payload digest; they never include tokens or account labels.
The 512-record owner cap fails closed rather than evicting live replay protection;
records expire after 31 days, beyond the 30-day absolute login lifetime. A busy,
unknown or storage failure must remain unresolved in the UI. Proof renewal does
not change the verified session epoch; new login/window adoption does. Pre-upgrade
pending OAuth flows are invalidated locally and require a fresh attempt; confirmed connections
and historical project artifacts remain unchanged. Disconnect affects only future
authorization, never accepted project history. No live activation is established by
these offline tests.

### Dispatch admission fence

The server-side `GeminiService.dispatch_fence(expected: GeminiAccess)` holds
the owner vault lock, checks the exact current confirmed grant and access lease,
and revalidates session/role. Use it only around the short durable attempt claim
and budget reservation transaction. Acquire vault before admission DB; release
before provider I/O. No network or await inside this synchronous context.
The caller must independently serialize actual session/role revocation with
admission in the auth database; the vault lock alone cannot guarantee that.
A competing disconnect or reauthorization either wins before admission, making
the old lease stale, or fails busy while the claim is fenced. A later revocation
cannot erase an admitted attempt or its original payer. Do not persist a token.

## Local transactional selection (#1495)

With the explicitly mounted local provider registration, the dialog uses
`POST /api/ai/gemini/commit-selection` with pending_id, project_id, location,
expected_revision and operation_id; the old independent confirm route is
disabled in that mode. The encrypted vault prepares the staged grant, then
the mounted settings store atomically commits the selection and receipt.
Recovery checks the exact durable database identity and operation binding
before promoting the grant. Query
`GET /api/ai/providers/operations/{operation_id}` to reconcile an ambiguous
response; do not repeat a mutation with a fresh ID blindly. The store
identity detects replacement, not arbitrary same-store backup rollback.

For a fresh administrator key, create an owned private directory outside
the vault, then use a system-provided cryptographic generator with a
restrictive umask (example for a new key only):

```sh
umask 077
mkdir -p "$HOME/.sigma/gemini-keys"
chmod 700 "$HOME/.sigma/gemini-keys"
(set -C; openssl rand 32 > "$HOME/.sigma/gemini-keys/vault.key")
```

Do not overwrite an existing key; existing encrypted grants depend on it.
Set SIGMA_GEMINI_VAULT_KEY_FILE to the absolute key path. Supply the separate
OAuth client secret via a protected file or environment override. Do not
print keys or copy them into the checkout. Run `./sigma setup` for local
checks; passing does not authorize live provider use.
