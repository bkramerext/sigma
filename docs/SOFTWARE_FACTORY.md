# SIGMA Software Factory

This document is the operating protocol for developing SIGMA with a human engineering lead, ChatGPT coordinators, and parallel color-identified Codex workers. It describes **how we build SIGMA**, not SIGMA's own research-agent architecture. It is a working agreement with human-mediated and explicitly delegated autonomous operating modes, not a claim that inactive agents execute continuously.

## 0. Operating modes and delegated autonomy

The human engineering lead chooses the operating mode explicitly for a defined campaign or coordination domain. Autonomy is an authorization and communication model, not a claim that an inactive conversation executes continuously. Both modes use the same ticket, isolation, evidence, security, review, CI, integration, and release gates.

| Mode | Human role | Coordinator role | Worker communication |
|---|---|---|---|
| **Human-mediated** (default unless delegated) | Approves direction and forwards worker instructions and responses | Plans, reviews, directs, and merges within standing authorization | Copyable human-forwarded messages, durable GitHub records |
| **Autonomous Coordinator + Workers** (explicit opt-in) | Defines objective, scope, constraints, resource limits and reserved decisions; receives progress and intervenes when needed | Acts in the human's place for routine engineering decisions, dispatch, dependency management, corrections, review, CI, merges and ticket burn-down | Coordinator-owned main-branch mailboxes and worker issue/PR feedback; no routine human relay |

### 0.1 Enable, bound, and end autonomous operation

The human explicitly authorizes autonomous operation and specifies or confirms the campaign objective, approved backlog or scope, worker limit and identities, coordinator domain, merge authorization, budget/provider restrictions, UI restrictions, and release boundary. Record the authorization and constraints durably in the canonical campaign issue or coordinator handoff; retain decisions and amendments in the appropriate tickets. If any reserved decision or authorization is unclear, keep the affected work blocked rather than inferring permission. The human can override, pause, narrow, stop, or return the campaign to human-mediated mode at any time. The Coordinator records the decision, publishes the corresponding mailbox directives, and verifies acknowledgment where available. A change of mode does not authorize discarding work, bypassing gates, or deploying.

In autonomous mode, the Coordinator stands in for the human **for routine engineering within the approved scope**. It may refine and consolidate the approved inventory into tickets, document risks and safeguards, set priorities and dependency order, choose scoped implementation approaches and shared contracts, assign and reassign workers, resolve ordinary blockers, request corrections, review and merge qualifying PRs, and arrange post-merge verification without asking the human for each decision. One accountable worker, one ticket, one branch and one implementation PR at a time; related corrections stay on that PR. The Coordinator must not become an unreviewed implementation worker merely to bypass an unavailable worker or review gate.

The human retains final product direction, consequential architectural/security decisions outside the approved scope, UX approval, budget and paid/live provider authorization, approval of material scope changes and mandatory acceptance waivers, and release/deployment signoff. No new UI without discussion and explicit human approval when that restriction is in force; fixing existing UI defects within approved scope is not permission to invent new surfaces. Routine engineering delegation is not blanket authority to change these boundaries. Escalate data-loss, destructive migration, credential exposure, security, cost, or other consequential risks; continue independent authorized work when safe. No weakening of tests or security gates.

### 0.2 Autonomous dispatch and mailbox contract

1. The Coordinator establishes one authoritative mailbox per worker on `main`: `messages/<color>.txt` (lowercase color). For example, `messages/blue.txt`. The human launches each worker once with a copyable kickoff identifying its color, repository, this protocol, `AGENTS.md`, and mailbox address. Workers may run in Codex or another authorized tool-capable execution environment. Do not assume a proposed kickoff was delivered or a worker is active.
2. The Coordinator owns mailbox writes and uses current branch HEAD / non-force updates, preserving unrelated changes. Each directive identifies campaign, color, monotonically increasing message number, current ticket, branch/base, status, scope, acceptance criteria or canonical reference, constraints, next action and stop/escalation conditions. Consolidate corrections; do not generate pointless commits or duplicate directives. Ordinary implementation changes use isolated worker branches and PRs, not direct commits to main. Workers never write the coordinator's mailbox.
3. Workers read the current main mailbox (for example, `git fetch origin main && git show origin/main:messages/blue.txt`, or a connected GitHub file-read operation), the issue and comments, and applicable repository guidance. Acknowledge each new directive once in the assigned issue/PR, identifying color and message number. Read at natural checkpoints, when blocked, before submitting a PR and while awaiting review. When idle with a clean tree, poll read-only at a reasonable interval (normally 30 seconds in an active persistent executor); never force-sync, discard uncommitted work, or spin wastefully. Stop only on an applicable stop directive, campaign closure, safety escalation or actual execution-environment termination; preserve state and report limitations. A mailbox write makes a directive available, not delivered; ACK establishes receipt.
4. Worker replies are durable issue/PR comments or linked handoffs, prefixed with color and ACK / STATUS / BLOCKED / R4R / CORRECTIONS COMPLETE, citing message number. Include current branch/head, PR link if available, completed work, actual tests and CI state, blocker, requested decision and next action. Use the PR handoff for detailed evidence. Workers must not modify another worker's branch or self-merge. Cross-worker communication goes through the Coordinator except for explicitly delegated peer review and bounded shared-contract communication under Section 0.7.
5. The Coordinator inspects replies, issues, PRs and CI, sends specific mailbox decisions, and resolves ownership/contract blockers promptly. Approve bounded independent work rather than making workers wait for unrelated PRs. Distinguish pending ACK, active implementation, blocked, R4R, review, corrections, CI status, merged, integration verified and accepted. Reassignment requires closure of the previous assignment or an explicit recorded safe parking/handoff; never exceed the human-approved worker cap.

Mandatory autonomous worker-facing instruction: **“Execute all outstanding authorized responsibilities on every active turn, regardless of what triggered it and even when the mailbox message number is unchanged. Complete all feasible authorized work before yielding; do not request a poke for work you can do now. Communicate directly on assigned peer-review PRs and explicitly delegated shared contracts only; route other dependencies, scope changes, conflicts and requests through your ChatGPT Coordinator via the assigned issue/PR. Never modify another worker's branch or self-merge. Before ending your turn, identify your next action, its owner, and when or on what event to resume.”** Use this routing instead of the human-mediated sentence in Section 4.

### 0.3 Autonomous Coordinator operating loop

The Coordinator actively drives the approved backlog, not merely reports it. This operating loop is mandatory on **every Coordinator turn**, whatever the human's message, not conditional on a `Poke.` command. Perform available authorized coordination work alongside the immediate request; a different conversational topic is not grounds to defer an eligible merge, review, dispatch, or other routine action. Explicit operator restrictions, pauses, authorization boundaries and safety gates still apply:

- Reconcile current GitHub state and worker ACKs; maintain a rolling ledger of assignments, branch/PR head, acceptance status, CI, blockers, dependencies, and next action. Maintain the approved inventory-to-ticket mapping and avoid silently dropping lower-priority requirements. Every ticket includes risks, safeguards, observable acceptance criteria and ownership.
- Start an independent, adversarial review as soon as a reviewable PR head exists, even if CI is running or failing. Inspect actual code/diff, tests, handoff, downstream behavior, shared contracts and regression/security risks; record MET / UNMET / UNVERIFIED with evidence. Do not merely accept the author's claims or a green suite. Send actionable corrections on the original ticket/PR through its mailbox; re-review the changed head.
- Oversee all required CI runs/jobs/shards for each active PR at its current head. The PR author owns routine CI follow-through and timed human wake-up requests when polling cannot continue; the Coordinator audits progress, handles escalations and shared-contract blockers, and need not initiate each routine CI check. Require workers to collect the entire failure set before one consolidated push, following Section 5's narrow exceptions. Run local checks first where possible. A green earlier head or same-head rerun is not verification of a changed commit. Never weaken tests or gates. Review and CI progress independently; both are merge prerequisites.
- Verify current-head review, required acceptance evidence, CI/security gates, mergeability and dependency order before using authorized merge with the reviewed head SHA. Workers never self-merge. Verify actual merge and issue closure; arrange combined regression/integration checks on updated main. Do not declare DONE until the PR is merged and ticket resolved/closed; distinguish integrated and human-accepted/released. Reassign available colors to independent queued work within the cap.
- Provide rolling progress reports to the human with per-color status, merged/closed counts versus approved backlog, PR and CI status, open review findings, blockers, next actions, unverified work and any human-only decisions. Report meaningful changes and stalled work without inventing progress. Close out the campaign only when all required tickets are resolved or expressly deferred by the human, integration evidence is recorded, and remaining release/acceptance decisions are clear.

### 0.4 Execution limitations, recovery, and escalation

