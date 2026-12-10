# Multi-provider inference migration inventory and acceptance plan

**Lane D, #1336 / parent #1332.** Source baseline: main
`2739e394ba7300741cfe6d227a15ed6884b1489f` (Dec 10, 2026).
Status: inspected named source seams and froze baseline fixture identities;
acceptance oracle self-tested. This is not an assertion of production Gemini
behavior, completed migration, or passing baseline CI.

## Production call sites and ownership

Line anchors below refer to the pinned baseline. Follow actual caller chains,
not file names alone. B1 = #1337, B2 = #1338, B3 = #1339, B4 = #1340.
A1/A2/A3 = #1333/#1334/#1335. C = #1341. Shared interface changes require
Coordinator arbitration. D owns acceptance fixtures, not production code.

| ID | Actual source seam at baseline | Invariant / migration owner |
|---|---|---|
| I01 | agentic.py:276 `_invoke`, 414 `agentic_events`; native Responses request, Candidate/Review schema; personal-worker interception | B2; candidate/review ordering, bounded calls, validated receipt and schema hashes |
| I02 | proposals.py:969 `generate_proposal`, 1054 strict schema, 1091 personal worker, 1121 endpoint; proposal and strategy suggestion | B2; exact project snapshot, selected identity, no implicit funding fallback |
| I03 | proposals.py:211 `begin_inference`, 289 `mark_inference_dispatched`, 305 `record_inference_candidate`, 330 `fail_inference`, 441 `commit_inference_candidate` | B2; inferred strategy idempotence, cancellation, ambiguous response and write-ahead ledger |
| I04 | research_sessions.py:5197 `_role_request_payload`, 11151 `_call_provider`, 11784 `_call`, 17280 `_portfolio_role_call`, 19214 recovery | B2/B1; both legacy and portfolio Investigator/Skeptic paths, concurrency, pair order, evidence/context lineage |
| I05 | research_sessions.py:4652 `_research_schema`, 4259 `_usage`, 4281 `_estimate_cost`, 4359 `_provider_failure_fields` | B2/B4; strict schema translation, normalized usage, accurate failure channel, pricing by actual provider/model |
| I06 | research_sessions.py:21070 `_portfolio_supervisor_call`; chat.py:239 `ReservedSupervisorWire`, 269+ `respond`; session_supervisor.py:937 `parse_assessment` | B2; optional Supervisor, process-only constraints, exact reserved wire and no unbudgeted retry |
| I07 | research_sessions.py:22965 `_ensure_reference_compilation`, 23315 request digest; research_reference_compiler.py; research_reference_content.py | B2; reference compiler is an auxiliary inference path, preserve accepted source evidence and independent spend |
| I08 | research_curation_transport.py:36 `liability`, 60 `same_binding`, 80 `dispatch`; research_curation_service/port/requests/funding, research_sessions.py:17383 `validate_curation_wire` | B2/B4; auxiliary request identity, caps, known rejection vs unknown spend, no fallback from Personal |
| I09 | chat.py:269+ `respond`, 139 `_response_text`, 477 direct endpoint; chat_supervisor.py | B2; manual/chat supervisor, streaming and transcript, selected account and model |
| I10 | papers.py:11826 `_provider`, 12229 `_provider_structured`, 12914 `_generate_long_draft`, 13032 `call_with_safe_retry` | B3/B1; review/extract/plan/write/validate across short/long paths, structured outputs, safe checkpoints |
| I11 | papers.py:15203 `_proofread_tex`, 15356 single pass, 15958 `_revise_paper_manuscript`, 16511 `_generate_impl`; paper_editorial_revision.py:1034 `revise` | B3; Local/Document revision, proofread, skip, cancellation, restart, accepted manuscript identity |
| I12 | paper_scores.py:788 `score_paper`, 956 structured call; attempt persistence at 651–722; paper_eli5.py:158 `explain`, 185 structured call | B3; scoring exact saved PDF and ELI5 separate action, cached accepted score, no duplicate ambiguous scoring |
| I13 | research_qa.py:1255 `_answer_locked`, 1360 papers._provider_structured; 1272 question hash, 1299 snapshot hash | B2/B3 contract; Q&A answer and archive remain evidence-bound and independently authorized |
| I14 | standalone_paper_score.py:65 `score_file`, 75 structured call; standalone_paper_revision.py:307 `revise_file`; prose_experiment.py:880 `experiment`, 1040 structured call | B3; standalone CLI/research tooling cannot be missed; explicit fixture execution only |
| I15 | plan_stream.py:95 `ChatGPTProviderRejection`, 475 delta, 482+ terminal events, 524 failed, 536 incomplete | B1; preserve distinction between valid terminal result, HTTP rejection, in-stream failure, partial text, EOF and invalid schema |
| I16 | model_dispatch.py:21 `private_response_if_selected`; personal_inference.py:99 `_request`, 200 `respond` | B1/A1; Personal worker is credential-free dispatch, not provider protocol abstraction. No fallback on worker failure |
| I17 | openai_connection.py:28 `provider_endpoint`, 192 `_check`, 301 `auth_context`, 441 `sponsored_auth_context`, 491 `connection`, 696 `models`; model_catalog.py:39–60 | B4/A1; distinguish persisted model validity from current reviewed catalog; discover capabilities per binding, no costly probes |
| I18 | cloud_auth.py:918 model access, 939 selection, 1071 revalidate admission, 1092 selector, 1387 middleware, 2342 callback; cloud_workspaces / cloud_personal / cloud_sponsor | A2/B4; SIGMA sign-in independent of inference; principal/project scope, identity isolation, no new shared billing |
| I19 | cloud_research.py:989 `ProviderAttempt`, 997 request input bytes, 1014 start, 1032 settle, 1070 finish, 1590 reserve, 1705 settle_call, 1807 unknown, 1821 not dispatched, 1841 provider rejected | B4; reservation prior to dispatch, release only proven unspent; retain unknown charge; immutable actual provider attribution |
| I20 | research_budget.py:294 reserve, 387 settle, 505 cancel-before, 513 unknown, 526 rejected; rq_bounded_admission.py:617 exact reservation gate | B2/B4; hard limits, exact body hash, output cap, no undocumented alternative funding |
| I21 | research_sessions.py:8149 live model selection, 8289 transport change, 8410 rebind; papers.py:207–265 model scope, 7340 resume choice, 7355 checkpoint rebind | B2/B3/B4; selected/default provider vs admitted attempt, explicit safe changes only at real boundaries |
| I22 | project_bundle.py:278 normalized import, 289 imported papers, 342 independent import, 490 restore, 837 import_bundle; continuations.py:42 digest, 239 compact, 286 expand | B2/B3/B4; keep historical schema and artifacts, portable semantic context, never export credentials or native opaque tokens across scope |
| I23 | api.py:344 `require_cloud_inference_binding`, 999 Q&A, 1467 score, 1489 ELI5, 1593 generate, 2411 start, 2476 control, 3087/3100/3213/3284 strategy, 3866 chat, 3918 chat supervisor | B2/B3/B4; actual API routes plus CLI and browser entry points must converge; no authorization bypass |
| I24 | frontend/src/ai-connection.tsx, model-display.ts, main.tsx; persisted project/session/paper model controls and connection selection | A3/B4/C; provider menu, explicit preference, availability, four entries, account/project confirmation, model/effort compatibility |

