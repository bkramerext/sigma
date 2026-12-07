# SIGMA Deployment History (archived)

## 2026-12-07 — SIGMA v0.5.0 production release

Deployed the exact merged `main` SHA
`883434a9cc6589c9f81651dc23bc670d81b80b13` (PR #1308, version 0.5.0).
Ruff lint and format, Frontend build, SIGMA verification, and Browser
verification passed on this SHA. The local full `./sigma test` completed with
all steps passing.

Before cutover, production was healthy on v0.4.4 at
`cef25725202604ae87ce8113641d4e1d25e17404`. The guarded helper passed host
preflight and built both images before changing the release pin. A fresh
application-consistent copy was made with SIGMA stopped on the existing boot
disk at
`/var/backups/sigma-state-v050-pre-883434a9-20261207T215904Z/state`. The
root-owned backup directory is mode 0700, contains 353 files, and a
checksum/metadata comparison found no differences. The complete copy retains
15 zero-byte files under `auth/workspaces/provider-slots`; a separate
read-only verifier view excluded only that lock-only directory. Verification
passed three SQLite integrity checks, 3 identities/workspaces, 24 projects,
74 persisted artifacts, one matching TeX/PDF pair, 10 terminal historical job
rows, and 124 accounting calls ($8.562287 recorded/reserved; 18 reserved or
unknown outcomes).

The guarded command was:

```sh
sudo python3 /opt/sigma/current/deploy/deploy-gce-release.py \
  883434a9cc6589c9f81651dc23bc670d81b80b13 \
  --backup-verified --schema-compatible
```

The release pin, checkout, and backend/frontend image revision labels match the
full SHA. Backend image ID:
`sha256:c50dc075c968c58ed3b93ad40da007fc9d81214ec17981a0b220c132adf2660b`.
Frontend image ID:
`sha256:e683e1c8d02261c2a31b1da22ac885f6b7f770fd63587ea872f82f72488e82e2`.
The existing persistent state disk UUID
`28ef67cb-4da8-46e7-9a8b-dce0470153a5` remained mounted. `sigma.service`, Caddy,
the Personal broker service, and all three application containers are healthy.

Post-deployment read-only verification matched the pre-deployment data counts:
3 identities/workspaces, 24 projects, 74 artifacts, one matching TeX/PDF pair,
10 terminal historical job rows, and the same 124 accounting calls and
$8.562287 recorded/reserved amount. Public HTTPS served Version 0.5.0 / Build
`883434a`; hosted auth reported enabled and ready; `/api/health` returned the
expected anonymous 401; and Google login-start redirected to
`accounts.google.com` with the production HTTPS callback. Real Chrome About
acceptance passed at 1440, 390, and 320 pixel widths, including the touch help
interaction. Maintenance remained off. No Google account sign-in or paid
inference was performed.

## 2026-11-17 — SIGMA 0.4.3 production release accepted

PR #885 supplied the hosted Personal ChatGPT worker and automatic Paper Score
changes. Production acceptance exposed a remaining Personal-session admission
defect: the hosted research gate required the deployment Sponsor credential for
every ChatGPT-mode session, including sessions bound to a user's isolated
Personal worker. PR #886 fixed the funding identity and admission checks while
preserving the hosted usage ledger, reviewed model-price requirement, and
existing Sponsored/API-key paths. Exact merged `main` SHA:
`613b14156adf8b0a0856ce2eda3cac2cf89d9b07` (version 0.4.3).

All exact-SHA checks passed: Ruff, eight SIGMA test parts, three browser
acceptance shards, integration, main parity, and two-creator PDF acceptance.
The focused `tests/cloud_research.py` regression passed with a provider-mocked
Personal session; Ruff and Pyright passed. No provider call was made by Red.

Before cutover, production was healthy on
`af013331c38f5c1a9b3cb931ceaa295ab8c0a1d3`. The guarded helper deployed the
exact merged SHA with `--backup-verified --schema-compatible`. A fresh
root-only, application-consistent copy was made on the existing boot disk at
`/var/backups/sigma-state-hotpatch-pre-613b1415-20261117T0317Z/state`. The copy
is root-owned mode 0700; a checksum/metadata comparison while SIGMA writers
were stopped was clean. The full copy retains four zero-byte mode-0600 files
under `auth/workspaces/provider-slots`; the read-only restore-verifier view
excluded only that lock-only directory. Verification passed three SQLite
integrity checks, 3 identities/workspaces, 23 projects, 59 research assets,
one matching TeX/PDF pair, and 68 accounting calls ($6.483116 recorded or
reserved; 17 reserved or unknown outcomes). Existing job and liability records
were preserved.

After deployment, the release pin and backend/frontend image labels matched
the merged SHA. `sigma.service`, `sigma-personal-broker.service`, and Caddy were
active; all three containers were healthy. Backend deployment readiness and
the private broker socket passed. Effective inference provider remains
`chatgpt`; hosted Personal and Sponsored access remain enabled independently,
and the intended sponsor email still matches production configuration. No
provider credentials, billing limits, SIGMA allowances, administrator
identity, or infrastructure were changed. Public HTTPS returned 200, hosted
authentication reported ready, and a fresh Google login-start returned the
expected redirect to Google's account chooser. Saved job/call counts were
unchanged immediately after deployment.

**Human acceptance:** On November 17, the operator confirmed the bounded
production Session → Stop passed and the production paper workflow worked.
This explicit approval completes 0.4.3 acceptance. The follow-up acceptance
remediation remains in PR #886; any later hotfix is separate from this release.

## 2026-11-14 — v0.4.2 hosted Brainstorm fence hotpatch

PR #868 added a hosted-only fence for the local-only Brainstorm feature; PR
#869 taught GCE preflight to accept and strictly validate the existing
`SIGMA_CLOUD_PERSONAL_CHATGPT_NOTICE_ENABLED` boolean setting. The final
merged `main` SHA is `c2fd32134a4cfb1d3b30a2e4f05b28005521466d`. All 14
exact-SHA checks passed: eight SIGMA test shards, the two-creator PDF check,
three browser groups, Ruff, and frontend build. Version remains 0.4.2.

Production was healthy on `ff9ca956c3d7d4b97591606248da61175fc5462e` before
cutover. A first guarded attempt stopped at host preflight after the notice
flag was temporarily added: the prior preflight allowlist rejected it. The
environment was restored from its root-only pre-deployment copy, with no
release or service change. After PR #869 merged, a fresh complete state copy
was made on the existing boot disk at
`/var/backups/sigma-state-hotpatch-pre-c2fd3213-20261114T212555Z/state`.
It contains 237 files (47 MB), is root-owned mode 0700, and its checksum and
metadata comparison had zero differences. Read-only verification passed three
SQLite integrity checks, 3 identities/workspaces, 23 projects, 54 research
assets, one matching TeX/PDF pair, 70 job records, and 59 accounting calls
($6.085737 recorded/reserved; 16 reserved or unknown outcomes).

The guarded helper deployed the exact merged SHA with
`--backup-verified --schema-compatible`. After the new preflight was active,
the operator-authorized notice flag was set atomically to `true` in the
root-owned mode-0600 environment file, and `sigma.service` restarted
successfully. Backend, frontend, and edge are healthy. The backend and
frontend image source labels match the deployed SHA; the existing healthy edge
image was retained. Effective inference remains `chatgpt`, and the configured
sponsor email matches the designated account. No credentials, provider
spending limits, SIGMA allowances, or administrator identity were changed.

Live post-deployment checks confirmed the same identity, workspace, project,
artifact, job, and accounting counts as the verified backup, and direct
read-only checks passed SQLite integrity. The public cloud-auth status is
enabled and ready, target `hosted`, with the notice enabled. An unauthenticated
Google login-start returned HTTP 302 to `accounts.google.com` with the HTTPS
production callback. No Google account sign-in or paid inference was
performed. Real Chrome showed no Brainstorm entry on Home; `/brainstorm` and
`/chat` displayed the local-only fallback; `/api/chat/config` returned 404.
Exact-SHA browser CI passed the hosted sponsored connection and browser
acceptance checks. A signed-in production user's pill click and “Oh, Darn.”
dialog were not exercised because no authenticated user session was used;
the flag and browser UI regression are verified separately. Anonymous
`/api/health` returned the expected 401.

The local full `./sigma test` run on this workstation had unrelated failures
in `tests/project_collaboration.py` and `tests/research_qa.py`; all exact-SHA
SIGMA CI shards passed. No schema or research-state changes were made.

## 2026-11-14 — PR #859 hosted-sponsored-pill hotpatch

PR #859 merged as `ff9ca956c3d7d4b97591606248da61175fc5462e`, with the same
Git tree as its checked head. Version remains 0.4.2. All five exact-tree CI
workflows passed: Ruff, frontend build, SIGMA verification (eight test shards
and real two-creator PDF acceptance), Browser verification, and Project Types
browser acceptance.

Before cutover, production ran `3508d560e35043f65f507deefef7841c5a076c68`;
systemd and all three containers were healthy. Effective inference provider
was `chatgpt`, sponsored inference was enabled, and
`SIGMA_CLOUD_SPONSOR_EMAIL` matched the designated sponsor. The dedicated
persistent ChatGPT registration and model catalog passed a non-inference
readiness check. Four saved `project_spend_limit_exceeded` sessions were
recorded under `api_key` before this release; no such errors appeared in the
last two hours of backend logs. No provider billing settings, credentials, or
SIGMA spending limits were changed, and no provider inference ran.

A fresh, application-consistent state copy was made on the existing boot disk
at `/var/backups/sigma-state-hotpatch-pre-ff9ca956-20261114T0550Z/state`.
It contains 228 files (47 MB), is root-owned mode 0700, and its full-tree
checksum/metadata comparison was clean while the service was stopped. The full
copy retains `auth/workspaces/provider-slots` and its four zero-byte locks. A
separate verifier view omitted only that lock-only directory. The read-only
restore verifier passed three SQLite integrity checks, 3 identities and
workspace mappings, 23 projects, 53 artifacts, one matching TeX/PDF pair, 10
terminal historical job rows, and 59 accounting calls ($6.085737
recorded/reserved; 16 reserved or unknown).

The guarded helper command was:

```sh
sudo python3 /opt/sigma/current/deploy/deploy-gce-release.py \
  ff9ca956c3d7d4b97591606248da61175fc5462e \
  --backup-verified --schema-compatible
```

The protected release pin, backend/frontend image labels, and release record
match the full SHA. Backend image ID:
`sha256:b6b701a10a2e1d66e85a6cb53d2cde222911da7040079c4bbb719e2175217a75`.
Frontend image ID:
`sha256:70f571ff42b60f64e1a79ffd6c22db041a857bf248b3ee5869f192dc732f9b83`.
The existing healthy edge image
`sha256:cf1bd22f2415bc99b785ece1df2c49d32985ac4ac42d84df335be17350593693`
was retained. Systemd and all containers are healthy; the approved persistent
state UUID `28ef67cb-4da8-46e7-9a8b-dce0470153a5` is unchanged.

Post-deploy read-only checks retained 3 identities/workspaces, 23 projects, 53
research assets, and the same job and accounting status counts. Credential-free
backend readiness passed. Public DNS, private-port, HTTP redirect, HTTPS/TLS,
SPA, and hosted API readiness checks passed. A fresh Google login-start request
returned HTTP 302 to Google's authorization host and used the configured HTTPS
callback path; no Google account sign-in was completed. No paid inference ran.

Hosted Personal ChatGPT remains unavailable under the existing OpenAI
registration: the documented plan-use flow requires a loopback `127.0.0.1`
callback, not the hosted HTTPS callback. No new permissions were requested. The
required real 180-second production Session acceptance remains outstanding
until an authorized Google user session is available in the production browser.

The material below is preserved from the former combined deployment runbook
for traceability. It contains version-specific authorization records, previous
release controls, schema-specific compatibility analysis, past outcomes,
and backend operational notes. **It is not a current production deployment
procedure and does not authorize a release.** Use
[DEPLOYMENT_RUNBOOK.md](DEPLOYMENT_RUNBOOK.md) for the current routine
procedure and [OPERATION_RUNBOOK.md](OPERATION_RUNBOOK.md) for live host and
incident guidance.

## 2026-11-14 — second SIGMA v0.4.2 production deployment

This supplementary cutover deploys merged `main` SHA
`2cc08b5eae6acd661d485878f4ce84ca962786f8`, containing PR #850 (Google
sign-out and guest-sample sign-in return to Home) and PR #851 (About legal
action styling and Home invitation retry). Version remains 0.4.2. The first
v0.4.2 deployment above remains an accurate record of its original source and
cutover.