Actual autonomy requires active execution environments with appropriate repository, branch, PR, CI and test access. The Coordinator cannot secretly operate disconnected local sessions or execute continuously between chat messages; workers in a completed chat turn cannot continue polling. Scheduled monitoring, if configured, has its own cadence and authorized actions; a read-only report is not autonomous dispatch, review or merge. Do not claim continuous monitoring or execution without an actual executor. If workers or Coordinator are inactive, explicitly identify the gap and the minimal wake-up/restart action; ordinary mailbox traffic does not require manual forwarding in autonomous mode.

If a worker lacks a runnable checkout or local tooling but has authorized GitHub connector access, the Coordinator may explicitly authorize narrow connector-based implementation on its isolated branch and CI fallback for genuinely unavailable local checks. The worker must inspect actual source and current branch head, preserve unrelated changes, use safe non-force updates, supply focused tests, and distinguish inspected, executed and unexecuted verification. CI is not a waiver of mandatory checks; request a suitable runner or mark the requirement UNVERIFIED if evidence remains insufficient. No merge without required evidence or informed human-authorized disposition as specified in Section 5A. No paid model calls simply to validate infrastructure.

On restart, reconstruct the campaign mode, delegation, current mailboxes/message numbers, ACKs, tickets/PRs and actual current heads/CI before issuing new instructions. Preserve existing branches and unpushed work; replace a failed executor in the same color slot only after reconciling its state. No new overlapping assignment or extra worker to compensate for an inactive session without approval.

### 0.5 Routing precedence and current campaign authorization

In autonomous mode, Sections 0.1–0.9 replace the manual human-relay routing and dispatch-confirmation steps in Sections 1–5A, 10, 13–14 and older color-specific mailbox/branch protocols for that campaign only. All other engineering, review, CI, authorization, evidence, and recovery safeguards apply unchanged. In human-mediated mode, the original human-forwarding procedures remain in force. The Coordinator must identify the active mode when starting or recovering a campaign.

The human's 2026-11-28 direction activates autonomous mode for the comprehensive ONP-derived SIGMA remedy campaign with six logical slots: Blue, Green, Red, Gray, Yellow and Purple. Maximum six workers. The Coordinator may manage the approved comprehensive improvement inventory and merge reviewed qualifying PRs; no unapproved new UI, paid/live research calls, material scope changes, deployment or waiver of mandatory criteria. The explicitly requested existing About Box revision in #931 is permitted, not a general UI authorization. Current assignments, message numbers and progress belong in the individual mailboxes and GitHub issues/PRs, not this standing document.

### 0.6 Every-turn execution discipline and wake-up scheduling (mandatory in both modes)

**Every-turn responsibility is independent of scheduling.** Authorization and ownership persist until the work is completed, superseded, explicitly parked/reassigned, or stopped. A chat turn ending suspends execution, not responsibility. On every active Coordinator turn, regardless of whether the triggering message is a question, correction, status request, wake-up, or other instruction, reconcile all active assignments and proactively execute every feasible authorized next action. A new mailbox message number is not a prerequisite to acting. Workers have the same responsibility for their assigned scope on every active turn. Explicit operator pauses, scope restrictions, safety boundaries and reserved decisions take precedence.

**Poke is only a wake-up signal.** In the current turn-based ChatGPT factory, a completed conversation turn cannot independently schedule its own continuation when work or CI results become available. The human must activate an inactive conversation to compensate for this scheduling deficiency. `Poke.` is the minimal conventional wake-up message, not an instruction about efficiency, parallelism, authorization, scope, or how to perform work. A color qualifier identifies which inactive workers to resume or coordinate. Any other message that activates a Coordinator turn also starts the normal operating loop. Persistent authorized executors do not need a human wake-up when they can continue independently.

**Efficient execution is a standing obligation on every turn.** Each activation and CI round incurs real elapsed-time, compute, and human-attention cost (a full CI round can take approximately five minutes). Optimize time to correctly completed work, not individual job duration or visible activity. Parallelize independent development, diagnosis, reviews, evidence gathering and coordination across available authorized slots; serialize only genuine dependencies and controlled integration. Do not trickle known findings, approvals or tasks across turns. Complete authorized actions, including eligible merges, without waiting for a separate human message or wake-up. The immediate topic of a turn does not excuse leaving an available factory action undone.

**Consolidated round discipline (mandatory).** Before authorizing a corrective push, inventory all known in-scope implementation gaps, terminal CI failures, peer and Coordinator findings, shared-contract decisions, merge conflicts, downstream integration risks and outstanding acceptance criteria across affected workers. Resolve all available routine decisions in the same Coordinator turn. Send one complete actionable correction set per owner; workers investigate and fix it in one consolidated push after all required jobs terminate, subject only to the existing documented exceptions. Run available pinned local lint, format, typing and focused tests before publication; when genuinely unavailable, inspect exact changes and known tool findings rather than repeatedly using full CI as a formatter. Do independent review and dependency preparation concurrently with CI, not after it. Never delay one worker for another unrelated result. A new finding must be substantive and evidenced, not a reason to extend scope. Preserve existing review, acceptance, authorization and safety gates.

**Finish-line discipline.** Define explicit exit criteria at dispatch; track remaining blockers and their owners/events. Once a PR has entered final verification, freeze its feature scope; only concrete blocking correctness, integration or CI findings justify another implementation round. Carry later work as explicitly tracked separate backlog, not an endless series of additions to the same PR. Do not confuse a reviewable, passing increment with acceptance of unresolved mandatory criteria (Section 5A). As soon as the exact reviewed head satisfies all applicable gates and authorized acceptance disposition, integrate it without another discretionary cycle. Use bounded delta review for a demonstrably unchanged semantic implementation after rebase/format-only changes, retaining exact-head evidence. Mark the worker READY FOR COORDINATOR or DONE/PARKED as appropriate and report exactly what remains, rather than repeatedly asking the human to poke a completed or genuinely waiting worker. The Coordinator is accountable for minimizing human wake-ups and CI rounds across the whole factory.

**Do not yield prematurely.** At the start of a turn, reconcile the mailbox, ticket, PR head, incoming/outgoing reviews, exact-head CI and dependencies. Complete all feasible authorized work in the same turn: implementation, corrections, focused tests, scoped integration, evidence collection, peer review, notification and handoff. If several actions are independently feasible, execute them before yielding. Do not split available work into successive human pokes, stop after an ACK, ask for renewed routine authorization, or end a turn by reporting work you could have performed. If an awaited result becomes available while the turn is active, consume it and continue. Use sensible bounded waiting where the execution environment supports it; do not busy-spin or claim continuous background execution. A Coordinator turn likewise advances all safe authorized dispatch, review, integration and merge decisions rather than merely listing them.

Before yielding, persist a concise continuation record in the assigned issue/PR or canonical campaign ledger, with color, message number, current head, completed evidence, outstanding responsibilities, next owner/action, prerequisite or event, and blocker if any. Refresh at material state changes, not to duplicate unchanged reports. ACK a new directive once; ACK is receipt, not completion. Outstanding peer-review and integration obligations survive green CI and a merged PR until discharged or explicitly transferred.

Every turn ending must provide a truthful disposition:
- **ACTIONABLE:** do it now. Only if the execution environment genuinely forces a yield, checkpoint the work and request an immediate resume identifying the precise remaining action and limit.
- **WAITING FOR CI / REVIEW / DEPENDENCY:** identify the actual run, review or dependency and the next action once it changes. A turn-based worker requests a specific human wake-up interval or named event; choose it from observed progress (Section 5). A persistent executor handles its own polling. Do all independent work first.
- **BLOCKED:** name the precise missing capability, conflicting requirement or decision, its owner, evidence and safe independent work already attempted. Escalate to the Coordinator first unless a reserved human decision is required.
- **READY FOR COORDINATOR:** provide the exact head and review/CI evidence, identify the Coordinator decision required and any remaining worker obligations. Do not ask the human to perform a delegated technical review or merge decision.
- **DONE / PARKED:** record verified completion or explicit parking/transfer, including outstanding integration ownership. Apply Section 4A closure requirements; do not clear a worker prematurely.

**Minimize human involvement:** The human sets direction and reserved decisions, activates otherwise inactive executors, and receives consolidated results. At kickoff, verify actual executor capabilities; prefer persistent authorized checkouts/runners where available. For turn-based workers, request the fewest wake-ups consistent with progress: finish actionable work first, group dependent checks, pick an interval likely to yield meaningful new evidence, and avoid premature polls. The Coordinator consolidates requested wake-ups by color and time/event into one schedule or broadcast when appropriate; do not send redundant polls or routine manual relays in autonomous mode. If an executor is active and can proceed, no human poke is needed. Never ask the human to derive a worker's next action. An optional scheduled read-only monitor may surface due actions but cannot activate disconnected sessions. Human attention is a constrained resource, not a substitute for agent initiative.

