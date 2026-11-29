# RED — #957 audit and implementation handoff

## Scope and conventions

- All explanations use the existing delegated FloatingTooltip renderer, including keyboard focus. No native title, icon, new tooltip framework, saved-value rewrite or disclosure handler changes.
- Domain modules export a typed semantic-ID lookup (RED: sessionHoverText.ts). BLUE and GREEN own their distinct modules; integration need not import unavailable peer code. Context-specific meanings remain separate.
- Exact operator qualifier is Current understanding findingRow: research_state.py maps objective_review.status=partial to partial_reported; research_epistemics.verification_label maps incomplete to Incomplete. The two visible components are unchanged and separately explain partial contribution versus incomplete checking. Provider token usage is a different field with its own explanation.

## RED audit matrix

| Rendered label / family | Meaning and disposition |
| --- | --- |
| Current understanding, Current findings | Added saved-evidence scope, not independent proof |
| What changed / superseded, open or not yet reconciled, possible next investigation, scope uncertainty, unsuccessful branches | Added contextual explanations; plain counts of more rows are ordinary pagination |
| Finding status, verification, prior question status, change disposition, saved evidence navigation | Added labels for raw semantic finding status; verification is already qualified by server; missing/unknown remain distinct |
| Session lifecycle, card metadata/progress, Outcome assessment | Added separate lifecycle vs result explanations, preserve run attribution and numbers |
| Session settings | Added Turns, Unlimited, Steering level and Brainstorm mode; session name is self-explanatory; existing autosave/controls unchanged |
| Simple and advanced Outcome, supporting evidence, verification, provisional assessment, qualifications | Added explanations; historical summary and absent conclusion explicitly not final proof |
| Research Standards, compiler attempts, selection, tier, usage and retry | Added methodology vs proof distinction; existing compiler details and limits remain visible |
| Reasoning/proof, bounded strategy, Skeptic response/review, sources, proof obligations, addressed objections | Added saved agent assessment distinctions; Claim, Investigated, Assumptions, Objection and Next question are ordinary words in context |
| Citations/evidence/obligations, artifacts, evidence status, disposition, coordinator decision, execution ID/status/source/output, exit code, reuse, captured files, full validated outputs | Added source/verification limitations; captured file names and raw output remain unchanged |
| Researcher-approved inherited evidence, approved question, frozen artifact, prior source navigation | Added approved transfer vs model interpretation distinction; existing rejection rationale explains unapproved transfers |
| Status, token usage, research result, incomplete or failed attempts, strategy activity | Added lifecycle/usage/evidence distinctions; missing usage not zero; preserve interruption warning |
| Strategy Assessments, disposition, rationale, cited evidence, recommendations, combinations, conflicts, overlaps | Added explanation; explicit model-reported, unverified recommendations unchanged |
| Provenance, session/project IDs, strategy snapshot, selected strategy, configured model, billing mode, started/updated, source inventory, attempt status, artifact origins, prior session sources | Added contextual label hovertext; preserve identifiers and missing legacy states |
| Context used, context artifacts, peer handoffs, omitted context, truncated output, exact provider input, role instructions, submitted input | Added contextual labels; omission explanations already adjacent, credentials excluded; delivery ≠ understanding |
| Build at start, elapsed wall time, effective time ceiling, last activity/current action | Added definitions; existing build hash tooltip retained |
| Human feedback | Added scope; existing ordinary action names and feedback types retained |
| Session log turn grouping, pending/raw/reconstructed/accepted response, Supervisor scores | Added context; existing Copy/Markdown/action tooltips retained |
| Persistent research knowledge / Source quality / Obligations | BLUE-owned #955; inspect domain audit once available |
| Research Diagnostics / Metrics / Research Economics / charts | GREEN-owned #956; inspect domain audit once available |
| Disclosure state, recursive collapse, test registration | PURPLE-owned #958; RED changes label attributes only |

## Acceptance disposition before execution evidence

- R1: implementation and source audit present; real-browser results and remaining edge-state review UNVERIFIED.
- R2: typed RED lookup implemented, independently buildable; BLUE/GREEN cross-domain coverage UNVERIFIED until their matrices are reviewable.
- R3: no new action controls; reused text-view-link and existing tooltip renderer. Real browser regression created, local checkout unavailable; CI pending. Narrow viewport, actual hover and focus, original qualifier text and disclosure behavior exercised by the new test when registered.
- No paid provider calls, no deployment, no self-merge. Existing action handlers and saved research data unchanged.

Next: register standalone browser check with PURPLE; inspect exact-head CI and incoming GREEN review; review PURPLE at exact head when available; reconcile domain audit matrices and report gaps.

## First CI correction batch

7fcd38fe: five workflows passed (Frontend build, Project Types browser, Storage & Migration, SIGMA verification, Browser verification); Ruff lint passed, Ruff format alone failed for new test. Existing browser workflow had not registered the new test. Coordinator authorized RED registration directly on #957; independent step added to group 1 with same dependency guards, all existing steps retained. Fixed reported formatting; now actual sequential Tab focus must independently show tooltip after pointer leave and hide; advanced provenance and transcript check included. Historical superseded/refuted finding and human/unknown transcript labels clarified. Local pinned Ruff / application execution unavailable; next exact-head CI must demonstrate results. No merge.

## Second CI correction batch

c0484423: Ruff, Frontend build, Storage & Migration, SIGMA verification and Project Types browser all passed. Browser verification failed only in the newly registered RED test before UI assertions: isolated random-port request rejected with HTTP 403 Untrusted browser origin (job 141457854744). Other browser shards passed; no assertion relaxation. Reused existing combined test's localhost-only trusted-origin forwarding and no-dispatch guard. No production security or application changes. GREEN source review converged; existing Status verification label discrepancy reported to Coordinator, explicitly out of scope for this correction. Exact-head CI pending.
