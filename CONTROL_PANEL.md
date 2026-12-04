# Coordinator control panel

**Purpose:** durable recovery and incremental improvement of the interactive ChatGPT control panel used by the SIGMA Software Factory. This is a specification of the operator-facing conversation experience, not a new SIGMA application screen. It does not change the factory's authority, worker cap, review, CI, paid-call or release policy. See [Software Factory](docs/SOFTWARE_FACTORY.md), especially §§0.2–0.6, and [AGENTS.md](AGENTS.md).

## 1. What the panel solves

The human engineering lead should not have to become a task dispatcher or status-copying bot. Worker conversations are turn-based: an idle worker may have unfinished assigned work, while a worker with green CI may be done with implementation but still need review or integration. The Coordinator makes engineering decisions, maintains the durable ledger, and tells the human which conversations actually need waking. The human's idle and poked reports are scheduling signals, not changes to scope or authorization.

The panel is an interactive snapshot embedded in the Coordinator conversation. It is rebuilt from current repository evidence on each activation. It is not live telemetry, a background scheduler, a substitute for GitHub or a mechanism to remotely wake a different worker conversation.

## 2. Recovery inputs and precedence

On a replacement Coordinator conversation, read this file and the factory protocol, then recover the active campaign from its canonical issue, current operator instructions, authorized colors and each `messages/<color>.txt` on main. For the December 4, 2026 ONP campaign, #1199 is the empirical paper stabilization tracker; #1133 tracks manual acceptance. These are examples, not hardcoded defaults for future campaigns.

For every active color, reconstruct:

- current assignment and ticket, directive/message number, ownership and latest ACK;
- branch, PR number, exact candidate head, author, open/merged state, mergeability;
- independent review owner and exact reviewed head, material findings and disposition;
- required CI workflows and their actual states at that exact head (including individual failing jobs/shards where needed);
- dependency/merge order, blocked work and its unblock event;
- last operator-reported execution state (idle, poked, running or unknown), kept separate from engineering progress;
- next feasible action and whether the human must wake that conversation;
- whether implementation, integration and empirical/production acceptance have been established.

Use the dedicated PR query rather than assuming a generic issue search accurately filters PRs. Use exact current-head workflow evidence; the PR body is not CI truth. Worker issue/PR comments and mailbox directives establish assignment/receipt, not proof of execution. The latest applicable operator direction governs scheduling; durable GitHub evidence governs code/CI/merge claims. Never infer that an old mailbox assignment is active if the worker has since reported completion or been released.

If a repository read fails, show the specific unknown or stale field and keep prior evidence explicitly timestamped. Do not convert missing access, no workflow run, cancellation, or an unacknowledged directive into a pass or an active worker.

## 3. Panel composition

Keep the panel compact, stable and useful at a glance. Use ordinary conversational headings, concise cards, readable rows and explicit text alongside color; do not rely on color alone.

1. **Header:** Coordinator, active campaign, snapshot timestamp in the operator's local timezone.
2. **Summary:** up to three high-value metrics (e.g. open PRs, merge-ready PRs, campaign acceptance metric). In ONP, latest actual paper score may be useful. Show the denominator and scope of any CI aggregate. Do not imply that a score change establishes causation.
3. **Worker table:** one row per authorized color with a consistent color marker, name/letter, current assignment and linked issue/PR where known, engineering status, CI/review status when useful, and next wake action. Preserve familiar color identities and ordering. Keep retired/released colors visibly separate from workers with active assignments if the roster is large.
4. **Merge queue:** PR link, exact head (short SHA for display; full SHA for actual operations), successful/required CI count, pending/failing checks, review status, prerequisite, next owner/action. A single selected PR may have an expanded per-workflow checklist. Recently merged changes may remain visible for one snapshot to show tangible progress.
5. **Next wake:** prominently state the exact worker letters that need waking now, not a generic request to poke everyone. Distinguish review-critical and dependency-critical workers.
6. **Evidence/limitations:** note blocked empirical checks, failed tool operations, unverified claims, and changes actually made this activation.

The original December 4 panel used a progress bar beside each worker. Bars are optional and are qualitative estimates unless an explicit measurable denominator exists. Label estimates as such; use named milestones rather than false precision whenever possible. An example milestone progression is assigned → implementation → PR open → review/CI corrections → merge-ready → merged. A released or standby worker has no active completion denominator and should not be shown as 100% complete. An assessment delivered does not imply all issues from that assessment are resolved. An unresolved source acquisition problem can have a completed engineering increment but still requires separate empirical disposition.

## 4. Interactive behavior

The working panel has one selectable row per worker and a small set of action controls. Selection is local to the displayed snapshot. It affects the next operator report only, not GitHub state. Provide an ordinary text fallback for any client that cannot display controls.