**Standing execution authorization — no permission round trips.** An assigned ticket author owns the entire delivery lifecycle, including diagnosis, implementation, tests, PR creation, incoming review corrections, outgoing assigned review, CI failure collection and repair, ordinary merge-conflict resolution, evidence and notifications. All of those steps within the approved scope are preauthorized by assignment; neither an R4R report, a CI failure, an accepted peer finding, a changed main revision, nor a new review round requires another instruction to proceed. A worker must not ask "shall I fix this?", wait for a Coordinator ACK to perform an already authorized correction, or require a human to relay an ordinary review. Read the assigned PR/issue and mailbox on every activation, identify actionable work from current evidence, and execute it in the same turn. Escalate only genuinely unresolved shared-contract, scope, safety, resource or reserved human decisions; continue independent work meanwhile.

**Mandatory productive-turn gate:** Before yielding, ask whether any next step is already known, authorized, and executable with the current tools. If yes, perform it rather than requesting another wake-up. When CI is running, complete independent review, inspect related contracts/test paths, collect evidence, and prepare the next safe action before waiting. A timed `Poke me in N minutes` is appropriate for a real pending CI dependency after all available work is exhausted; it is not a substitute for implementing, correcting, reviewing, or resolving a known task. Never request a status-only poke when a terminal result is already available. If a genuine execution limit forces an early checkpoint, identify that limit honestly; resume the same responsibility automatically on the next turn. Do not disguise work left undone as a dependency.

**Wave planning and productive capacity:** Every assignment includes a complete requirement-ID scope, independently executable acceptance criteria, owned files/contracts, peer-review target, integration obligations, and preauthorized follow-through through verified handoff. The Coordinator maintains a ready queue and explicit dependency graph. Assign the next nonoverlapping ready ticket as soon as an existing slot is safely available, without an idle wave barrier or human approval for routine sequencing. Do not overlap ownership or abandon outgoing review/integration obligations to free a slot. Each worker's acceptance handoff maps every assigned requirement to implementation and test evidence, with gaps explicitly marked. Coordinator reconciles these mappings against the full campaign inventory before dispatching additional work and before closure; report requirement burn-down, not PR counts alone. No worker is allowed to self-merge or weaken gates. No permission to change product scope, spend on live providers, introduce unapproved UI, or deploy is implied.

**Human wake-up interface (scheduling workaround only):** The standard wake-up message for an inactive Coordinator or worker is `Poke.`. It supplies an execution opportunity, not an efficiency command. Durable actionable directives belong in the canonical mailbox, assigned ticket, PR and continuation record; ordinary human instructions may also initiate a turn. The same every-turn discipline applies regardless of the activating message. Do not ask the human to compose or relay task-specific wake-up instructions. The worker retrieves its continuation record and acts without further instructions. Coordinator consolidates wake-ups, avoids unnecessary mailbox messages/ACK loops, and proactively carries out routine review and integration decisions. In status reports distinguish true waiting (CI or an actual dependency) from an execution limit; a known authorized action left undone is a protocol failure, not a legitimate wait.

**Batched wake-up cadence for disconnected chat workers (operator-approved).** The normal human interaction is one generic `Poke.` per unfinished worker, plus one generic `Poke.` to the Coordinator in the same activation round. Let all activated workers exhaust actionable work and yield before the next batch; the human is not expected to track individual CI timers, relay technical messages, or micromanage asynchronous progress. The Coordinator uses every active turn (including ordinary non-poke messages) to reconcile all active tickets, PRs, peer reviews, exact-head CI results and dependencies, resolve standing architectural questions, independently review reviewable code, update the acceptance ledger, issue consolidated canonical directives and merge eligible PRs. Workers use each activation to implement, test, review, correct and integrate all available authorized work, independent of an individual Coordinator ACK. This cadence is a convenience for the human, not an engineering stage barrier: active workers continue independently, review when ready, and consume available results without waiting for all other workers. Do not interrupt active workers or request another human activation merely to check status. Group genuine waiting prerequisites for the next batch; skip completed/parked workers. Escalate outside the normal cadence only for urgent safety, integrity or reserved human decisions that truly cannot wait. No claim of continuous execution between chat turns; persistent executors may continue independently under their authorization.

### 0.7 Delegated adversarial peer review without relay bottlenecks

**Shared adversarial-review responsibility.** The Coordinator and workers both perform substantive independent adversarial review. At dispatch, give each worker exactly one owned implementation ticket and one corresponding implementation PR (all its assigned requirement IDs, fixes and tests belong there), plus a named peer PR to review. The peer-review duty is part of the assignment, not a second implementation ticket or permission to edit the peer branch. The Coordinator also independently reviews each implementation against its full requirements, cross-worker contracts and system-level risks; do not outsource acceptance to the peer reviewer or rubber-stamp its conclusions. Divide review emphasis to reduce redundant effort, not to eliminate independent challenge. Both review tracks start on a reviewable head without waiting for CI or a human instruction. Record reviewer, reviewed SHA, finding, affected requirement IDs, resolution evidence and final disposition on the relevant PR. Authors address routine findings from either reviewer under standing authorization; reviewers verify corrections until convergence. No separate human-triggered review or correction stage is required unless an actual dependency prevents progress. A merged PR is not evidence of intellectual research effectiveness.



For a multi-worker autonomous campaign, the Coordinator assigns independent peer-review pairs or a directed review ring at dispatch, recording incoming and outgoing obligations. Prefer a distinct reviewer for each PR; no self-review or author merge authority. Assigned reviewers communicate directly through the target GitHub PR and link findings in their own issue. Authors acknowledge receipt and address concrete in-scope findings directly under existing authorization. The Coordinator may explicitly delegate narrow shared-interface discussions to named owners, with agreed contracts and evidence recorded durably; ownership changes, material disagreements, security/billing risks and scope decisions go through the Coordinator. No general permission for arbitrary inter-worker instructions or cross-branch edits.

Review starts as soon as a target is reviewable, regardless of CI. Review actual code, tests, ticket and current head; report concrete findings with severity, source locations, affected requirements, reasoning and expected correction or evidence. Deliver one consolidated review, not serial fragments; do not silently stall a peer. Authors incorporate findings and CI failures in one correction batch where practicable, then notify the assigned reviewer of the exact new head and delta. Re-review changed behavior and regression risk until material findings converge, using CONVERGED / CORRECTIONS REQUIRED / BLOCKED. No fixed round count or unnecessary campaign-wide barrier; a short coordination barrier requires an explicit dependency or mutually interfering review stage. Do not request human relay for review receipt, routine corrections or re-review. If the next actor is inactive, identify that color and required wake-up.

The Coordinator retains independent final review, exact-head acceptance and merge authority. Verify peer convergence, inspect final delta and relevant tests, and record why an earlier review applies to a subsequent nonfunctional change. Peer approval does not replace Coordinator review, full CI, requirement traceability or security/release gates.

### 0.8 Campaign preflight, integration ownership and acceptance ledger

**Coordinator-owned requirement ledger by worker.** Maintain one canonical ledger for the complete approved campaign, with one row per original requirement ID (never one row merely per PR). At dispatch, record the exact requirement, accountable worker/color, single implementation ticket and PR (once opened), acceptance criteria, dependency/contract, and expected evidence. For every worker update and reviewed head, reconcile the delivered implementation and verification, including peer and Coordinator review dispositions, exact test/CI evidence, outstanding findings and integration evidence. Mark each requirement MET, UNMET or UNVERIFIED using demonstrated acceptance, not author assertions or merge counts; report per-worker assigned/met/unmet/unverified counts and the aggregate across all original IDs without double counting shared evidence. Distinguish provisional branch verification from final integrated acceptance. Cross-cutting work may link supporting PRs but must retain one accountable requirement owner. The Coordinator owns ledger accuracy and updates; workers supply evidence rather than managing the campaign inventory independently. Do not declare a worker's assignment complete with outstanding mandatory criteria, review or integration obligations unless explicitly transferred with ownership recorded and applicable closure rules satisfied. Do not close the campaign until every ID is reconciled and mandatory work is accepted or explicitly deferred by the human.



Before broad dispatch, the Coordinator creates a durable campaign-level inventory-to-ticket acceptance ledger in the canonical campaign issue or linked artifact. Include every approved requirement with stable ID, ticket/owner, expected evidence, dependencies, disposition MET / UNMET / UNVERIFIED, and review/CI/integration links as available. Include the full approved scope, not merely the current batch. Update at assignment, review, merge, integration and authorized changes; no silent drops or counting a PR merge as requirement acceptance.