The #851 checked PR head was `548a2072ed669e4f8705fbc6f016a8c8a454861e`,
with tree `faa01017aeb805a42727196cd33d707cb1f62a8a`; the deployed target tree
is `1dff1d19aa8084f49357a6a2d0c43e154a30450f`. Since trees differ, the green
PR-head checks were not treated as equivalent to the deployed target. GitHub
checks on the exact target SHA passed: Ruff, frontend typecheck/build, all
eight SIGMA test shards, the real two-creator PDF gate, and all three Browser
acceptance jobs; Project Types acceptance ran successfully as a step in the
Browser workflow. The project UI and tests changed after the PR head, but no
backend or data-schema files changed.

Before cutover, production was pinned to the first v0.4.2 SHA
`0201c706d0ad63d3909016c9c4cc35e6f9ecb074`; systemd and all three containers
were healthy. All 23 host preflight checks passed. The persistent state disk
remained mounted at `/srv/sigma-state` with UUID
`28ef67cb-4da8-46e7-9a8b-dce0470153a5`, and the existing 96 GB boot disk had
68 GB free. A fresh app-consistent copy was made on that boot disk at
`/var/backups/sigma-state-v042-second-pre-2cc08b5e-20261114T002323Z/state`.
The full copy contains 196 files; its root and `state` directory are root-owned
mode 0700, and source ownership/metadata were preserved. The full tree's
checksum/metadata rsync comparison was clean. As before, the complete copy
retains the unmapped `provider-slots` directory with three zero-byte lock
files; only the separate read-only verifier view excluded that directory.
SQLite integrity and restore verification passed against that view before
cutover.