| Control | Observable behavior |
|---|---|
| Worker checkbox | Toggle that worker in the selection; maintain the selected count and all dependent controls. |
| Select due | Select exactly those workers with an actionable wake recommendation in this snapshot. |
| Clear | Deselect all workers. |
| Idle | Submit a new conversational operator report such as `OCPI idle` for the selected letters. |
| Poked | Submit a new conversational operator report such as `OCPI poked` for selected letters. This means the operator reports having woken them; the control does not wake the workers itself. |
| All idle | Submit `all idle`, applying to the known current roster. |
| Refresh / merge | Submit `Refresh control panel, check CI and merge eligible PRs`; the next Coordinator turn reconciles and acts under existing authority and gates. It grants no waiver or new merge authorization. |
| Optional compact group shortcut | For the currently recommended group, submit the equivalent report (e.g. `OCPI poked`). Label it with the actual group. |

Initialize selection to due workers, not all active workers. Use stable letter order, no duplicates, and disable selected-group report controls when selection is empty. Clearly distinguish **Poke O C P I** (an instruction to the human) from **Poked OCPI** (a report after the human has actually activated the workers). Never label a report control as if it remotely launches worker execution. Do not silently report a poke merely because a checkbox was selected. The older panel included both a selectable full roster and a compact group shortcut; prefer keeping the full selectable roster on routine refreshes.

Each report starts a fresh Coordinator turn. The next panel may have different recommendations because it is based on new evidence. Old panels are historical snapshots, not authoritative current state. If an old panel produces a stale report, reconcile against current roster/assignments rather than replaying stale actions.

**Operator shorthand:** `CP` means control panel. `Give CP` requests the full refreshed interactive panel and normal every-turn reconciliation/eligible integration, not just a static status report. `MQ` means merge queue; `Give MQ` requests the refreshed PR/CI/review/dependency queue and eligible merges, without the full worker table.

## 5. Every-turn decision loop

1. Parse the operator's report (case-insensitive color letters, grouped letters, `all idle`, `poke`, etc.). Preserve unspecified execution states; do not infer a running worker from a mailbox commit. An idle report means inactive at the moment reported, not a failed ticket or a request to reassign.
2. Fetch current open PRs, latest relevant worker replies and mailbox heads. Refresh exact-head CI and review evidence; gather actual failures, not guesses. Inspect relevant merged PRs and tracker state where necessary.
3. Decide what can be done now: merge qualifying independent PRs, dispatch new independent reviews promptly, resolve dependencies, issue consolidated correction instructions, or assign authorized independent queued work to released workers. Do not wait for a status-only poke when the Coordinator can act.
4. Write specific directives to the current main-branch mailboxes using compare-and-update against their current content version, retaining historical directives in Git history, not in the live mailbox body, and avoiding unrelated changes. Respect one owner/branch/PR and safe handoffs. Record actual successful writes; on conflicts, refetch and reconcile. A directive being available is not evidence of worker acknowledgment or execution.
5. Keep review and CI moving independently. Send a reviewer the exact candidate head, acceptance risks and scope. The current campaign prefers one consolidated independent review (Indigo first); handle changed-head delta verification and newly discovered material issues under the factory protocol. Collect all terminal CI failures plus review corrections for one corrective push per owner; diagnose failures while awaiting other jobs if feasible, without premature fragmented pushes.
6. Merge only when the actual current head, required CI, independent review/disposition, acceptance evidence, mergeability, dependency order and authorization are all satisfied. Supply the expected full head SHA. Confirm the actual merge result; update issue/acceptance state according to evidence. A merged PR is not a deployed or empirically accepted change.
7. Recompute next wake recommendations. A worker reported idle with useful assigned work should be marked NOW; a worker already reported running generally needs no wake. A CI-blocked worker needs a wake only when actionable results arrive or a grounded recheck is due. A released worker should not be woken unless newly assigned.
8. Render the updated panel and briefly identify what changed, what was actually accomplished and remaining limitations. If useful action has been taken, say so explicitly rather than reporting a plan.

## 6. December 4, 2026 worked example

Historical snapshot, not current status:

- Yellow #1230 / PR #1234 restored the global activity favicon through paper scoring. Exact head `d8649985d3e7640d845f0d400c224bf5c58998c7` had eight successful workflows and Indigo's independent review was clear. Coordinator merged the expected head, receiving merge SHA `c52e9385f29163fa6ee5bee0302150486c31c1fd`. Production confirmation remained outstanding.
- Orange #1231 / PR #1235 addressed executive-brief truncation; initial exact-head CI had 5/6 successful workflows (SIGMA verification failed).
- Cyan #1232 / PR #1236 addressed named evidence-register references; initial exact-head CI had 4/6 successful workflows (Ruff and SIGMA verification failed). Its renderer revision 9 depended on Purple's revision 8.
- Purple #1233 owned the orphan table-evidence annotation page defect; no PR was visible in that snapshot.
- Indigo received a consolidated review assignment for Orange and Cyan. Orange and Cyan received instructions to investigate and batch CI and review corrections. Purple received a directive to advance the prerequisite.
- Green completed a scoped import-recovery increment, but automatic retrieval and actual manual import were not established. No speculative follow-up was assigned. Blue had provided empirical assessment; Magenta had been released from its earlier implementation after a safe handoff.