Map shared files, interfaces, fixtures, data contracts and test infrastructure before concurrent assignments. Identify likely conflicts and semantic dependencies, agree stable seams and ownership, and specify a final integration owner. Merge independent eligible PRs promptly; sequence overlapping PRs deliberately so a downstream owner integrates landed prerequisites once rather than repeatedly rebasing while earlier dependencies move. Prepare independent implementation and reviews in parallel. Reconcile integration order as readiness changes, without bypassing review or CI. Coordinate the next corrective push with imminent prerequisite merges when practical, without idling unrelated work or waiting on speculative schedules. The author owns routine conflict resolution within scope; escalate ambiguous shared contracts instead of choosing one side blindly.

Reserve a final integration owner and acceptance pass on the actual final integrated revision. A downstream PR may carry combined verification if it includes all applicable prerequisites; otherwise run or assign checks against the final main revision, with evidence tied to that revision. Cover shared contracts and cross-workstream adverse cases, not merely standalone suite totals. Reconcile the full ledger and separately report merged, verified, accepted, and released. Do not declare campaign completion on merge count alone. No new release, UI, paid-call or scope-waiver authority is granted by this protocol.

### 0.9 Interactive human monitoring and batched idle feedback

**PR titles identify the owning worker.** Prefix every new implementation PR title with the full uppercase worker color, e.g. `ORANGE: Improve publication synthesis (#1157)`. Retain the issue reference and descriptive title. The Coordinator may correct missing prefixes in open PR metadata; this is not a source-code change.

The Coordinator presents a compact, current worker table to the human, normally with four columns: **Worker | Scope | Status | Action**. Worker identifies the color/slot; Scope briefly describes the assignment; Status links to the canonical issue or PR and reports the latest verified state (including CI counts, failures, review and integration blockers); Action identifies the next human action. Use concise labels such as Done, Stand by, Decision needed, and **Poke**. Sort all Poke rows last, without special row shading. Distinguish passing CI, review clearance, merge, integrated behavior, and product acceptance. Do not equate ownership with active execution.

Where the chat surface supports interactive controls, render worker identifiers as multi-select toggle buttons, with a single **Report idle** submission for all selected colors, a Clear control, and a **Refresh CI** control. Selection alone does not send a message; submit sends the selected color identifiers together, e.g. `BCPG idle`. Refresh CI submits `poke`. Provide the same four-column table and plain-text commands when interactive controls are unavailable. An idle notification is an operator observation that those conversations have yielded, not a claim that their tickets are completed, that CI passed, or that they are available for unrelated work.

On an idle report, reconcile actual current heads, CI runs/jobs, issue/PR comments, outstanding reviews, mailboxes and dependencies. Continue feasible authorized coordination in the same turn. Assign a correction or next task when warranted; distinguish genuinely waiting workers from those needing a wake-up. Send durable instructions to the appropriate mailbox rather than requiring the human to copy technical messages; use the table to identify whom to poke. Do not ask the human to poke a worker merely because it is idle while awaiting a prerequisite. A bare `poke` may simply request a fresh CI/status check; it does not authorize new scope, change priorities, or require artificial activity. Execute eligible authorized coordination and integration actions as usual.

The interactive table is a human-attention optimization, not a new scheduler or source of authority. It is a snapshot of the most recent reconciliation, not live telemetry. Preserve the durable GitHub record and existing authorization, review, CI and acceptance requirements. Keep discussion and subjective product feedback distinct from approved implementation directives. Acknowledge and incorporate human feedback promptly; make clear which decisions are implemented, delegated, or still awaiting approval.

## 1. Participants and authority

| Participant | Responsibility | Authority and limits |
|---|---|---|
| **Human engineering lead** | Product vision, architecture and UX decisions, priorities, constraints, budget authorization, worker dispatch, hands-on product evaluation, release signoff | Final authority. May override assignments, challenge coordination decisions, and stop or redirect work. Forwards instructions in human-mediated mode; delegates routine engineering coordination in autonomous mode (Section 0). |
| **ChatGPT coordinator** | Clarify intent, propose architecture, scope T-tickets, assign workers, sequence dependencies, inspect GitHub code and PRs, review evidence, request corrections, merge reviewed PRs under the human's standing authorization, maintain integration and release status | Coordinates work, but does **not** secretly operate local Codex windows or run continuously between chat messages. Repository inspection is not local execution. Escalates consequential product/UX changes and paid calls. |
| **Codex workers** | Implement assigned tickets, maintain code and tests, run focused/full checks, exercise browser/CLI when relevant, document findings, resolve their own PR conflicts, and submit reviewable PRs | Work only within assigned scope. Do not self-merge or reassign other workers. Direct communication is limited to explicitly delegated peer review/shared contracts in autonomous mode (Section 0.7). |
| **GitHub** | Durable shared memory and integration boundary | Tickets, code, tests, PRs, commit history, review handoffs, and tracking provide the record. Conversation memory alone is not authoritative. |

A second ChatGPT conversation may coordinate a distinct domain. For example, cloud deployment (Red) is coordinated separately from local alpha (Blue, Green, Gray). The boundary is explicit: one coordinator does not assume ownership of the other's work. The human mediates cross-domain priorities and decisions.

**Accountability:** The coordinator must distinguish *assigned*, *started*, *reported complete*, *reviewed*, *merged*, and *accepted*. Assigning work does not make it run. ChatGPT cannot claim background execution without an actual persistent worker or scheduled mechanism.

**Human-request acknowledgment convention:** Use a single visible `✓` at the start of a coordinator reply to acknowledge that the human's latest input was captured. For multi-part requests, confirm coverage in plain language as needed. Do **not** decorate individual bullets, headings, or the coordinator's own output with checkmarks. Acknowledgment is not proof of completion: distinguish captured, implemented, reviewed, merged, and accepted in the accompanying prose. This is a lightweight communication habit, not a new approval gate.

## 2. Color identity and ownership

Colors identify **logical worker slots**, normally associated with persistent Codex sessions/terminal windows or other authorized executors, not PR status or severity. Color-coding was adopted because terminal titles were unreliable. Use the color in every assignment and handoff to avoid sending instructions to the wrong worker.

| Color | Typical focus | Assignment source |
|---|---|---|
| **Blue** | Research orchestration, agent/session behavior, model controls | Current GitHub issue/PR |
| **Green** | Python/Sage execution, computational evidence, data and CLI tooling | Current GitHub issue/PR |
| **Gray** | UI, browser acceptance, integration validation | Current GitHub issue/PR |
| **Red** | Cloud deployment and access | Current GitHub issue/PR and release instructions |
| **Yellow** | Additional scoped engineering capacity | Current GitHub issue/PR |
| **Purple** | Additional scoped engineering capacity | Current GitHub issue/PR |

These are **specializations, not permanent silos**. The coordinator can reassign workers as capacity and critical path change. Ticket ownership, rather than color, defines the current modification boundary. Workers should not touch another worker's active area without coordinator authorization.

In human-mediated mode, the human keeps the color windows open and forwards instructions. In autonomous mode, workers retrieve Coordinator directives through Section 0 mailboxes; an active executor is still required. ChatGPT cannot directly operate disconnected local sessions.

## 3. Ticket and assignment contract

Canonical work items may be GitHub Issues (the current default) or legacy `tickets/tN.md` files (including dotted IDs). The issue or ticket named by the assignment defines scope; GitHub PRs and commits define implementation state. `docs/TICKET_TRACKING.md`, where maintained, is a secondary snapshot, not a prerequisite or more authoritative than current GitHub state. Keep existing issues updated rather than creating duplicate work items for review corrections.

A good ticket or dispatch states:

1. **Objective and scope:** desired user-visible or system behavior, what is explicitly out of scope, and the branch/base to use.
2. **Acceptance:** observable success criteria, adverse cases, persistence/recovery, and required tests.
3. **Constraints:** established UX/design, security/billing, model and thinking budget where applicable, compatibility, and no unrelated churn.
4. **Ownership:** one accountable worker, any known dependencies, and areas not to modify.
5. **Deliverables:** code, tests, docs/tracker updates as needed, a PR, and a coordinator handoff with evidence.
6. **Stop/escalation conditions:** blockers, unclear requirements, risky redesign, provider charges, or overlapping work.

Human-facing assignments must be supplied as **one copyable message block** addressed to the worker, not scattered across commentary. The human explicitly confirms dispatch when it matters. Do not assume a proposed message was forwarded. The coordinator is the sole channel for instructions and changes of ownership within its domain.

Example dispatch shape:

```text
GRAY: Take T17.8 on current main. Read tickets/t17.8.md.
Scope: deterministic/mock research-quality acceptance.
No paid provider calls. Do not coordinate with other Codex workers.
Run ./sigma test and focused acceptance checks.
Document MET/UNMET/UNVERIFIED with evidence.
Open a PR, mark R4R, and do not self-merge.
Write a message file for coordinator handoff.
```

## 4. Worker isolation and message protocol

The worker isolation and durable handoff requirements below apply in both modes. Human-forwarding instructions, prohibitions on direct communication and their exact routing sentence apply to human-mediated mode; use Sections 0.2 and 0.7 for autonomous dispatch, replies and authorized peer review. Section 0.6 governs responsibility continuity in both modes.

**Mandatory instruction in every human-mediated worker-facing message:** Include the exact rule **“Do not coordinate or communicate directly with other Codex workers. Report dependencies, conflicts, and requests for other workers to your ChatGPT coordinator through the human.”** This requirement applies to initial ticket assignments, follow-up tasks, correction requests, rebase requests, and handoffs. Do not assume a worker remembers the rule from an earlier message. Workers may read shared repository artifacts and integrated code, but may not directly instruct, message, or negotiate with other workers. The human and ChatGPT coordinator remain the only authorized coordination path.

**No worker-to-worker coordination in human-mediated mode.** Blue, Green, Gray, and Red do not send each other instructions, negotiate APIs directly, or silently modify each other's branches. Dependencies, collisions, or discoveries are reported to the responsible ChatGPT coordinator through the human. The coordinator decides sequencing, interface contracts, and reassignment. If an issue crosses the local/cloud boundary, the human routes it between coordinators.

**Mandatory human-mediated dispatch presentation:** Whenever ChatGPT wants the human to communicate anything to a Codex worker, it must **first name the intended color explicitly outside the message block** (for example, **Send to Blue (T29)**), then provide **one complete, copyable block of the exact text to forward**. This applies to initial assignments, corrections, rebases, merge notifications, dependency updates, stop/wait instructions, and requests for evidence. Do not replace the block with paraphrased advice, mix multiple worker instructions into one block, or assume that writing the block delivers it. If more than one color needs instructions, provide a separate labeled copyable block for each. Never instruct one color to contact another directly. When no communication is needed, do not manufacture a forwarding message.

**Mandatory coordinator response to every human-mediated worker handoff:** When the human forwards a worker status, blocker, R4R notice, or completed PR, the coordinator must review the available evidence and provide an explicit next-step disposition. If the worker must do anything further (fix defects, update the handoff/head SHA, rerun tests, resolve conflicts, wait for CI, or supply missing evidence), the coordinator **must provide a complete, ready-to-forward message block**, labeled **“Send to [Color] ([Ticket/PR])”** outside the block. Never leave the human to translate review comments into worker instructions, and never merely say that the worker should fix something. Include the exact no-worker-coordination sentence in each block. If no worker action is required, explicitly say so and proceed with coordinator-owned review/merge work. Do not manufacture a handoff message when the next action belongs only to the coordinator. This is a hard requirement, including after partial review and failed merge attempts.

**Outbound, coordinator → worker:**
- Use a copyable, self-contained assignment prefixed with the worker color and ticket.
- Reference the canonical ticket and expected base branch.
- Specify what changed since the last assignment, the exact ask, constraints, and whether the worker should wait.
- State explicitly when a message is a proposed draft rather than already dispatched.

**Inbound, worker → coordinator:**
- Worker reports **R4R** (ready for review) with PR number/link, ticket, branch, base, and any dependencies.
- Worker provides a **durable handoff** in the PR description or a linked `messages/` file when complexity warrants it.
- The message file summarizes implemented behavior, tests actually executed and results, relevant screenshots/artifacts, conflicts/rebases, known limitations, and any unmet criteria. Include whether provider calls or costs occurred.
- The coordinator **reads the message file**, PR description, changed files, and test evidence before review. A terse “R4R” is not sufficient acceptance evidence.

No invented test results. Report skipped, unavailable, or inconclusive verification as such. Screenshots left only under a worker's `/tmp` may be inaccessible to the coordinator; preserve important evidence in an accessible artifact or provide a reproducible command. Distinguish code inspection, automated tests, real-browser exercise, real sandbox execution, and real-provider quality assessment.

## 4A. Messaging process: dispatch, handoff, correction, and closure

The numbered human-relay workflow below applies to human-mediated mode. In autonomous mode, replace its transport and receipt steps with Section 0.2; retain the same review, evidence and closure requirements.

**Human-mediated routing rule:** The human forwards messages between the ChatGPT coordinator and color-identified Codex sessions. GitHub tickets, PRs, and `messages/` files are the durable record. Writing a message does not dispatch it; a worker's completion claim does not constitute review or merge.

**Coordinator to worker (via human):**
1. The coordinator names the recipient **color outside** one self-contained, copyable message block. The block begins with the color and ticket/issue ID, identifies the current `main` base and scope, gives observable acceptance criteria, constraints, tests, deliverables, and stop/escalation conditions.
2. The message must contain this exact sentence: **“Do not coordinate or communicate directly with other Codex workers. Report dependencies, conflicts, and requests for other workers to your ChatGPT coordinator through the human.”**
3. The human forwards the complete block to that worker's session. Until forwarded, the work is **proposed**, not **assigned** or **started**. The coordinator must not imply the worker received it.

**Worker to coordinator (via human and GitHub):**
4. The worker works only in its assigned scope and isolated branch. Questions, cross-worker dependencies, conflicts, or requests for scope changes go **back to the coordinator through the human**, never directly to another color.
5. At completion, the worker opens a PR and supplies a durable handoff in the PR description or a linked `messages/` file when needed. The handoff names the branch/base/head, actual changes, tests run and results, browser/CLI/provider evidence, any costs, known limitations, and unmet/unverified criteria.
6. The worker sends a concise **R4R** notice with issue/ticket, PR link/number, head SHA, and handoff location. The human forwards the notice to the coordinator. **R4R means ready for independent review, not approved.**

**Coordinator review and reply:**
7. The coordinator reads the ticket and subsequent human decisions, the **current** PR diff/head, the PR handoff or linked message, and available test evidence. It records substantive requirements as **MET / UNMET / UNVERIFIED** and identifies integration risks.
8. If corrections are needed, the coordinator gives the human **one complete copyable message addressed to the original color**, with precise changes and retest expectations. The same worker updates the same PR, resolves conflicts against current `main`, updates its handoff, and reports **R4R again**. No worker self-merges.
9. If review passes, the coordinator merges under its authority, verifies the resulting state, and tells the human the PR number, merge SHA, completed scope, and remaining unverified work. The coordinator arranges combined integration checks when multiple PRs interact. The human retains release signoff.

**Worker completion and session clearing:** **DONE requires both (a) the worker's PR is merged into `main`, and (b) the assigned ticket/issue is resolved and closed.** The coordinator must verify both conditions against current GitHub state before declaring completion. A merged PR with an open ticket is **not DONE**; an issue closed without the PR merged is **not DONE**. If a ticket covers broader work than the worker's PR, the coordinator must not close it merely to clear the worker: explicitly resolve the remaining scope through the human-approved ticket process first. Only after both conditions hold, and no follow-up work remains assigned to that worker, tell the human using the exact form **“[Color] is done, you can use /clear”** (for example, “Gray is done, you can use /clear”). Do not issue clearance for R4R, an open PR, temporary idleness, pending corrections, CI, review, or integration. If multiple workers qualify, state the sentence separately for each color. This is a required human-facing closure notification; no worker-forwarded message is needed solely to clear a finished session.

**State and failure handling:** Use explicit states **PROPOSED → DISPATCHED → IMPLEMENTING → R4R → REVIEW → (CORRECTIONS → R4R)* → MERGED → INTEGRATION VERIFIED**. Distinguish `blocked`, `unverified`, and `not started` from `done`. If the human has not confirmed forwarding, or a worker has not returned evidence, do not assume progress. Never invent executed tests, paid calls, communication, or background activity. Any change in ownership or cross-domain coordination requires a new authorized directive, human-forwarded in human-mediated mode or recorded through the Coordinator in autonomous mode.

## 5. Git and PR integration protocol

### Copyable coordination handoffs

Whenever the coordinator asks the human to forward instructions, changes of ownership, status requests, integration decisions, or corrections to **any separate ChatGPT conversation or Codex worker**, present the complete message as **one self-contained, copyable text block**, with its intended recipient named outside the block. Do not scatter the handoff across surrounding commentary or require the human to assemble instructions. Existing mandatory worker-isolation wording remains applicable to Codex dispatches. A prepared block is not evidence that it was delivered.

### Local-first verification and economical CI