| I25 | rq_live_calibration.py:872 `run_unaided_slot`, 908 reservation, 915 wire hash, 925 credential check, 936 direct OpenAI HTTP, 1066 paired path, 1145 start_session, 1382 persisted request hash verification | B1/B2/B4; explicit bounded evaluation runner, no implicit general-provider support or funding fallback; preserve native exact wire and sealed receipt verification |
| I26 | rq_historical_runner.py:215 `run_historical_calibration` delegates to rq_live_calibration; rq_matched_workflow.py:339, rq_live_review.py, score_packet_experiment.py, supervisor_evaluation.py, t39_evaluation.py | C/B2; experiment/comparator/review tooling; distinguish offline scoring/packet construction from explicitly live execution |
| I27 | chatgpt_auth.py:25 OpenAI resource, 709 disconnect; cloud_personal.py:10 `auth_context`; personal_browser.py, personal_browser_proxy.py:203 private socket connect | A1/B1/B4; existing provider authorization and private worker isolation, not the general Google SIGMA identity; retain scoped transport and disconnect semantics |
| I28 | cli.py:194 `main`, research_batch.py:367 `run`; research_literature.py:351 `delivery` | B2/B3/C; CLI/batch and evidence-delivery entrypoints; inspect delegated execution rather than treating metadata lookup as an LLM call |