For an operator report `all idle`, the Coordinator first checked the actual PR/review/CI evidence, merged the already-cleared Yellow candidate, then issued new mailbox directives and recommended **Poke O C P I**. The human did not need to determine who should review, diagnose CI or merge. The panel included the merge confirmation and remaining work.

## 7. Recovery checklist for a new Coordinator

- Identify the active campaign and its latest authorization, worker roster and reserved decisions; do not resurrect an obsolete roster from this example.
- Read this file, AGENTS.md, the factory protocol, campaign issue and current mailboxes.
- Recover exact PR heads, reviews, CI, worker replies and dependencies. Ask for missing human-only information only where essential.
- Perform immediately available authorized actions. Do not treat reconstructing a panel as a reason to postpone an eligible merge.
- Recreate the header, metrics, selectable worker table, merge queue and due-group actions. Where interactive controls are unavailable, give the same status and copyable report strings.
- State that current worker runtime state is operator-reported; never represent the panel as a live monitor.
- Resume the normal every-turn loop.

## 8. Improvement process and acceptance checks

This is a living document. When the operator approves a useful panel interaction or the Coordinator learns a failure mode, record the specific behavior, reason, constraints and recovery guidance here. Keep the examples historical; do not turn this file into a volatile status journal. Use tickets/PRs/mailboxes for active status. Keep changes small and compatible with existing reports.

Before declaring a panel revision successful, check these scenarios:

- no open PRs, all workers released: no unnecessary wake or merge instruction;
- selected subset, deselect all, select due: correct count, report letters, empty selection behavior;
- all idle with a green reviewed PR: merge immediately if authorized and verified, not merely recommend a merge;
- green CI but review pending: dispatch review, do not merge;
- failing or cancelled CI, missing run, or a newer head: show exact blocker and do not borrow earlier green results;
- dependent PR is green before its prerequisite: retain explicit merge ordering;
- new assignment committed but no ACK: distinguish dispatched from running;
- stale panel report, worker release or reassignment: reconcile current ownership and avoid waking or directing the wrong worker;
- missing repository access: mark unknown/stale, preserve useful fallback, no invented status;
- browser/client without interactive controls: equivalent text table and copyable action phrases remain usable;
- operator reports poked: treat it as scheduling feedback, not a new work assignment or proof of progress;
- production/empirical result not observed: distinguish code merged from actual acceptance.

### Required worker thinking effort and escalation (operator guidance)

All workers must use High thinking. Medium is not an acceptable default or a setting to retain until poor performance is observed. This is the operator's explicit requirement for every worker color, including reviewers, and applies at initial launch, replacement and recovery. Remind the operator of this requirement when starting or replacing a worker; the Coordinator cannot inspect or change another conversation's actual thinking setting, so do not claim it has been enforced without operator confirmation.

If a worker repeatedly misses actionable directives, fails to acknowledge assignments, or yields without completing feasible work, promptly alert the operator and identify the worker and concrete behavior. Check that the worker is set to High; Medium thinking is a frequent cause of poor follow-through in the operator's experience, not a verified diagnosis from silence alone. Distinguish genuine CI/dependency/tool blockers from avoidable incomplete work. Do not downgrade the requirement to a recommendation or describe a worker as merely a candidate for High. Do not automatically reassign or repeatedly request unproductive pokes.

### Mailbox lifecycle and campaign closeout

Live mailboxes are authoritative current instructions, not append-only transcripts. Preserve all still-active obligations and canonical references when replacing superseded directives, use a monotonic message number and current content SHA, and rely on Git history for archived instructions. Target under 1,000 tokens per worker; do not prepend contradictory CURRENT or WAKE directives. Maintain exactly one effective wake disposition. At campaign PR integration closeout, after verifying all PRs are merged and no open campaign PR remains, replace all worker mailboxes with a concise standby directive (no active assignment; preserve local work; no deployment or paid calls; mandatory High thinking; read current mailbox on activation). Confirm all writes and preserve the previous Git blob reference. PR integration is not proof of empirical acceptance. Operator explicitly authorized this reset on 2026-12-04. Do not erase live assignments mid-campaign; any outstanding obligations must be preserved or explicitly parked with issue/PR references.

### Change log

| Date | Improvement |
|---|---|
| 2026-12-04 | Initial durable specification based on operator-approved interactive panel: selectable workers, due-only selection, group idle/poked reports, all-idle shortcut, refresh/merge, PR CI checklist, evidence-driven action loop and recovery. Explicitly distinguish estimates from measured progress, execution reports from work completion, and mailbox writes from worker receipt. |
| 2026-12-04 | Operator guidance: flag repeated nonresponsiveness or poor follow-through as a possible Medium-thinking issue; suggest High thinking while distinguishing actual blockers and unknown settings. |
| 2026-12-04 | Operator clarified mandatory High thinking for every worker, not conditional escalation from Medium. |
| 2026-12-04 | Added CP shorthand for the full refreshed control panel. |
| 2026-12-04 | Added MQ shorthand for the refreshed merge queue. |
| 2026-12-04 | Compacted eight mailboxes after final campaign merge; future live mailboxes contain current instructions only, with Git history as archive. |