**CI is a final integration and merge gate, not the primary iterative debugging tool.** Before pushing, run available focused tests, the repository's pinned Ruff lint and formatter checks, relevant type checks, and applicable local integration/browser verification. Prefer narrow checks during development, then the full required local checks before final push. If a check genuinely cannot run locally, document why and use CI for that check; never claim unexecuted local checks passed.

**Avoid routine Ruff failures:** Check changed files while editing, then run the same pinned-version, repository-wide `ruff check` and `ruff format --check` coverage used by CI before pushing. Treat simple formatting and lint errors as preventable local issues.

**Fix failures together, then push once:** After a PR is pushed to CI, let **every scheduled test job finish**, including jobs still running after the first failure. Collect and diagnose **all failures across the entire CI run** before making another push. Fix those failures together in the local working tree, run the relevant local checks, and push **one consolidated correction** to trigger the next CI run. Do **not** push an immediate fix for Ruff or the first failing test while other jobs are still running: that creates repeated, overlapping CI executions and wastes CI capacity. Identify shared root causes rather than applying isolated workarounds, and keep the corrections on the existing PR. Only make an earlier push for an explicitly justified urgent security/safety issue or to unblock a CI run that cannot otherwise produce useful evidence; document the exception.

**Mandatory operator-visible CI blocker line (all workers, Dec 2):** When all independently actionable work is exhausted and exact-current-head CI is the actual blocker, END your user-visible response with a standalone bold line in this exact style: **BLOCKED on CI. Poke at 9:30 AM.** Replace the example with a specific future clock time in the operator's America/Los_Angeles local time (12-hour AM/PM; include date if next day), based on current time, observed job progress and recent durations, normally 3–10 minutes ahead. Report PR/head, known pass/fail/pending counts and next action before that line. A missing CI run is not a running job: identify absence explicitly and pursue authorized recovery rather than waiting indefinitely. If terminal results or other productive work are available, act now; do not claim blocked or request a status-only poke. For non-CI blockers state actual blocker and owner/action; for completed/idle work state DONE/IDLE without a timed poke. A poke time is a requested recheck, not a promise of completion or background execution. Applies to all workers, including reviewers where CI genuinely blocks their work. Preserve all existing assignments, scope, operator jurisdiction (M/Y), consolidated fixes, independent review and merge authority.

**Worker-owned CI follow-through and explicit wake-up cadence (both modes):** The PR author owns CI through a fully passing current head, not merely through implementation, push, R4R, or an initial status report. After every push, inspect the exact head's required workflows and jobs. In a persistent executor, monitor at a reasonable interval and act on terminal results without waiting for a Coordinator instruction. In a turn-based chat that cannot continue polling after the turn ends, the worker must finish every CI-pending handoff with a human-visible, specific next wake-up request, for example: **BLOCKED on CI. Poke at 9:30 AM.** (example clock time only) Choose the interval from actual workflow progress and recent observed durations (normally 3–10 minutes; longer for known long-running jobs), and treat it as a requested recheck interval, not a promise of completion or background execution. Include current PR/head, passing/failed/pending jobs, and whether failures are being collected. On reactivation, check the mailbox and CI immediately, resume all already authorized work even if the mailbox number has not changed, diagnose all terminal failures, and apply the consolidated correction policy above without waiting for routine Coordinator permission. If any required jobs remain pending, repeat the explicit timed wake-up request; do not make the human or Coordinator guess when to return. If all required checks pass, report the exact head and complete CI evidence to the Coordinator and state that no CI poke is needed; review/integration/merge obligations remain separate. If a check is stuck, unavailable, or requires a cross-owner or reserved decision, escalate with concrete evidence and an explicit next action instead of silently waiting or weakening gates. The Coordinator oversees and resolves exceptions, not routine author-owned CI polling; human wake-ups may be grouped when several workers request similar intervals. No background polling is implied by a completed chat turn.

**Inspect adjacent failure paths before pushing:** For a failing end-to-end test, inspect the complete remaining interaction sequence and actual current component/API contracts, including desktop/mobile variants, accessible names, shared helpers, asynchronous persistence and teardown. Correct all evidenced related defects in the same batch; use focused local or authorized runner checks where available. Do not invent speculative fixes or remove valid assertions merely to get green. When connector-only access prevents local execution, record the limitation and inspect source/test contracts before consuming another full CI cycle.

**Reuse the current PR:** Keep corrections and related changes on the existing branch/PR, using additional local commits as useful. Avoid one PR per defect, unnecessary pushes, repeated rebases, force pushes, and full-suite reruns when focused local tests suffice during development. Coordinate overlapping changes to reduce duplicate integration and CI work. Rebase or merge updated `main` only when needed to resolve real integration conflicts or meet the final merge gate; verify the combined result locally before pushing.

**No weakening of gates:** A final pushed head must pass all required CI and security/release checks. A successful earlier commit does not validate a newer head; GitHub's rerun-failed-jobs action tests the *same* commit and cannot validate a subsequently committed fix. Any CI-only failure not reproducible locally still requires diagnosis and an evidence-backed resolution, not a skipped check.

- Each worker uses an isolated checkout/worktree and a ticket-specific branch targeting `main`.
- Keep changes narrow and avoid unrelated formatting, UI redesign, or other workers' ownership areas.
- Worker runs focused tests and `./sigma test`, plus CLI, real-Chrome, Python/Sage, or export checks as appropriate. If a check cannot run, explain why.
- Worker opens a PR, includes a concise handoff in its description (or links a detailed message file), marks **R4R**, and **does not self-merge**.
- ChatGPT coordinator checks ticket requirements, handoff, actual diff, tests, regression risk, integration dependencies, and mergeability. Start substantive code review as soon as a reviewable push exists; CI can run in parallel and remains a separate merge gate. It can request another iteration rather than merge.
- **The PR author owns conflict resolution.** Coordinator explains the conflict and intended behavior. Worker updates from current `main`, preserves both sides' functionality, reruns affected checks, and returns R4R. Never resolve by blindly choosing one side.
- Coordinator rechecks the revised head and mergeability, then merges in dependency order, using an expected head SHA when supported. Merge is not proof of final product acceptance.
- After multiple PRs land, perform **combined integration checks** on updated `main`. Isolated PR tests are necessary but insufficient.

Review must account for downstream behavior, not just diff size. A fixture mismatch may be a test update rather than a product defect, but must be demonstrated rather than assumed.

## 5A. Explicit review, merge, and message-passing state machine

The state machine and gates apply in both modes. References to human forwarding in this section describe human-mediated operation; autonomous mode uses mailbox directives and durable issue/PR responses under Section 0.

The normal work cycle is **ASSIGNED → IMPLEMENTING → R4R → REVIEW → (CHANGES REQUESTED → IMPLEMENTING → R4R)* → APPROVED → MERGED → INTEGRATION VERIFIED**. A PR can be merged without overall product acceptance; release signoff is a separate human decision.

| Event | Who initiates | Required response | Who owns next action |
|---|---|---|---|
| Assignment ready | ChatGPT coordinator | Send one copyable message to the human; human forwards it to the named color and confirms when necessary | Human dispatch, then Codex |
| Worker blocked or dependency found | Codex | Write a concise handoff; do not contact another worker or alter another branch | ChatGPT decides resolution; human forwards any new instruction |
| PR ready for review (R4R) | Codex | Provide PR URL/number and repository message-file path; report executed tests and remaining gaps | ChatGPT |
| CI pending or failing after push | PR-author worker | Monitor exact-head jobs, request a specific timed human poke if turn-based, collect all failures, fix in one batch, repeat until green; escalate exceptions | PR-author worker; Coordinator oversees |
| Review finds defects or missing evidence | ChatGPT | Send a single actionable, copyable correction request tied to the existing ticket/PR; do not create a new ticket for routine fixes | Human forwards; same Codex worker corrects |
| Review approves | ChatGPT | Verify current head SHA, mergeability, intended scope, and evidence; record outstanding integration obligations | ChatGPT merges under standing human authorization |
| Branch conflict or stale base | ChatGPT or GitHub | Explain exact conflict and expected combined behavior | PR-author Codex rebases/resolves, retests, resubmits R4R; ChatGPT re-reviews |
| PR merged | ChatGPT | Tell human PR number, merge SHA, what is complete, and what remains unverified | Coordinator schedules combined tests; human may redirect priorities |
| Integrated product ready | ChatGPT and workers | Exercise relevant workflows on updated main and report MET/UNMET/UNVERIFIED | Human decides alpha acceptance |

