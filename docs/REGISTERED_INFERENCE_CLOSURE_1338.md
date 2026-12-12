# Registered inference closure reconciliation — #1338 / #1341

Audit baseline: main `151cfcd3c6a3f3a0d1dfaacd157c59a8c060ec41`. This is a bounded reconciliation of the
36 identifiers in [the original migration inventory](MULTI_PROVIDER_MIGRATION_ACCEPTANCE.md),
not a replacement for that inventory or a release certificate. Landed means merged
at the audit baseline. Open PRs are explicitly conditional. The named offline
fixtures are required evidence, not a claim that every future head passes.

## Actual product dispatch paths

| Inventory | Registered consumer / production path | Landed implementation and offline evidence | Disposition |
|---|---|---|---|
| I01–03, I23 | API strategy inference, proposal/suggestion preview, agentic Candidate/Review via strategy_inference_ingress | #1439, #1455, #1460, #1464, #1490; B2 proposal inference, tests/test_provider_proposal_http_1341.py, tests/test_registered_proposal_lifecycle_1338.py, tests/test_agentic_inference_1338.py | Registered composition landed; preserve idempotent, one-call preview and cumulative agentic funding. |
| I04–06, I20–21, I23 | Research Start/Resume, Investigator/Skeptic and project-bound Supervisor via research_role_ingress / research_role_scheduler / chat.respond_admitted_supervisor | #1427, #1438, #1442, #1445, #1451, #1468, #1476, #1479, #1481, #1483, #1485, #1487; registered mixed-provider research, modern paired and adaptive HTTP fixtures, cross-process orphan recovery; tests/test_registered_mixed_research_http_1341.py and tests/test_registered_adaptive_research_http_1341.py | Landed; native provider switch, accepted role/supervisor lineage, immutable budgets, unknown liability and recovery. |
| I07, I32 | Registered reference compilation under original research job via research_admitted_compiler | #1470, #1480, #1485; tests/test_registered_reference_compiler_http_1338.py and tests/test_registered_vertex_compiler_resume_1338.py | Landed; native compiler and Resume, source-bound settlement. Legacy direct HTTP remains compatibility, not registered path. |
| I08 | Registered obligation curation via research_admitted_curation | #1446, #1448, #1472, #1477, #1482, #1484; tests/test_registered_curation_http_1338.py, offline admission | Landed; original cap/headroom, exact closed slot, unknown/denied evidence. research_curation_transport remains legacy native compatibility. |
| I09, I36 | Standalone Brainstorm turn, standalone chat Supervisor, Lean Explorer analyze | api.chat_turn_view, chat_supervisor_view, lean_explorer_analyze call chat.configuration and chat.respond **without admitted_route**; tests/test_chat_inference_1338.py only exercises admitted adapter seam | **UNMET**: no registered workspace-scoped execution identity, selected connection and trusted cap composition at these HTTP routes. Do not invent a project ID. Explicit operator scope decision or funded workspace admission/fail-closed migration required before certifying full parity. |
| I10–12, I21, I23 | Paper writing/plan/evidence/sections/reduction, editorial/rewind/proofread, score and ELI5 via paper_inference | #1424, #1428, #1429, #1434, #1444, #1450, #1454, #1471, #1489; registered paper real PDF and registered Gemini paper real PDF acceptance, tests/test_registered_paper_http_acceptance_1341.py, tests/test_registered_gemini_paper_http_1341.py | Landed basic registered composition and historical attribution; #1491 active same-paper payer switch/editorial acceptance is not yet certified. |
| I13 | Project Q&A via provider_qa_lifecycle and research_auxiliary_ingress | #1486; Registered research Q&A acceptance, tests/test_registered_research_qa_http_1338.py | Landed; native two providers, durable pending, cancellation and creator isolation. |
| I29 | Project/strategy/session/current understanding/Q&A formatting conversion | #1488 open at baseline; Registered text conversion acceptance, tests/test_registered_text_conversion_http_1338.py | Conditional: exact f6f47908 native acceptance passed; latest exact head and merge remain mandatory. Main still has legacy conversion endpoint until merge. |
| I30 | Direct Paper Markdown preview | #1463, #1466; registered paper rewind/preview fixture tests/test_registered_paper_rewind_preview_1341.py | Landed, independently funded one-shot preview; no text conversion conflation. |

## Cross-cutting and non-product inventory

| Inventory | Classification / acceptance |
|---|---|
| I15–16, I27, I31 | Native stream parsing and Personal worker/gateway remain transport boundary. #1458, #1465, #1469, #1474 and offline inference migration / provider admission tests support bounded synthetic Personal evidence. Actual operator-held Personal credentials, current provider entitlements, live billing and production release readiness are operator-only, **not** certified by offline fixtures. |
| I17–19, I20, I24, I33 | Provider inventory/router/settings, auth and independent credential selection, exact ledger/caps/settlement and historical preferences. #1426, #1430, #1433, #1443, #1447, #1452, #1453, #1457, #1467, #1472, #1482; offline provider admission integration, Gemini connection, provider UI mock acceptance and mixed-provider research. Historical model values are descriptive, not current entitlement. |
| I22 | Portable project/session/paper metadata, independent rekey and history. #1489 and integrated domain portability acceptance. #1492 active distinct recipient-side actual funded continuation fixture remains conditional. No imported history may confer credential, ledger, quota or job authority. |
| I14, I25–26, I28, I34 | Standalone CLI, batch and explicitly invoked evaluation/research campaigns (standalone paper score/revision, prose and RQ calibration/review). Existing exact native wire/comparator contracts preserved; not claimed as general registered interactive routes. Any real inference in these tools remains separately authorized; no live tests or hidden fallback. |
| I35–36 | Local token estimates, diagnostics, deployment health, Lean source browsing/indexing, evidence delivery and Python sandbox are not additional LLM sends. Lean analyze is the actual generation exception above. |

## CI dependency correction

The offline provider-admission job executes the pinned actual ledger and HTTP
fixtures in an isolated network namespace. Its pull_request paths must include
the durable historical settlement reader and the directly exercised authority
and lifecycle modules; a change to those files should not silently skip the
gate. No runner, test list, assertion, network boundary or permissions change.

## Remaining mandatory disposition

The standalone API gap is concrete source evidence, not evidence of an actual
unauthorized paid call. `/api/chat/config` also uses legacy configuration,
so the UI may advertise incompatible legacy settings. Brainstorm transcripts
and Lean dossiers are workspace-owned, not SIGMA project jobs. Keep the
project-bound Supervisor distinction. Decide explicit supported scope, then
use verified browser/workspace identity, durable operation identity,
server-owned funding/cap, exact native claims, cancellation/unknown and
no-replay fixture coverage if included. A fail-closed route alone is not
feature parity.

Native-shaped legacy request DTOs and duplicate translation still exist
(e.g. research_sessions._role_request_payload, papers._provider_structured,
legacy chat and calibration paths). #1490 isolates admitted proposal/agentic
translation; broader cleanup, dependency direction and third-provider
experiment are deferred to #1461, not a blanket waiver of the literal
#1338/#1341 requirement. Coordinator/operator must record scope disposition.

**No activation, deployment, credential use or paid/live inference is
authorized by this document.** Full closure additionally requires exact-head
CI, independent review, #1488/#1491/#1492 dispositions and operator-only
Personal/live gates. No assertion that all 36 original entries are migrated.