| I29 | text_conversion.py:229 convert_text, 258 _convert_text, 419 auth_context, 486 Personal worker, 508 direct Responses; api.py:3343 text_conversion_view | B2/B4; format conversion across project/research blocks, Q&A and transcript, source digest recheck, independent funding, bounded JSON/SSE and accepted conversion provenance |
| I30 | paper_preview_markdown.py:40 format_paper_preview, 55 papers._provider_structured; api.py:1517 | B3; separate preview conversion, exact paper binding and funding |
| I31 | auth-poc/model_gateway.py:221 response, 252 direct Responses, verifies RPC key, expected account binding and model; auth-poc-container.yml and deploy/personal-shared.compose.yaml | A1/B1; despite directory name, actual isolated Personal worker gateway, preserve upstream native transport and secret boundary; no migration to main-process credentials |
| I32 | research_sessions.py:23454 separate direct HTTP in reference compiler, streaming cap and Retry-After validation; same path also intercepts private dispatch | B2/B1; do not assume role transport migration covers compiler; preserve explicit bounded funding, error handling and frozen reference fallback |
| I33 | projects.py:139 settings, 556 strategy provenance, 893 validate_pair, 1588 save settings; project_collaboration.py:1443 model_settings, 1512 save_settings; recents.py:440,539–568; global_research_settings.py:55,110,134 | B4/A3; persisted old model/effort, per-user collaborative selections, paper/session activity projections, strategy provenance; import without forcing removed-model validation |
| I34 | prose_campaign.py:563 structured paper call, 742 campaign; prose_transfer.py:222 campaign, 242 auth_context, 295/322 runner.call; campaign variants | B3/C; explicitly invoked research/evaluation tools reuse paper transport; preserve frozen experiment provenance and do not treat as interactive product routing |
| I35 | deployment_health.py:26 sponsored_auth_context; context_optimization/tokenization.py, diagnostics.py; research_metrics.py and session_observability.py | B4/B2; deployment health and model-specific token estimates are not generation; preserve provider-specific measurement and capability/funding readiness |
| I36 | frontend/src/GlobalModelPill.tsx, GlobalSettingsDialog.tsx, LeanExplorerPage.tsx, model-display.ts, main.tsx; lean_explorer_dossiers.py and python_sandbox.py | A3/B4/C; all displayed and persisted effort/model references including Lean and computation context, not necessarily additional generation paths |

### Executed repository-wide identifier sweep