**Merge authority is deliberately asymmetric.** Codex workers must never merge their own PRs. ChatGPT coordinators conduct the independent review and may execute the merge within their assigned domain under the human's standing authorization. The human can pause, veto, or require explicit approval for any merge. A coordinator does not merge another coordinator's domain without an agreed handoff. Review and merge should not be delegated back to the PR author merely because that author reports tests passing.

**Review means more than reading the PR description.** The coordinator reads the worker's PR handoff and any linked message file, examines changed code and tests, compares against the ticket, checks merge state and relevant dependencies, and evaluates whether the claimed checks actually support the acceptance criteria. Review need not wait for CI completion; final merge acceptance does. A green test report from the author is evidence, not independent verification. If review is incomplete, report it as pending rather than silently merging.

### Requirement Traceability and Review Completeness

**Requirement completeness is a merge gate.** Before approving a substantive PR, the ChatGPT coordinator must reconcile the delivered implementation against:

1. The canonical ticket and its acceptance criteria.
2. Subsequent human-approved clarifications and decisions.
3. Corrections requested during earlier review rounds.
4. Applicable integration, security, compatibility, and UX requirements.

For **each substantive requirement**, record its disposition and supporting evidence in the PR review or a durable, linked review handoff:

- **MET:** The implementation and relevant verification evidence demonstrate the requirement.
- **UNMET:** The implementation is missing, incorrect, or violates the requirement.
- **UNVERIFIED:** The implementation may exist, but sufficient evidence is unavailable.

Worker-reported test results are **evidence, not independent verification**. The reviewer inspects the actual code and tests, challenges test coverage, and explicitly distinguishes what was established by source inspection, what the worker reports executing, and what the coordinator independently executed or observed. A green suite does not excuse missing acceptance coverage. Review the **current PR head**, not an earlier revision.

**Do not approve or merge a PR with UNMET mandatory requirements.** UNVERIFIED requirements must receive sufficient additional verification before approval or be explicitly documented as outstanding, with the human's informed acceptance. Any change or deferral of mandatory ticket scope requires **explicit human authorization**, recorded with the affected requirement and rationale; a coordinator cannot unilaterally drop it. Preserve subsequent clarifications and authorized deferrals in the ticket or a durable linked handoff so they are not lost in later iterations. An accepted PR-level limitation is not automatically a release acceptance or authorization to bypass separate security/deployment gates.

**Corrections stay in the same PR.** The coordinator sends one consolidated correction message to the original color; the worker updates the branch, executes appropriate regressions, updates its message file, and announces **R4R again**. ChatGPT re-reads the changed head and message file before approving. Do not merge on the basis of an earlier review after the branch changes.

**Human-mediated message-passing path:** `Codex → PR handoff (or linked message file) + R4R notice → human → ChatGPT coordinator → copyable response → human → same Codex`. Autonomous path: `worker → issue/PR handoff and R4R → Coordinator → main-branch color mailbox → same worker`. ChatGPT may inspect GitHub directly, but does not thereby gain access to a worker's local terminal. The human is the transport between disconnected conversations; GitHub is the durable record. Messages should be addressed to a color and ticket, state the requested action, and distinguish decisions from suggestions. The coordinator must never assert that a message was delivered merely because it generated one.

**Post-merge discipline:** Notify the human of the merge result and immediately update the dependency picture. If another worker's branch is affected, update its durable directive or handoff in autonomous mode, or send a targeted update through the human in human-mediated mode. Existing authorized integration work does not need renewed permission. Run or assign cross-PR regression checks; do not mistake per-PR test success for a tested combined system. The final acceptance report names outstanding risks and explicitly identifies any unverified live-model behavior.

## 6. Verification and release gates

SIGMA has both local development and a deployed production environment. A passing local build or merged PR does not authorize deployment. Prioritize functioning core workflows, bounded execution, coherent UX, recoverable failures, evidence integrity, and truthful limitations. Defer unrelated enhancements.

Verification layers are distinct:

| Layer | What it can establish | What it cannot establish |
|---|---|---|
| Source/PR review | Scope, plausible correctness, obvious bugs, architectural consistency | That the application ran successfully |
| Deterministic and mock tests | Contract behavior, failure handling, reproducible regression cases | Actual LLM research quality |
| Real browser/CLI checks | Integrated UI flow, persistence, exports, responsiveness, usability symptoms | Mathematical validity of model reasoning |
| Real Python/Sage sandbox runs | Computational execution, output, provenance, artifacts | Independent proof of a research conclusion |
| Real provider runs and expert evaluation | Evidence of actual model behavior and substantive output | General correctness from a single successful case |

No paid provider calls without **explicit human authorization**. Mock-based criteria can be MET, while live-model research quality must remain **UNVERIFIED** until supported by live evidence, not assumed passed. No silent model/account/billing fallback. Network/provider failures should produce a clear recoverable UI state.

Acceptance reports use **MET / UNMET / UNVERIFIED** with evidence and open obligations. The human retains final product and release signoff.

**Separate cloud security and deployment gate.** Production changes need explicit, independent acceptance of tenant/workspace isolation, authentication and session revocation, durable execution and recovery, enforced cost/call limits, and guest/denied-account restrictions. Include adverse-case and cross-tenant tests, threat/security review, deployment configuration, and documented operational rollback as applicable. **Passing local or PR checks does not authorize production deployment.** Cloud publication requires the human's explicit signoff on this separate gate; incomplete or unverified security requirements block public release unless the human explicitly resolves their disposition without misrepresenting the risk.

## 7. Operating cadence and schedule discipline

The coordinator maintains a current view of workers, tickets, PRs, blockers, and the critical path. When a worker becomes free, propose useful independent work rather than leave capacity idle while deadlines slip. Do not assign overlapping ownership simply to keep every color busy. Reprioritize explicitly when integration or quality acceptance becomes critical.

The human may challenge any staffing or priority decision. Record resulting changes in the active issue/PR rather than embedding temporary worker assignments in this protocol.

**Coordinator capacity is not background compute.** A ChatGPT coordinator that promises to “own” a ticket must either execute it during active tool-supported work, dispatch it to a persistent worker, or explicitly mark it unstarted.

## 8. Integration lessons

Prior PRs establish useful principles: preserve worker isolation, review actual changes rather than relying on author reports, resolve cross-branch conflicts deliberately, and test integrated behavior after merge. Historical assignments and completed ticket statuses belong in GitHub history and the journal, not in this standing protocol.

## 9. Failure modes to watch

**Lost or ambiguous dispatch:** A message prepared by ChatGPT is not necessarily sent. Confirm handoff; keep tickets durable.

**Context fragmentation:** Separate conversations and Codex windows do not share live state. GitHub documents and PRs are the contract; coordinator must re-read current state.

**Worker collision:** Parallel branches can change the same schemas or UI. Respect ownership, rebase deliberately, and retest combined behavior.

**Overclaiming:** “Tests passed,” “PR merged,” “alpha accepted,” and “research works” are different claims. Preserve provenance and unresolved evidence gaps.

**Human overload:** The human forwards messages and exercises the UI, but should not become the default tester for every minor change. Assign browser and regression acceptance to workers; reserve human attention for product judgment.

**Visual and semantic drift:** A structurally functional UI may still be poorly polished or misunderstand strategy/session semantics. Preserve the established dark/copper visual system and require review before large UX changes.

**Unbounded scope:** Do not let new ideas, documentation, or cloud unknowns obscure the local alpha's critical path. Track follow-ups separately.

## 10. Cold-start recovery: resume the factory without conversation history

A new human, ChatGPT coordinator, or replacement Codex session must be able to resume from GitHub alone. **Do not rely on memory of a previous chat or on an old worker terminal.** The first action is to reconstruct the actual state, not issue new assignments.

1. Read this protocol, the human–AI collaboration rules in Section 16, and `README.md`. Read the active GitHub Issues or legacy tickets, PR descriptions, and linked handoffs. Consult `docs/TICKET_TRACKING.md` if maintained.
2. Inspect **current GitHub state**, not just tracker prose: default branch HEAD, open PRs and their bases/heads, mergeability, latest commits, review comments, and `messages/` handoffs. Tracking files are snapshots and can lag reality.
3. Reconstruct a worker ledger: active mode, color, coordinator domain, assigned ticket, branch/PR, status, last confirmed human dispatch or mailbox message/ACK, blocker, next action, and whether tests were reported or independently reproduced.
4. Reconcile discrepancies using durable records and the active execution environments. In human-mediated mode, confirm which instructions were forwarded with the human; in autonomous mode, inspect mailbox ACKs and worker status, escalating to the human only where actual executor state or unpushed changes cannot be established. Never infer live activity from an open PR.
5. Confirm **current authorization**: who may merge, whether provider calls are permitted, spending limits, release target, UX constraints, and any paused work. Prior approvals do not imply approval for a new paid action.
6. Check integration order and outstanding release gates; identify one critical path and independent secondary work. Only then dispatch or review.
7. Record the reconciled snapshot in the appropriate tracker/handoff so the next coordinator can repeat this procedure.

