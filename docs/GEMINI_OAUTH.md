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
  Ensure the callback's query is excluded from HTTP/access/proxy logs.
  Existing authenticated local Google mode uses the same flow; unsigned
  local development and the cookie-less local auto-admin shortcut require
  real SIGMA sign-in first. Hosted configuration remains unverified.

## HTTP contract

All selection/status operations use authenticated same-origin POST and
the existing SIGMA window/session headers. GET connections is read-only.
POST /api/ai/gemini/start returns authorization_url and attempt_id.
POST status returns authorizing/project_selection/denied/failed/expired;
project_selection includes pending_id and account_label. POST projects
returns projects, discovery_status, manual_allowed, confirmation_required.
POST confirm requires pending_id, project_id, location. POST cancel
accepts exactly one attempt_id or pending_id. POST disconnect accepts
connection_id. GET connections returns public metadata only.
Use the existing session header on the initiating window; callback reads
the original window's scoped cookies. Polling can temporarily return 409
while an authorization operation holds the per-owner lock.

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
Disconnect removes all that owner's connections for the selected Google
account, because Google revocation is grant-wide rather than project-only.
Cancellation avoids revoking an already-confirmed grant for that same
owner. If different SIGMA users deliberately authorize the identical
Google account with this OAuth application, Google may invalidate the
other user's grant on revocation; no other owner's local record is read or
changed. Disclose this account-wide behavior in the disconnect UI.
Remote revocation failure is reported; local access is removed regardless.
No automatic fallback or dispatch exists in this Wave A service.

## Verification and references

MockTransport + locally signed fixture JWT tests:
uv run --locked --no-sync python tests/test_gemini_connection.py
No live authorization, IAM probes, billing changes or paid inference
were performed. Production OAuth consent, callback deployment/log
configuration, real model/endpoint access, and integrated mixed-provider
dispatch remain unverified and subject to later release gates.

Google reference contracts:
- https://developers.google.com/identity/protocols/oauth2/web-server
- https://developers.google.com/identity/openid-connect/openid-connect
- https://docs.cloud.google.com/resource-manager/reference/rest/v3/projects/search
- https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/access-control