Artifact [16434060798](https://github.com/bkramerext/sigma/actions/runs/48605127356/artifacts/16434060798)
from tested merge `83840c79ac931d582c8586be4f8916594ebe1e77`:
2,871 matching identifier occurrences in 243 tracked files.
Top-level classification: 82 src, 111 tests, 32 browser checks,
6 frontend, 5 auth-poc, 3 sandbox-poc, 2 workflows, 1 docs,
1 scripts. The 82 src matches include direct/delegated dispatch,
pricing/schema/context/ledger, history/settings, evaluation and
non-inference evidence/presentation. The auth-poc gateway is actual
worker dispatch; the four auth-poc test files and sandbox-poc
checks are fixtures/probes, not a new general product adapter.
All matched literal OpenAI endpoint-bearing production files:
agentic, chat, chatgpt_auth (authorization/resource), openai_connection
(endpoint resolution), papers (two sites), research_curation_transport,
research_sessions (two sites), rq_live_calibration, text_conversion,
and auth-poc/model_gateway. Other endpoint matches are fixture,
UI/help text or the scan's own regex. This scan is exact for the
tracked patterns and file types, not a proof against dynamically
constructed or differently named SDK calls.

Remaining cross-cutting classification: all matched prose_campaign
variants are research/evaluation harnesses and recorded-model
references, not independent transport implementations; verify
their delegated runner path on migration. RQ architecture, campaign,
history, matched-run and evaluation helpers retain sealed admission
and experimental comparator contracts. research_advancement,
research_continuity, research_verification_observations,
project_diagnostic_bundle and context_optimization diagnostics
retain exact historical request identities; project_bundle,
project_collaboration, recents, projects and global settings retain
saved selection/provenance. tests/browser_checks and other fixtures
must be retained as regression evidence, not migrated as production
dispatch. Further exact per-consumer runtime coverage and broader
SDK/dynamic endpoint audit remain necessary.

On a checkout, start with:

```sh
rg -n 'api\.openai\.com|backend-api|provider_endpoint\(|private_response_if_selected|_provider_structured|_call_provider|response\.completed|previous_response_id|json_schema|request_body_sha256|input_tokens_details' src frontend scripts tests browser_checks
rg -n 'model_catalog|auth_context\(|cloud_credential\(|sponsored_auth_context\(|reserve_call\(|settle_call\(|reserve_before_dispatch\(' src frontend scripts
```

Classify every result as production dispatch, delegated consumer, wire
parser, accounting/admission, persistence, discovery, or fixture/tool;
record the exact migrated owner and test. A search is a discovery aid,
not proof of completeness. In particular auth, email, source-fetching,
computational tools and unrelated HTTP are not automatically inference.

## Wire identity, budget and replay must remain distinct

- `research_sessions._serialized_role_request` (5427) is compact JSON
  UTF-8 with ensure_ascii=False and separators comma/colon. Its
  optimization audit binds reserved_request_sha256, request_body_sha256,
  baseline_request_sha256 and final byte count; dispatch rechecks
  canonical semantic equivalence and secret guards (5684–5735).
- `rq_bounded_admission.validate_wire_reservation` checks one reserved
  call_id, matching purpose, exact len(wire), exact SHA-256 of wire,
  strict output cap and no blocked/integrity state. Moving serialization
  inside Pydantic AI must not move dispatch before durable admission.
  Either intercept prepared actual bytes or explicitly preserve the
  existing guarded transport. A semantic hash is not a wire hash.
- `chat.ReservedSupervisorWire.from_payload` binds the actual HTTPX JSON
  request body SHA-256, byte length and output cap. The strict path
  requires local API-key transport and rejects other modes. Do not
  silently apply that old restriction to all future provider paths or
  silently weaken it for old frozen sessions.
- `tests/provider_replay.request_digest` rejects non-POST/non-OpenAI
  endpoints and hashes actual request.content. StrictReplay uses
  per-lane offsets, exact hash equality and full tape consumption.
  Preserve this OpenAI-specific oracle; do not make it permissive to
  pass Gemini. Introduce separate provider-specific wire fixtures and
  an independent normalized observation oracle.
- `cloud_research.start_provider_attempt` reserves input bytes from
  billable OpenAI fields and output bound; `finish_provider_attempt`
  retains unknown holds when dispatched but unsettled. This estimate
  is protocol-specific, not an appropriate Gemini estimate by default.
  Normalize usage after actual provider response, retain missing usage
  as unknown; never infer free execution from invalid output.
- Native continuation (if present) is a provider/connection/project
  scoped opaque object; semantic evidence is the transferable artifact.
  Hash only appropriate durable data, never publish credential hashes,
  raw prompt captures or private response bodies.

## Frozen representative OpenAI fixture inventory

The following are exact Git **blob IDs** at the pinned baseline, not
request hashes and not newly executed results. Preserve them as an
independently retrievable baseline even if migrated test files later
change. The replay suite captures synthetic exact runtime wire hashes
and consumes its tape; no real customer data or live service needed.

| Path | Baseline blob |
|---|---|
| tests/provider_replay.py | 8b7f2d13f0009b5f7af38f7bec080d1a8f5df378 |
| tests/provider_replay_recovery.py | e8bc220c4001cbef10613eb5df123a0626660818 |
| tests/test_provider_schema_contract.py | e97c159ac0f15e69cabbd5635387f0abe3602981 |
| tests/test_research_curation_transport.py | fdfeb38a9387a1a8d5c6e354680c618869d3ccec |
| tests/cloud_research.py | 978de8237b88912a12a0bdbba7e8487b6283afdf |
| tests/project_bundle.py | 1410ce07c90d647b006393381c23099454569dec |
| tests/paper_scores.py | 9506a525a99f8db3edef9e4197659e845fcef3da |
| tests/test_paper_recovery_authorization.py | b3fa2c57fff8a7f9bca94b2d2255663352b5c804 |

Run in a clean isolated baseline checkout, installed locked environment,
temporary state and credentials, with no live network/provider calls:

```sh
uv run --locked --no-sync python tests/provider_replay.py --transport-only
uv run --locked --no-sync python tests/provider_replay.py
uv run --locked --no-sync python tests/provider_replay_recovery.py
uv run --locked --no-sync python tests/test_provider_schema_contract.py
uv run --locked --no-sync python tests/test_research_curation_transport.py
uv run --locked --no-sync python tests/cloud_research.py
uv run --locked --no-sync python tests/project_bundle.py
uv run --locked --no-sync python tests/paper_scores.py
uv run --locked --no-sync python tests/test_paper_recovery_authorization.py
```

Before wider execution, verify each fixture's environment setup and
ensure no accidental real funding connection. Record baseline and
candidate SHAs, actual test commands, exit codes, exact synthetic
wire digests or equivalent durable replay evidence, and comparison.
Existing verify.yml runs provider_replay.py and curation transport.
Coordinator authorized registration in message 20261210092502. Initial
Part 5 registration successfully generated evidence, but modifying
verify.yml violated the pinned CI dispatch digest. Message
20261210094002 authorized a separate workflow instead. Restore
verify.yml byte-for-byte (blob d98a110d588d2ebc8599c28415f34e40c592a631)
and retain all existing checks. The isolated inference-migration.yml
workflow runs the unchanged strict replay main through a thin evidence
wrapper capturing only validated synthetic request digests, response
status and content type; source identifier sweep and oracle self-test
are separate steps. Replay, process recovery, schema and curation
checks run in an isolated network namespace with a sanitized environment.
The artifact contains no raw prompts or responses. Generated digest
values may vary across fresh runs because fixture IDs and clocks vary;
strict replay equivalence is within each recorded run, not fabricated
byte equality across different runs.

## Provider-neutral observation harness

`tests/inference_acceptance_harness.py --self-test` checks the
test oracle. Its 15 scenarios are frozen synthetic labels, not
a production data model or upstream catalog. For integration,
drive actual product entrypoints with deterministic mock providers
and independently capture each request at the transport boundary,
read durable admission/attempt ledgers and accepted output state,
then project to the harness's simple fixture rows. The projection
must not consult expected results or fabricate outcomes. Count all
dispatches including retries and restarts, not only successful ones.
Run `python tests/inference_acceptance_harness.py CASE TRACE.json`
on synthetic-only traces. Strict equality rejects extra operations,
wrong identity/model, unexpected dispatch counts and invalid spend
states. This oracle by itself does not run a provider or prove
that the product observed the trace.

| Acceptance case | Required actual evidence in Wave B/C |
|---|---|
| mixed_session | one real session, Investigator OpenAI, Skeptic Gemini, same logical project and accepted semantic evidence |
| same_provider_two_connections | simultaneous different bindings; both mock endpoints/credentials independently observed, no global env mutation |
| account_isolation / project_isolation | foreign principal/project denied before any provider request, no foreign state read or written |
| foreign_opaque_continuation | inject foreign connection/project continuation, reject before dispatch; separately prove semantic context transfer |
| explicit_connection_unavailable | no implicit fallback or stale funding; clear admission failure |
| http_429 / http_404 | explicit proven pre-execution rejection fixture; no silent fallback, 429 remains discoverable later, 404 scoped to binding; ambiguous failures must instead hold spend |
| timeout / stream_interrupted | one dispatch, unknown spend retained; no accepted partial output or duplicate attempt |
| cancel_before_dispatch / cancel_after_dispatch | no request and released reservation vs sent request and retained unknown liability |
| invalid_structured_output | known usage in fixture, no accepted artifact; actual Pydantic validation and independent budget settlement |
| ambiguous_resume / accepted_resume | run initial dispatch and resume in same case; count total dispatches, preserve accepted artifact/unknown hold, no replay |

The table describes intentionally single-attempt scenarios; separately
test an explicitly authorized, bounded safe retry with a fresh attempt
ID and independent reservation; do not conflate proven rejection
with ambiguous billing. Capture actual connection, model, thinking,
endpoint and funding provenance in the adapter integration test; the
small neutral row oracle is only a subset of these checks.

Additional required real-entrypoint cases (not supplied by the row
oracle): full Gemini paper and research workflow including Local and
Document revision, proofread, PDF and score; old bundle import/export
with exact accepted artifact hashes and resume without dispatching
historical accepted work; legacy project default; missing/invalid usage
and cached-token bounds; stream progress/deadlines; Gemini Google
account chooser and mandatory Cloud project confirmation, OAuth scope,
IAM, disconnect without logout, multiple accounts, safe manual project
ID, 429 discovery recovery; model/effort persistence, selection
precedence, disabled Claude; credentials absent from export/log/trace;
browser/API/CLI parity. Add direct assertions for each, with exact
production symbols, named tests and executed results. Mocked provider
responses do not waive actual production dispatch/admission/storage.

## Current evidence and gates

- Source inspected at pinned baseline for 36 named seams, with an
  executed repository-wide identifier sweep and grouped classifications
  above. Exact per-consumer runtime coverage and broader dynamic/SDK
  discovery remain outstanding.
- Standalone standard-library harness executed locally on original
  PR head: 15 fixture scenarios and 215 rejected mutations. This is
  oracle validation only. Ruff subsequently identified two lint and
  formatting issues; exact logged corrections included in this batch.
- Actual baseline: original PR head
  `603046ac9942b7f5b4da19af49da5b922e07d884`, tested merge
  `f126c509d0d17c104c5aa7b1e3e6150931cc9b43` into pinned main.
  [SIGMA verification](https://github.com/bkramerext/sigma/actions/runs/48602933503)
  passed all eight shards and real PDF acceptance;
  [Browser verification](https://github.com/bkramerext/sigma/actions/runs/48602933348)
  passed. Part 5 [strict replay job](https://github.com/bkramerext/sigma/actions/runs/48602933503/job/149354013205)
  executed the exact command above: endpoint/order/exhaustion/network
  guard, production session dispatch and acceptance, archival migration,
  concurrent streamed role requests and rejection/retry, persisted
  pause/resume, Supervisor wire replay and out-of-order settlement
  all reported PASS. Sponsored fake-HTTP admission, unknown failure
  holds and cross-workspace isolation also reported PASS in that job.
  No product code differed from pinned main at this head.
  [Ruff](https://github.com/bkramerext/sigma/actions/runs/48602933309)
  failed only on the new oracle, not production source.
- Second PR head `c46f8d7312d8d6b0851f837ab217bd9dd09ec5d7`:
  [Ruff](https://github.com/bkramerext/sigma/actions/runs/48605127335),
  [browser](https://github.com/bkramerext/sigma/actions/runs/48605127322),
  real PDF, Part 5 replay and source sweep all passed. Eight core
  shards failed solely at the host/tooling step because of the pinned
  workflow digest (tests/ci_rebalance_inventory.py:164). Restored
  original workflow and moved registration to its own workflow;
  no changes to guard or historical digest. New exact-head CI pending.
- Downloaded and inspected actual [artifact 16434060798](https://github.com/bkramerext/sigma/actions/runs/48605127356/artifacts/16434060798).
  Four recorded tapes, lengths 2, 2, 5, 6: 15 recorded exchanges
  (14 successful, one 503; four SSE completions). First two tapes
  contain identical exact request SHA-256 values:
  `6f13ad7e419588e905e3d8fba55bf1661d27505c507d11521ae247a6de17da62`
  and `d7a3f5912fc3503ca68131da06e569b48a8d4ee064e8a8a64a35e70bf3e46de9`.
  The 503 and subsequent successful streamed retry share exact hash
  `fcee3db1c9b8ebeb9d542e9d99f55e6350f8f3c3d1b4ee133bce919401dafbdb`.
  This is observed synthetic wire evidence from production call paths,
  not 15 independent production charges or evidence of Gemini.
  Full current-head CI and independent review remain pending.
- Coordinator provisionally approved shared seam per mailbox:
  opaque connection/model/effort, separate stable SIGMA and inference
  principal, project/funding binding, provider family distinct from
  connection kind, credential generation means revocation/rebind not
  refresh. Coordinate with Red on adapter behavior observations.
  Do not claim Wave B/C acceptance from baseline or oracle checks.
  No production interface changes in this branch.