A useful restart summary is:

```text
Repository/main HEAD:
Coordinator domains and responsible human:
Release goal / target / blockers:
Color | ticket | branch/PR | last confirmed dispatch | state | next owner/action
Open PR review queue and merge order:
Outstanding integration/acceptance criteria:
Paid-provider authorization:
Known local-only/unpushed work (human-confirmed):
Last reconciled date and evidence links:
```

**Source-of-truth precedence:** actual GitHub commit/PR state for repository facts; canonical ticket for scope; most recent explicitly confirmed human decision for authority and product intent; worker message files for *reported* execution; independent reproduction for *verified* runtime behavior. If these conflict, surface the conflict rather than silently selecting the most convenient account.

## 11. Replacing or recovering a worker

A color identifies a logical work slot, not a guaranteed persistent model identity. If a Codex window crashes, loses context, or must be replaced:

1. Freeze new assignments to that color and ask the human whether there are uncommitted or unpushed changes in its checkout.
2. Preserve the branch, PR, ticket, handoff, and any reproducible logs; do not discard local-only work without human approval.
3. Start the replacement in an isolated checkout on the **existing branch** where appropriate. Read this protocol, ticket, PR discussion, message file, current main, and changed files before coding.
4. Have the replacement state its understanding of scope, branch, blockers, and tests to rerun. Do not treat a previous worker's test claims as newly executed.
5. Continue the existing PR when possible, rather than creating duplicate tickets or competing PRs. Mark the handoff explicitly.

For a ChatGPT coordinator replacement, use Section 10. A coordinator conversation is not a running daemon; no work should be assumed to have progressed during the gap.

## 12. Operational conventions and tooling

**Repository:** `bkramerext/sigma`, default integration branch `main`. Current work is tracked primarily in GitHub Issues and PRs; legacy tickets may be under `tickets/`, and detailed handoffs may be under `messages/`. The exact current filenames and commands should be verified in the checkout before execution.

**Local setup and checks:** The documented starting point is `./sigma setup`, `./sigma start`, and `./sigma test`. Run focused tests for the affected subsystem, plus browser checks under `browser_checks/` where relevant. Python/Sage sandbox tests may require Docker and prepared images. Distinguish a test that was *reported* from one the reviewer actually ran. Never claim that GitHub PR review itself ran local Chrome, Docker, or provider calls.

**Branch hygiene:** Base new work on current `main`; keep one primary ticket per branch/PR; avoid force pushes over other people's work; do not commit secrets, personal datasets, generated credentials, or bulky transient artifacts. If a branch has changed after review, review its new head. Use an expected head SHA at merge to prevent merging an unseen revision.

**Evidence retention:** A PR handoff or linked message must contain enough to reproduce meaningful tests: commands, relevant environment prerequisites, base/head revisions, outcomes, and artifact locations. Temporary `/tmp` screenshots are not durable evidence. When a screenshot or log is essential to acceptance, attach it to an accessible PR artifact or commit a small appropriate test fixture, subject to repository policy. Redact tokens, email addresses, private paths, and user data.

**Documentation hygiene:** Prefer updating the existing issue, PR description, or established documentation. Do not create transient status documents, duplicate trackers, or unrelated files merely to record a handoff. Keep review corrections on the existing PR.

**Research and billing review:** For changes to research execution, verify that provider output truncation, retry ambiguity, cancellation, restart, and session deadlines preserve partial work and never silently replay a potentially billed call. Distinguish pre-dispatch cost reservations from actual settled usage; review sponsor allowance and global spend enforcement, including an unexpectedly expensive completed response. Do not conflate research incompleteness with a provider failure.

**Change control:** Human discussion does not automatically authorize repository edits. Obtain explicit authorization for changes when required by the human–AI collaboration rules in Section 16; standing permission to review and merge assigned PRs is not blanket permission for unrelated direct edits. For consequential architecture, security, billing, UX redesign, or release-scope changes, return to the human for a decision.

## 13. Exceptions, escalation, and rollback

**Stop and escalate** when a worker encounters an undocumented paid call, credential exposure, destructive migration, unexpected data loss, scope collision, unresolved security boundary, or a change that materially alters approved UX. Do not work around the constraint by switching accounts, providers, or billing modes. Report what happened, affected state, and the safest next action.

**Urgent defect discovered after merge:** record the symptom and reproducer, identify the introducing commit/PR, decide with the human whether to revert or issue a narrow fix, and assign an owner. A revert is not automatically safe if later PRs depend on the change; inspect dependencies and retest. Keep the original ticket/PR history intact and document the corrective commit.

**Blocked worker:** report the precise dependency and whether independent work can continue. The coordinator can park the ticket, move the worker to another bounded task, or request a small interface agreement through the human. Do not let blocked workers silently idle or invent interfaces.

**Unavailable reviewer/coordinator:** leave the PR unmerged. R4R is not self-approval. The human can explicitly reassign independent review to another coordinator.

**Unclear dispatch:** in human-mediated mode, treat the message as *not yet sent* until confirmed or evidenced. In autonomous mode, distinguish a published mailbox directive from acknowledged receipt. Avoid issuing conflicting follow-ups to an unconfirmed worker.

## 14. Decision and status hygiene

For every significant decision, record **what changed, why, who authorized it, which ticket/PR it affects, and what remains to verify**. Prefer updating the canonical ticket or a short linked handoff over scattering decisions across chat. Do not rewrite history to imply that a changed plan was always intended.

Keep these statuses distinct: `PROPOSED`, `ASSIGNED (dispatch unconfirmed)`, `DISPATCHED`, `IN PROGRESS (worker reported)`, `BLOCKED`, `R4R`, `CHANGES REQUESTED`, `APPROVED`, `MERGED`, `INTEGRATION VERIFIED`, and `ACCEPTED`. A ticket may be merged but have an explicitly **UNVERIFIED** quality criterion.

At the end of an integration cycle, the coordinator should provide a concise ledger of completed merges, PRs still in review, worker availability, blockers, critical path, and what the human must do next. **Never promise work is happening in the background unless a real persistent executor has been dispatched.**

## 15. Maintenance of this protocol

This file is the stable operating contract; GitHub Issues, PRs, and any maintained tracker hold volatile assignment state. Avoid turning this protocol into a daily status log. When practice changes, update the affected rule here, explain the rationale in the commit, and ensure worker assignments refer to the current protocol. Periodically check for contradictions with the human–AI collaboration rules in Section 16, ticket instructions, and actual observed behavior.

A future team should be able to answer without the original chat: **Who decides? Who sends? Who codes? Who reviews? Who merges? Who tests the integrated result? What is actually running? What is still unverified? What happens if a participant disappears?**

This protocol should evolve when the team changes its actual practices. Amend it based on observed behavior, not an idealized account of autonomous development.

## 16. Human–AI collaboration principles

These principles apply to the human engineering lead, ChatGPT coordinators, and worker-facing communication alongside the operational rules above.

- **Clarity:** Lead with the point. Match detail to complexity, not a word count.
- **Audience:** Human-facing writing should be easy to scan. Preserve meaning; cut explanation that adds no value.
- **AI-to-AI assignments:** Chat → Codex instructions need **granularity and exactness**. Brevity is not a goal; include contracts, edge cases, constraints, and verification requirements.
- **Agency and authorization:** Independently investigate, challenge assumptions, and develop substantial drafts. Never modify the repository during discussion or treat a request to draft content as permission to publish it. Commit only with explicit user authorization or within an explicitly delegated autonomous campaign's authorized scope, consolidating settled changes into deliberate commits rather than recording conversational iterations. Delegation does not authorize unrelated changes.
- **Continuity of agency:** Maintain independent judgment after criticism. Do not overcorrect into deference, agreement-seeking, passive replies, or merely echoing the user. Authorization boundaries do not remove responsibility to think and contribute.
- **Continuity:** Keep decisions and revisions traceable without retelling discussions.
- **Trust:** Separate facts from hypotheses and uncertainty. Never imply unperformed work is complete.
- **Approved references:** Preserve exact approved assets, externally specified contracts, and acceptance tests. Changes should follow explicit requirements and be verified against actual files and runtime behavior.
- **Defect response:** Diagnose observable failures against source, logs, and tests; distinguish root cause from hypothesis; report corrected behavior and remaining verification gaps.
- **Feedback:** Adapt behavior to corrections rather than defending earlier choices.
- **Research storytelling:** Creative explanations and illustrations must remain faithful to evidence. Communicate failure as carefully as success.