The guarded deployment helper ran with `--backup-verified --schema-compatible`
and reported success. Protected release pin, checkout, release record, and
backend/frontend image source labels match the full target SHA. Backend image
ID: `sha256:ea3112b5e2ae9853ce348fa69f39e2f82f1b0b7a31e1f275176c775343431e14`.
Frontend image ID:
`sha256:17ee7817898a552875a808c62a7040d6c106fa21b9335718f91c36142745b521`.
The existing healthy edge image
`sha256:cf1bd22f2415bc99b785ece1df2c49d32985ac4ac42d84df335be17350593693`
was retained. Systemd and all three containers are healthy, the approved disk
UUID is unchanged, and maintenance is off.

The post-deploy read-only verifier passed: 3 SQLite integrity checks, 3
identities/workspaces, 21 project records, 49 research assets, one verified
TeX/PDF pair, 10 terminal historical job rows, and 53 accounting rows
($5.938237 recorded/reserved; all 15 reserved or unknown outcomes retained).
Public DNS, private-port, redirect, HTTPS/TLS, SPA deep link, same-origin API,
hosted Google-auth readiness, Google OAuth-start redirect, and anonymous
`/api/health` (expected 401) passed. Real Chrome showed `Version 0.4.2 · Build
2cc08b5` and 26 guest samples. Against the deployed UI, the About legal actions
rendered as transparent underlined text links, the Terms quote was italic, and
the Home invitation request displayed and retried its text-only `Try again`
action after a browser-mocked 503; that mocked invitation did not write to the
production backend. No real Google account was signed in or signed out. The
exact-target Browser CI passed the guest-sample and sign-out navigation checks;
a live authenticated account round trip was not performed. No paid inference
ran.

The previous provider configuration and sponsor provisioning remain unchanged
from the first v0.4.2 deployment; see that entry for the operator-only action.

## 2026-11-13 — SIGMA v0.4.2 production deployment complete

PR #846 merged the 0.4.2 release notes/handoff. Version-only PR #848 merged
release SHA `0201c706d0ad63d3909016c9c4cc35e6f9ecb074`; checked PR head
`454b930a602b52bf659de0eedab466d565833b2c` has the same Git tree. Ruff,
frontend build, all eight SIGMA test shards, the real two-creator PDF gate,
Browser verification, and Project Types browser acceptance passed.

Before cutover, the VM was RUNNING, systemd and backend/frontend/edge were
healthy, all 23 host preflight checks passed, and 69 GB remained free on the
96 GB boot disk. The persistent state filesystem remained mounted at
`/srv/sigma-state` from UUID
`28ef67cb-4da8-46e7-9a8b-dce0470153a5`. A complete root-only backup was made
on that existing boot disk at
`/var/backups/sigma-state-v042-pre-454b930a-20261113T231812Z/state`. It has
178 files; the `state` root is root-owned mode 0700, and the complete tree
preserves source ownership and metadata. `rsync -aHAXnci --numeric-ids
--delete` found no differences.

The full restore verifier reports one unmapped workspace folder:
`provider-slots`, which contains only three zero-byte lock files. This directory
was preserved in the complete backup. A separate temporary verification view
excluded only that lock-only directory and passed all read-only restore checks
before and after deployment: 3 SQLite integrity checks, 3 identities and
workspaces, 20 project records, 47 research assets, one TeX/PDF pair, 10
terminal historical job rows, and 50 accounting rows ($5.938237
recorded/reserved, including 15 reserved or unknown outcomes).

The guarded helper ran with `--backup-verified --schema-compatible` and
reported success. Protected release pin and checkout match the merged SHA.
Backend image ID is
`sha256:091a91ac98f0048acb1aa404dd14b40ed0d41461c41fd59007f863bd3cf101c9`;
frontend image ID is
`sha256:c4be3ee7efc5c60c4b9c395ce5c3775d42a5d8910d55adebe1851390df3dc57e`;
both image source-revision labels match the full SHA. The existing healthy edge
image `sha256:cf1bd22f2415bc99b785ece1df2c49d32985ac4ac42d84df335be17350593693`
was retained. `sigma.service` and all three containers are healthy, state UUID
is unchanged, and maintenance is off.

Public DNS, private-port, HTTP redirect, HTTPS/TLS, SPA deep-link, and
same-origin API probes passed. Hosted Google auth returned `enabled=true`,
`ready=true`, and anonymous status; the sign-in endpoint produced an HTTP 302
to Google's authorization endpoint. Real Chrome loaded 26 guest samples, About
reported `Version 0.4.2 · Build 0201c70`, OAuth start returned HTTP 302, and
there were no page errors. No authenticated OAuth completion or paid inference
was performed.

Production inference remains `api_key`. The intended sponsor email
`zetacontinuation@gmail.com` is configured, but the persistent sponsor auth
home `/var/lib/sigma-auth/chatgpt-sponsor` and its credentials file are absent.
The hosted API key still encounters OpenAI `project_spend_limit_exceeded`; this
is an OpenAI project hard spend-limit issue, not SIGMA's accounting allowance.
An authorized sponsor must complete the app's ChatGPT OAuth flow to provision
its dedicated persistent credentials before routing production to `chatgpt`.
An OpenAI project/organization owner must separately review the project's
**Monthly spend limit** and **Enforce a hard limit**, then raise/disable the
provider-side cap if authorized or wait for reset. No billing setting,
credential, IAM policy, or research data was changed, and no paid call ran.

Local `./sigma test` on macOS/Python 3.14 failed in `project_collaboration.py`
and `research_qa.py` with host filesystem path/symlink behavior; all exact-tree
Linux CI checks passed. No standalone local frontend build was run after the
full-suite early failure; the required frontend build workflow passed.

## 2026-11-13 — SIGMA v0.4.1 production deployment complete

PR [#831](https://github.com/bkramerext/sigma/pull/831) merged the v0.4.1
version bump. The final release SHA is
`03781befac94ef1235fd5630e2f061abcd4fd9c8`, following the v0.4.1 source
cutoff `9faa3e667766b35d75ae3113ba5db22405c55802`. All 14 exact-merge GitHub
checks passed: eight SIGMA test shards, three Browser acceptance jobs, the
two-creator real PDF gate, frontend typecheck/build, and Ruff. The local
`./sigma test` run on macOS/Python 3.14 failed in `project_collaboration.py`
and `research_qa.py`; the exact merged-SHA Linux CI passed every required
check. A standalone frontend production build passed. No paid inference ran.

Before cutover, production was healthy on v0.4.0 at
`02cd31299deb9581bf31de60aafcfe057012733a`, and its checkout matched the
protected release pin. All 23 host preflight checks passed. The boot disk UUID
was `016a55ad-ee12-4ca2-ba46-31afd363950e` with 71 GB free; the persistent
state disk remained mounted at `/srv/sigma-state` from UUID
`28ef67cb-4da8-46e7-9a8b-dce0470153a5`. Projects used schema versions 8 (15),
9 (1), 11 (1), and 13 (2), all within the 1–13 range supported by both the
previous and candidate code.

A consistent copy was made after stopping SIGMA writers at 2026-11-13
02:23:30 UTC, on the existing boot disk at
`/var/backups/sigma-state-v041-pre-03781bef-20261113T022329Z/state`. The copy
is `root:root` mode 0700 and contains 149 files. A checksum/metadata rsync dry
run found no differences; the read-only restore verifier passed three SQLite
integrity checks and the data baseline below. The service was active again by
02:23:42 UTC.

The guarded command was:

```sh
sudo python3 /opt/sigma/current/deploy/deploy-gce-release.py \
  03781befac94ef1235fd5630e2f061abcd4fd9c8 \
  --backup-verified --schema-compatible
```

The production stack stopped at 02:27:27 UTC and the new backend and frontend
were healthy by 02:27:36 UTC; the edge was healthy by 02:27:48 UTC. Caddy
maintenance was disabled at 02:27:58 UTC, for an approximately 31-second
maintenance window. The release helper reported success. Checkout, protected
pin, and release record match the full SHA. Immutable release images:

| Image | Immutable image ID | Source revision |
| --- | --- | --- |
| Backend | `sha256:fe810a5566356bb24532efb404cc8944b9f9de411081aea2cb79dda2a87fc5dd` | `03781befac94ef1235fd5630e2f061abcd4fd9c8` |
| Frontend | `sha256:aa3eaf3803ceebe42ff1e6918943f21d71bf315758b7452905e7d3a09c41fcb7` | `03781befac94ef1235fd5630e2f061abcd4fd9c8` |
| Edge | `sha256:cf1bd22f2415bc99b785ece1df2c49d32985ac4ac42d84df335be17350593693` | Existing image retained |

Post-deployment verification passed: systemd active; all three containers
healthy; maintenance off; the approved state UUID remained mounted; and the
read-only verifier matched the pre-cutover data: 3 identities/workspaces, 19
project records, 43 research artifacts, one TeX/PDF pair, 10 terminal
historical job rows, and 46 accounting rows ($5.938237 recorded/reserved,
including 15 reserved or unknown outcomes). DNS, HTTPS/TLS, HTTP redirect,
private ports, SPA deep link, hosted API status, and Google sign-in readiness
passed. Anonymous `/api/health` returned the expected 401. Real Chrome loaded
the 26-item guest sample catalog, including Medical; About displayed
`Version 0.4.1 · Build 03781be`; no PDF/TeX assets were requested and no
browser page errors occurred. The first-visit invitation welcome overlay was
present, so no sample project was opened or copied. No paid inference or
authenticated member workflow was exercised.

## 2026-11-12 — SIGMA v0.4.0 production deployment complete

The approved source cutoff was
`dae6de2690fa47e79bd53fb98ace565ad5789210`. Release SHA
`02cd31299deb9581bf31de60aafcfe057012733a` is a merge commit directly over
that cutoff, with the v0.4.0 version/release-notes changes and a browser
acceptance fix for wrapped Q/A titles. No later development commits were
included and no Git tag was created. Exact SHA workflows passed: SIGMA
verification, Ruff lint/format, frontend build, and browser verification.

Preflight on existing VM `sigma-gce-01` confirmed it was running the previous
working release `7ee1b409a73702bb3451e477e7a33410b86a41c4`, with healthy
backend/frontend/edge services and persistent state mounted at
`/srv/sigma-state` from `/dev/sdb`, ext4 UUID
`28ef67cb-4da8-46e7-9a8b-dce0470153a5`. The local pre-deployment state backup
was made on the existing boot disk (UUID
`016a55ad-ee12-4ca2-ba46-31afd363950e`) at
`/var/backups/sigma-state-v040-pre-02cd31299deb9581-20261112T0007Z/state`.
It contains 148 files (44 MB); checksum/metadata dry-run comparison found no
differences, and the restore verifier passed before service restart. Backup
and schema flags reflected the verified backup and absence of a schema change.

The guarded deployment helper ran from 00:08:36 UTC to 00:10:43 UTC on
November 12, 2026, using the host-only release SSH identity and the exact
release SHA. It reported: “PASS: release ... started; container health,
service release and state mount verified.” `release_image.py verify` also
confirmed both production images were built from that SHA. Backend image is
`sha256:fdc1a232c78af6f8d11c74f4aba66d8c6d2f25ae97dac6d632573d14b858140c`,
frontend image is
`sha256:4db36792c38f77e0a94ec11363d5b46d58aac58b151248e9855fb928647ee789`,
and edge image remains
`sha256:cf1bd22f2415bc99b785ece1df2c49d32985ac4ac42d84df335be17350593693`.
The service is active, all three containers are healthy, the release checkout
is pinned to the exact SHA, the persistent mount is unchanged, and the
maintenance snippet is absent. The deployment helper retains the previous
working release for rollback.

Production acceptance passed: DNS A and private-port checks, HTTP-to-HTTPS
redirect, HTTPS certificate/root, SPA deep link, hosted API status, and
Google sign-in readiness (`enabled`, `ready`, `target=hosted`, mock auth off).
Unauthenticated `/api/health` returned the expected 401. Real Chrome verified
the guest welcome flow, 25 sample projects, opening sample research content,
and About `Version 0.4.0 · Build 02cd312`; no research or paper generation was
triggered. The post-deployment read-only state verifier passed all three
SQLite integrity checks, 3 identities/workspaces, 19 project records, 43
artifacts, one matching TeX/PDF paper pair, 10 terminal history rows, and 46
accounting rows ($5.938237 recorded/reserved; 15 reserved or unknown).
This matches the pre-cutover preservation baseline. No paid inference was run.

Authenticated access to existing member Sessions/Papers/Q&A and provider-backed
Source Material Resume were not exercised without using a real member session;
the backed-up and live preserved state passed aggregate integrity checks, and
Source Material recovery behavior passed exact-SHA automated tests. The live
two-real-account collaboration smoke test remains separately pending. These
acceptance limits do not block the deployment.

## Authorization record — SIGMA v0.1.5 / issue #337

| Authorization | Record | Scope |
| --- | --- | --- |
| Stage A release preparation | The operator approved Stage A; PR [#338](https://github.com/bkramerext/sigma/pull/338) was merged at `bc275cb214d1fbec0fd40334593d50d82263c07e`. | Prepare the v0.1.5 release candidate and its handoff. The release tag was not authorized by that approval. |
| Self-review and self-merge | The operator explicitly authorized the agent to self-review and merge its own PRs. PRs [#340](https://github.com/bkramerext/sigma/pull/340) and [#341](https://github.com/bkramerext/sigma/pull/341) were reviewed against their diffs and verification evidence, then merged at `f4ff07a1b1a5e82915990adee8dea9466702d5bd` and `aa23f4b393f4ef657471705f467f9beecbb0689a`. | Repository PR review and merge only. Each PR still requires a clean diff, exact-head CI success, and merge against the expected head SHA. |
| Stage B production release | After initially withholding cutover authorization, the operator directed “you need to deploy” and then explicitly confirmed “yes, i authorize.” | Authorizes proceeding with the v0.1.5 production release process, subject to the preservation, recovery, exact-SHA, health, and no-paid-provider constraints below. It does not make an unverified rollback assertion true. |

The release authorization does not approve unrelated infrastructure changes,
recurring backup configuration, IAM broadening, deletion of production data or
recovery points, or paid provider inference. It includes cleanup of temporary
VMs and clone disks created solely for the authorized restore drill, while
retaining the approved recovery snapshot. Keep the operator's constraints:
preserve identities, projects, research, papers, and spending records; do not
access the operator's local SIGMA server; do not coordinate directly with
other Codex workers.

The operator also directed that issues exposed by release work be fixed within
scope, and that work may be aborted when a failure becomes catastrophic or
disproportionate. Fix a bounded defect found during preflight or deployment,
verify the fix, and record the new exact SHA. If the next action risks data
loss, identity/accounting corruption, credential exposure, unbounded cost, or
requires an unreviewed destructive migration, stop writers when needed, preserve
the current disk and evidence, do not bypass a gate, and report the blocker and
smallest safe recovery path. Resume only after the owner reviews any new scope.

## Release controls

1. Select one full lowercase 40-character release commit SHA. Run CI on that
   exact SHA and record its successful result. Build from that SHA using
   `deploy/release_image.py`; verify both `linux/amd64` image revision labels
   and immutable image IDs. The release builder also passes the full commit as
   the frontend Docker build argument `SIGMA_BUILD_COMMIT`; Vite displays its
   seven-character prefix in About. Do not substitute a tag or a moving branch
   name. Verify the built frontend bundle contains the expected seven-character
   prefix before deployment.
2. Before stopping production, verify the actual host checkout, protected
   `SIGMA_RELEASE`, running image tags/labels, mounted state disk, service
   health, and the last recovery point. Record observed values and resolve
   disagreements from host state and timestamped release records.
3. Use a fresh application-consistent state-disk snapshot and verify it by
   restoring a clone on an isolated host with no public ingress and no
   production service account or credentials. Establish the recovery
   verifier's aggregate thresholds before the drill. Red records the selected
   maintenance window, required IAM, project quota/billing review, $25 maximum
   incremental cost, recovery owner, and temporary-resource cleanup plan before
   creating resources. A production deployment assignment authorizes these
   routine, bounded release steps without another human approval. Use no public
   ingress or production service account for recovery resources; retain the
   recovery snapshot. If billing, quota, IAM, or the $25 ceiling cannot be
   verified, stop and report the specific gate.
4. Run the documented host preflight with the explicit repository argument:
   `sudo /usr/local/libexec/sigma/gce_preflight.py --json --repository /opt/sigma/current`.
   Run the sandbox runtime check only as an approved exercise because it starts
   a sandbox execution and writes evidence.
5. Deploy only through the guarded GCE helper, with the exact selected SHA and
   required recovery/schema assertions. The guarded command's Boolean
   assertions are operator attestations, not compatibility tests. The current
   helper has no `--no-build` option: it checks out the selected SHA, loads that
   commit's deployment tooling, and builds both images from its Git archive
   before changing the production release pin or stopping the service. Do not
   pass an unsupported flag or replace the guarded helper. Verify
   service/container health, image IDs and labels, public HTTPS,
   authentication, and persistence without paid provider calls.
6. Record the actual cutover SHA, image IDs, downtime, health evidence, recovery
   point, and operator outcome in `OPERATION_RUNBOOK.md` and the committed PR
   handoff under `messages/`.

## Routine-release autonomy

An explicit assignment to deploy the current `main` authorizes the ordinary
steps in this runbook. Red owns the maintenance window, exact-SHA CI and image
checks, isolated restore drill, guarded deployment, smoke tests, temporary
recovery VM/disk cleanup, and release records. Do not pause for an additional
human approval when all gates pass. For each recovery drill, use the existing
READY snapshot where possible, retain it, and keep incremental GCP resource
costs at or below $25. Verify live billing, required quota, and least-privilege
access before creating temporary resources. If a gate fails, a resource would
exceed the ceiling, or a destructive/data-changing action is needed, keep
production untouched and report the blocker. This standing routine-release
authorization does not include unrelated infrastructure or IAM changes,
recurring backup setup, paid inference, or production data restoration.

## Schema 10 recovery rule

The exact v0.1.4 project parser accepts schemas 1–9 and rejects schema 10.
SIGMA v0.1.5 can write schema 10 when saving strategy provenance. No
older-binary compatibility bridge has been implemented or demonstrated.
Therefore:

- Before a schema 10 write, code rollback is allowed only after compatibility
  is demonstrated for the exact older binary and state.
- After a schema 10 write, do not restart v0.1.4 against the changed state.
  Stop writers, preserve the post-release disk and logs, and forward-fix on
  schema-10-capable code.
- If pre-release data recovery is necessary, treat it as a separate,
  explicitly authorized restore incident. Preserve the post-release disk,
  use the verified pre-release recovery point, and record the data-loss
  interval. A code rollback is not a data rollback.

## Current evidence

At the time of this record, production was observed on v0.1.4 at
`6fa626bdfc1f07cb873103dfed2323864d4fb280`. The existing snapshot was stale
and not restore-tested; the recurring backup timer was inactive. After the
operator authorized deployment, a fresh application-consistent snapshot
`sigma-state-v015-pre-20261030-0506` reached `READY` at
2026-10-29 22:06:32 PDT from source disk `sigma-state`. The service was stopped,
Compose writers were confirmed stopped, and the mounted disk was synced before
snapshot creation. SIGMA was restarted; systemd then reported no pending unit
reload, and the service was active with backend/frontend healthy and edge
running. The isolated restore drill and target-host image build remain
incomplete.

The v0.1.5 version-bump source commit is
`2026f1e5b167ec76289ba2335d369603e4f377ee`. For deployment, select the exact
post-release operational commit
`aa23f4b393f4ef657471705f467f9beecbb0689a`, which contains the v0.1.5 source
and rollback-preflight correction; its post-merge `verify` check succeeded
[in CI run 41006080748](https://github.com/bkramerext/sigma/actions/runs/41006080748/job/123901170598).
Build and label the target images from that full SHA. No `v0.1.5` tag has been
created.

The isolated restore check then completed on a clone of the snapshot, attached
READ_ONLY to a recovery VM with no public IP and no service account and mounted
`ro,nosuid,nodev,noexec,norecovery`. The offline verifier passed three SQLite
integrity checks, 3 identities/mappings, 12 projects, 30 research artifacts,
zero paper pairs, and 17 accounting call rows, including five reserved or
unknown outcomes. It also preserved ten terminal historical job rows across
two removed workspaces; no active jobs or accounting calls referenced those
workspaces. The verifier change for this history case is under review in
[PR #343](https://github.com/bkramerext/sigma/pull/343); exact-head CI and merge
must pass before the updated verifier becomes the maintained procedure. The
temporary VM and clone disk remain until evidence is recorded and cleanup is
verified. Preserve the snapshot.

The clone contained 12 saved project records: eleven at schema 8 and one at
schema 9, with no missing or invalid schema values. These versions are within
v0.1.4's supported 1–9 range and v0.1.5's 1–10 range. This confirms the
pre-cutover state is readable by either version; it does not establish that
v0.1.4 can read a later schema 10 write.

## 2026-10-30 About build SHA spot correction

PR [#344](https://github.com/bkramerext/sigma/pull/344) fixed frontend build
provenance by passing the full requested commit as `SIGMA_BUILD_COMMIT`; Vite
embeds its seven-character prefix. PR
[#345](https://github.com/bkramerext/sigma/pull/345) changed the guarded helper
to check out and validate candidate tooling before image construction. Both
PRs were self-reviewed under the operator's standing authorization and passed
exact-head CI. The final deployed merge commit is
`83c89f20e19ea87c4a3b4934942d0a78c2019973`.

Production deployment used the candidate helper extracted from that exact
commit because the previously installed helper did not yet include the
candidate-tooling ordering fix. The guarded command fetched and verified the
full SHA, checked out candidate tooling, passed host preflight, built both
images from the candidate archive, then stopped/restarted the service and
verified health. The active checkout and protected pin now match the deployed
SHA. Both release image labels/IDs verified; all three containers are healthy;
systemd is active with no pending unit reload; `/srv/sigma-state` is mounted.
Public root and bundle returned HTTP 200, and the bundle contains `83c89f2`.
The unauthenticated health API returned expected HTTP 401.

This was a build-metadata correction with no backend application-code or state
schema change. The existing READY snapshot
`sigma-state-v015-pre-20261030-0506` was retained; no new snapshot or restore
drill was done. No paid provider call or local SIGMA server request occurred.
The `v0.1.5` tag was not created.

## Authorization record — SIGMA v0.1.6 release

On 2026-10-30, the operator assigned Red ownership of release preparation,
local validation, release PR review and merge, GCP deployment, and production
smoke testing from the latest `main`. The operator explicitly authorized Red to
review and merge its own release PR. GitHub Actions is unavailable through
October 31 because of account billing/budget restrictions; the release gate for
this deployment is one clean `./sigma test` on the exact release candidate,
release-specific validation, and production deployment/smoke testing. Do not
modify Actions configuration or wait for Actions. Preserve production identity,
configuration, persistent projects, research, and accounting; avoid paid AI
calls, paper-quality work, Round 11, and unrelated product changes.

The release version is v0.1.6, following the deployed v0.1.5. Release source
must be the tested merged candidate SHA. The existing snapshot
`sigma-state-v015-pre-20261030-0506` predates the v0.1.5 deployment, so it is
not by itself a current recovery point for this release. The remaining release
record must include the fresh recovery point and restore evidence, exact image
labels/IDs, deployment result, and smoke-test outcome. No v0.1.6 tag is
authorized by this record.

## v0.2.1 production deployment outcome — 2026-11-06

Issue [#588](https://github.com/bkramerext/sigma/issues/588) was completed for
the exact approved v0.2.1 commit
`5435e14eeea159ab207ad50016577b9a9542ae59`. Its Nov 6 scope decision was
observed: PR #639, PR #641, issue #643, and new Research Ethos work are not in
the release. Exact-SHA Ruff, SIGMA verification, browser CI, and local
`./sigma test` passed.

The fresh application-consistent snapshot
`sigma-state-v021-pre-20261107-0658` reached READY (436,288 stored bytes) and
remains retained. An isolated no-public-IP, no-service-account VM mounted its
clone read-only using `ro,noload,nosuid,nodev,noexec,norecovery`. Restore
verification passed three SQLite integrity checks; three identities and
workspace mappings; 17 projects; 42 artifacts; one validated TeX/PDF pair; ten
terminal history rows; and 46 accounting rows, including 15 reserved or
unknown outcomes ($5.938237 recorded/reserved). The verifier recognizes and
checks the integrity seal of the known hidden publication compilation cache;
actual paper records still receive strict identity, TeX, and PDF hash/size
checks. The temporary VM and clone disk were removed and confirmed absent.

The existing guarded helper was run against the approved SHA with
`--backup-verified --schema-compatible` and built both images; no `--no-build`
was used. Backend image ID:
`sha256:1ab6ae4c60f8c320bb69c1cc0135a60b994084befa7dc0c440701a8fa2cd3a88`;
frontend image ID:
`sha256:4615bc091f737620956a5da1bedc3f96ced3a38c4d155e513a126b670f1f09e5`.
The release record, host checkout, image tags, and source labels match the
approved SHA. Systemd and all three containers are healthy; the state disk UUID
and mount options match the runbook; maintenance is off. The cutover window
was approximately 20 seconds (07:08:49–07:09:09 UTC).

Public HTTPS returned 200, hosted cloud-auth status returned 200/ready, and
anonymous `/api/health` returned the expected 401. Headless Chrome About showed
`Version 0.2.1 · Build 5435e14` with no page errors or write requests. No paid
provider inference was run. Authenticated login, project import/export, actual
email delivery, saved-paper viewing, and research execution were not exercised.
The one-off recovery snapshot is retained; the recurring backup timer remains
absent. See the [operations runbook](OPERATION_RUNBOOK.md#sigma-v021-deployment-outcome-2026-11-06-pdt--2026-11-07-utc)
for detailed evidence, access-path friction, and rollback limitations. Recovery
resources remained within the documented $25 incremental ceiling; exact billed
spend was not independently queried.

## v0.2.0 production deployment outcome — 2026-11-04

The operator authorized Red in this conversation to remedy release blockers,
deploy SIGMA v0.2.0 from approved `main`, and continue through production
verification. The deployed target is
`9d938907ffd02fb89c9d10545e8df61484310cbd`. Exact merged-SHA CI passed:
[SIGMA tests](https://github.com/bkramerext/sigma/actions/runs/41977490940),
[browser acceptance](https://github.com/bkramerext/sigma/actions/runs/41977490915),
and [Ruff](https://github.com/bkramerext/sigma/actions/runs/41977490887).

Before cutover, the application-consistent recovery point
`sigma-state-v020-pre-20261104-1736` was created from `sigma-state` and reached
READY. An isolated read-only clone restore passed three SQLite integrity
checks, verified 3 identities/workspaces, 14 projects, 33 artifacts, terminal
job history and 19 accounting rows, and preserved six reserved/unknown
outcomes. The snapshot remains retained; the temporary VM and clone disk were
removed and verified absent. No IAM grant was made.

Red deployed using the documented guarded helper and the required verified
backup/schema flags. The release record, protected release pin, checkout,
running container labels and image IDs match the target. The systemd service
and all three containers are healthy, the persistent state disk is mounted,
maintenance is off, and the public HTTPS root returns HTTP 200. About reports
`Version 0.2.0 · Build 9d93890` in production Chrome. See the detailed
[operations outcome](OPERATION_RUNBOOK.md#sigma-v020-deployment-outcome-2026-11-04-pdt).

**Deployment status: live and healthy; full production smoke acceptance is
incomplete.** The available browser was unauthenticated. Login redirect to
Google was observed without submitting credentials, and anonymous sample
research/history display succeeded without initiating research. Positive
authenticated login, project import/export, actual email delivery, bounded
research execution, and saved-paper viewing remain unverified. No research or
provider call was made. Do not report full smoke acceptance as passed.

The release runbook correction in PR #549 removes the unsupported
`--no-build` instruction: the guarded helper has no such flag and builds from
the exact requested SHA before service stop/pin. This correction is included in
the deployed target. PR #548 prepared the v0.2.0 version/build metadata.

## Authorization record — SIGMA v0.1.7 regular production deployment

On 2026-10-30, the operator authorized Red to deploy the latest merged `main`,
including the domain-authorization fix in PR #389 and the maintenance-page
implementation in PR #385. PR #385 merged at
`31ba6c4aba1ed59d2d7e092f589b882d7f134b30`; its exact-head CI passed, and CI on
the merge commit passed in [run 41176581580](https://github.com/bkramerext/sigma/actions/runs/41176581580)
before preparing the v0.1.7 candidate. The product version must be bumped to
v0.1.7 in the Python project, uv lock, frontend
package, and npm lock. Red may review and merge the version-bump PR after its
required CI succeeds. Deploy from the tested merged `main` SHA. No separate
release tag is part of this deployment.

The operator authorized the routine deployment, maintenance cutover, isolated
restore drill, and temporary-resource cleanup without further human approval.
Red owns the recovery and maintenance windows. Verify live billing, quota, and
least-privilege access; cap incremental recovery-drill resources at $25; retain
the READY snapshot and remove only the temporary recovery VM and clone disk.
Preserve identities, projects, research history, papers and accounting. Do not
make unrelated infrastructure/IAM changes, enable recurring backups, or make
paid provider calls. Keep production untouched if a required recovery, exact-SHA
CI, host-preflight, or smoke-test gate fails.

## v0.1.7 pre-deployment restore drill — 2026-10-30

Snapshot `sigma-state-v016-pre-20261030-1122` was READY from source disk
`sigma-state` (created 2026-10-30 11:22:22 PDT). The production host was on
`0e51d20341ea5656f971e075b466694393e25d97` when inspected. A temporary
`e2-standard-2` recovery VM had no external IP and no service account. Its
30 GB clone disk `sigma-state-restore-red-20261030`, filesystem UUID
`28ef67cb-4da8-46e7-9a8b-dce0470153a5`, was attached read-only and mounted with
`ro,nosuid,nodev,noexec,norecovery`.

The offline verifier from the candidate checkout passed with the prior verified
aggregate thresholds:

```sh
sudo python3 /tmp/verify-state-restore.py /mnt/sigma-restore \
  --min-workspaces 3 --min-projects 12 --min-artifacts 30 --min-papers 0
```

Observed: three SQLite integrity checks passed; 3 identities/workspaces map to
3 distinct directories; 12 projects; 30 research artifacts; zero saved paper
pairs; 10 terminal historical job rows across two unmapped workspaces; and 17
accounting call rows with five reserved or unknown outcomes preserved. The
verifier returned `PASS: all restore checks completed read-only`. The recovery
snapshot remains retained. Temporary VM/disk cleanup and removal of temporary
SSH metadata completed 2026-10-30 23:30 PDT. The recovery VM and clone disk are
absent; only the production VM and its two disks remain. The pre-existing
project SSH key entry was preserved and the temporary `ubuntu` mapping removed.
The SSH troubleshooting command briefly enabled
`networkmanagement.googleapis.com`; it was disabled immediately and verified
disabled. This deviation made no persistent API or SSH-access change.

The active host Caddy is version 2.6.2. Candidate validation passed after using
the version-compatible unqualified `handle_errors` form. Before host setup, the
empty import glob warned that it had no matching files; the maintenance
configuration was subsequently installed and revalidated before reload. The
final `off` state intentionally leaves the glob empty and Caddy logs that benign
warning during validation.

## v0.1.7 production deployment outcome — 2026-10-30

The tested version-bump PR [#390](https://github.com/bkramerext/sigma/pull/390)
was reviewed and merged after all exact-head workflows passed. The merge commit
`802e9b6b7da5829868070f760e17280cd8a927f2` is the deployed full `main` SHA;
its post-merge `SIGMA verification` passed in [run 41177482484](https://github.com/bkramerext/sigma/actions/runs/41177482484). It includes domain-authorization
PR #389 (merge `e3047b83c0f95c8f1f06cd4a5c66ca55a194745e`) and maintenance PR
#385 (merge `31ba6c4aba1ed59d2d7e092f589b882d7f134b30`). `./sigma test` passed
on the exact candidate; the optional graph-present scenario skipped because its
Python sandbox image was unavailable. No release tag was created.

Immediately before cutover, host checkout and protected `SIGMA_RELEASE` both
matched `0e51d20341ea5656f971e075b466694393e25d97`, the three containers were
healthy, all 23 host preflight checks passed, and the persistent state disk was
mounted at `/srv/sigma-state` from UUID
`28ef67cb-4da8-46e7-9a8b-dce0470153a5`. The recovery snapshot
`sigma-state-v016-pre-20261030-1122` remained `READY` and its isolated
read-only restore drill had passed. The research database had 40 jobs: 2
paused and 38 terminal, with zero queued/running/stopping jobs.

The target helper was extracted from the exact merged SHA (helper SHA-256
`cb8b05579ef1e494143f221130624964356e6d4565654daa6e4bd7f2b8cebf17`). It
passed host preflight, built both Linux/amd64 images from the target commit's
Git archive, enabled maintenance, stopped and restarted `sigma.service`,
verified healthy containers and the state mount, then disabled maintenance.
The helper reported success. The release record at
`/var/lib/sigma/releases/802e9b6b7da5829868070f760e17280cd8a927f2.json` records
backend image ID
`sha256:d97c4ff5092fb6fedb74d5e6842ae95ddb755fa063958ab24468d1643da20223` and
frontend image ID
`sha256:852158bc89470ea2a486f224935ad51b799649b64e9b9082d8fd1329366c682d`;
source labels and running image IDs match the deployed SHA. All backend,
frontend, and edge containers were healthy after cutover.

Host maintenance setup completed before deployment. Files from the merged SHA
were installed at `/var/www/sigma-maintenance/`; the root-owned import directory
is `/etc/caddy/sigma-maintenance`; and the root-owned mode-0755 switch is
`/usr/local/libexec/sigma/maintenance-switch.py`. Caddy 2.6.2 validated the
version-compatible unqualified `handle_errors` config and reloaded while normal
traffic continued. The original one-site Caddyfile is backed up at
`/etc/caddy/Caddyfile.pre-sigma-v017-20261031`.

An external HTTPS monitor first observed maintenance HTTP 503 at
2026-10-31 06:46:53 UTC and last observed it at 06:47:34 UTC; the first normal
HTTP 200 followed at 06:47:36 UTC. During the 503 window the page included
`Cache-Control: no-store, max-age=0`; the maintenance image endpoint returned
HTTP 200 with `image/png` and matched committed asset SHA-256
`6d7034dcb1d372c43b2a572a5b8c44e3ab68bd84ac3f2a965d3546864a0bf54e`. After
cutover, the root returned 200 without maintenance content; the image route did
not return the maintenance PNG. The public endpoint verifier passed DNS, closed
private ports, HTTP-to-HTTPS redirect, TLS/root, SPA deep link, and hosted API.
Hosted auth status returned HTTP 200/ready; an unauthenticated member endpoint
returned HTTP 401. Headless Chrome rendered the SIGMA application. The served
frontend bundle contains version `0.1.7` and build prefix `802e9b6`.

Post-cutover checkout and protected release pin match the deployed SHA;
`sigma.service` and Caddy are active with no pending systemd unit reload; all
three containers are healthy; the state disk remains mounted; and maintenance is
off. Production availability recovered immediately after the measured
maintenance window. No paid provider calls or local SIGMA server requests
occurred. The release snapshot is now pre-v0.1.7, not a post-deployment
recovery point; take and restore-verify a fresh point before the next release.
The recurring backup timer remains absent. Exact GCP-billed recovery-drill
spend was not independently queried.

Schema review found the v0.1.7 database additions use defaulted columns
(`notification_error`, `job_kind`); old inserts specify their columns, and
existing job rows receive `job_kind='research'`. The auth migration also removes
inactive email authorization tombstones as part of the domain-authorization fix.
The `--schema-compatible` guard was supplied based on this source review,
pre-cutover zero-active-job check, and preserved backup; it was not an
end-to-end rehearsal of the exact v0.1.6 binary against the migrated live
database. Therefore do not treat future code rollback as certified: if a later
incident needs rollback, preserve the state and logs and first demonstrate exact
old-binary compatibility or use the separately authorized restore process. The
normal deployment completed without triggering rollback.

Issue [#383](https://github.com/bkramerext/sigma/issues/383) was auto-closed
by the PR #385 merge before production verification. Red reopened it after
discovering that ordering and closed it at 2026-10-31 06:50:23 UTC, after
successful production verification. During recovery-host troubleshooting,
`gcloud compute ssh --troubleshoot` briefly enabled
`networkmanagement.googleapis.com`; it was immediately disabled and verified
off. Temporary project SSH metadata was removed while preserving the existing
admin key entry. No persistent API, IAM, SSH, or network change remains.


## Production backend watchdog, retained logs, and recovery

On the GCE host, after deploying the release checkout, run `sudo bash /opt/sigma/current/deploy/install-resilience.sh` once (or rerun `install-host-monitor.sh` to refresh all timer units). Inspect `systemctl status sigma-backend-watchdog.timer sigma-log-retention.timer` and `journalctl -u sigma-backend-watchdog.service`.

The watchdog checks every minute; Docker's `restart: unless-stopped` covers exited backend processes and the watchdog handles running-but-unhealthy containers. It refuses repair during an inactive SIGMA service/deploy or unmounted state disk. It only restarts the backend container, not the project state, and requires exactly one Compose backend container.

Backend INFO logs and RSS/cgroup memory usage are written under `/srv/sigma-state/auth/operational-logs/backend.log` on the dedicated persistent disk (container path `/var/lib/sigma-auth/operational-logs/backend.log`). Memory samples also appear in the backend container's standard logs (`docker logs` / Compose backend logs). Samples default to 30 seconds and start immediately at backend launch. The memory-pressure guard separately checks every five seconds. If the durable file cannot be opened, an error is emitted to the console while memory telemetry and the guard continue running. The cgroup used/limit and percentage are the primary OOM pressure indicator; RSS alone underreports child processes and filesystem cache. The host watchdog writes dated files in the same directory. These logs are sensitive operational data; do not make the directory public or include it in web exports. `sigma-log-retention.timer` runs every 12 hours and removes only retired backend and watchdog log files older than seven days; the active `backend.log` is never deleted. Confirm retention and free disk periodically.

The backend memory-pressure circuit breaker samples container cgroup memory every 5 seconds (while periodic INFO samples remain at 30-second intervals). At >=85% of the cgroup limit or <=512 MiB remaining it stops current research, papers, scoring, ELI5, Q/A, proposals and other tracked AI work, and refuses new inference admission. Pressure clears only after usage drops to <=75% so work does not automatically resume while memory is unstable. It sends an URGENT mail via SIGMA's existing configured transport to the verified active administrator roster; a durable on-disk marker suppresses duplicate alerts for 15 minutes across restarts. Failed mail delivery is logged. Check `memory.critical`, `memory.stop_active`, `memory.admin_alert_sent` / `memory.admin_alert_failed` and inspect project progress before re-admission. Cancellation is best-effort for subprocesses already running outside the Python event loop; monitor cgroup pressure and the watchdog for eventual recovery.

After an unexpected backend restart, in-progress research is recovered via its persisted session/ledger locks and interrupted-state logic. Paper generation is **not** auto-replayed (provider attempts can already be billed); progress reports an interruption and user can Continue from saved checkpoints when preflight permits. Some one-shot runs with no saved draft require explicit restart rather than an automatic repeat. Never reset workspaces or ledgers to fix an OOM.


### Critical memory safety circuit breaker

The backend samples cgroup memory every five seconds for protection (and logs periodic telemetry every 30 seconds) and refuses new research/paper jobs above **85%** of container memory, with **512 MiB or less** cgroup headroom, or when the host has **768 MiB or less** memory available. It asynchronously cancels active research sessions and paper generation, retaining checkpoints and uncertain provider reservations. Paper work reports a recoverable failure; research is paused with a memory-pressure reason. Admission resumes when cgroup usage falls below 75% and host memory availability has recovered above 1.25 GiB (hysteresis). One urgent email per pressure episode (at most once every 15 minutes) is sent to the configured `SIGMA_CLOUD_ADMIN_CONTACT_EMAIL` via the existing mail transport. Check mail configuration and inspect logs for `memory.admin_alert_sent` or `memory.admin_alert_failed`. The guard cannot prevent a sudden allocation spike between samples or a host-level OOM; restart and checkpoint recovery remain necessary.
