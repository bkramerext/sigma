# ONP Wave 2 — dispatch manifest and acceptance baseline

Code baseline: 993b9ce2f193bf43b9966fb52b73bb2460407cb8 (includes #938 repair). All 101 IDs retained in [ONP_IMPROVEMENT_REQUIREMENTS.md](ONP_IMPROVEMENT_REQUIREMENTS.md), risk/safeguard details in [ONP_IMPROVEMENT_ADVERSARIAL_REVIEW.md](ONP_IMPROVEMENT_ADVERSARIAL_REVIEW.md).

**Canonical mutable acceptance ledger: [#939](https://github.com/bkramerext/sigma/issues/939).** This manifest is initial dispatch snapshot, not competing authority. Each issue owns one implementation PR. Publication does not establish activation/ACK. Coordinator verifies integrated per-ID evidence. No new UI/live model usage without explicit approval. No omitted requirement.

| Worker | Ticket | Assigned IDs | Count | Reviews | Incoming review | Mailbox message |
|---|---|---|---:|---|---|---|
| BLUE | [#940](https://github.com/bkramerext/sigma/issues/940) | C1, C2, C3, C4, C5, C6, C7, C8, C9, C10, A3, A4, A9, A10 | 14 | GREEN #941 | YELLOW #945 | 015 |
| GREEN | [#941](https://github.com/bkramerext/sigma/issues/941) | O1, O2, O3, O4, O5, O6, O7, O8, O9, O10, O11 | 11 | PURPLE #942 | BLUE #940 | 013 |
| PURPLE | [#942](https://github.com/bkramerext/sigma/issues/942) | E1, E2, E3, E4, E5, E6, E7, E8, E9, E10, E11 | 11 | GRAY #943 | GREEN #941 | 014 |
| GRAY | [#943](https://github.com/bkramerext/sigma/issues/943) | R1, R2, R3, R4, R5, R6, R7, R8, R9, R10, R11, R12 | 12 | RED #944 | PURPLE #942 | 015 |
| RED | [#944](https://github.com/bkramerext/sigma/issues/944) | A1, A2, A5, A6, A7, A8, S1, S2, S3, S4, S5, S6, S7, S8, S9, S10, S11 | 17 | YELLOW #945 | GRAY #943 | 016 |
| YELLOW | [#945](https://github.com/bkramerext/sigma/issues/945) | M1, M2, M3, M4, M5, M6, M7, M8, M9, M10, M11, M12, M13, M14, M15, D7 | 16 | BLUE #940 | RED #944 | 009 |
| **Total Wave 2** | **6 tickets** | **80 C/E/O/A/R/S/M plus D7** | **81** | | | |

Partition: 101 distinct total IDs, 81 Wave 2, 20 retained Wave 1 IDs for Coordinator integrated acceptance. Zero duplicates/omissions. D7 existing #938 merged; Yellow independently verifies integrated acceptance, not a seventh worker PR. Gray owns final combined replay. UI-dependent/actual live comparative criteria remain tracked and unverified until approval/evidence.

## Per-requirement assignment and initial disposition
| ID | Original requirement | Accountable owner | Disposition |
|---|---|---|---|
| C1 | Protect the complete current peer response from routine context compaction, in both directions. (5/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| C2 | Introduce a unified context budget that allocates space according to the immediate research needs of the receiving agent. (5/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| C3 | Give agents a mechanism to retrieve original findings, arguments, evidence and historical artifacts on demand. (5/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| C4 | Select historical context by relevance and significance, rather than primarily recency. (4/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| C5 | Deduplicate repeated assumptions, definitions, evidence excerpts and instructions within each request. (4/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| C6 | Distinguish information genuinely missing from information merely omitted from the current context. (4/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| C7 | Budget against the actual serialized provider request, including instructions and schemas. (4/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| C8 | Make context allocation symmetric: the Investigator should also have reliable access to the Skeptic's substantive contributions. (4/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| C9 | Investigate provider context caching and stable prompt prefixes where supported. (3/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| C10 | Improve context manifests to record precisely what was included, compacted, omitted and why. (3/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| E1 | Distinguish successful document retrieval from successful substantive content extraction. (5/5) | PURPLE #942 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| E2 | Detect navigation pages, headings, empty JavaScript shells, access-denied pages and incomplete documents. (4/5) | PURPLE #942 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| E3 | Enable agents to request additional external evidence as their research develops, subject to controlled access and budget. (5/5) | PURPLE #942 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| E4 | Follow relevant document links when a supplied page is merely an index or landing page. (4/5) | PURPLE #942 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| E5 | Index source documents by passages so that relevant portions can be supplied instead of repeatedly transmitting entire documents. (5/5) | PURPLE #942 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| E6 | Maintain provenance down to the cited passage, including document version, publication date and retrieval date. (4/5) | PURPLE #942 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| E7 | Track which claims are supported by inspected evidence, and which rely on assumptions or unverified assertions. (4/5) | PURPLE #942 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| E8 | Identify material evidence gaps before expensive research begins, without preventing exploratory work. (4/5) | PURPLE #942 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| E9 | Provide controlled retry and alternative extraction mechanisms for failed or inadequate retrievals. (3/5) | PURPLE #942 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| E10 | Improve research-method reference retrieval and avoid injecting irrelevant methodology. (3/5) | PURPLE #942 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| E11 | Expose source extraction quality and coverage in the project UI. (3/5) | PURPLE #942 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| O1 | Semantically deduplicate obligations that express the same unresolved issue in different language. (5/5) | GREEN #941 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| O2 | Give logically equivalent obligations stable identities across turns and sessions. (4/5) | GREEN #941 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| O3 | Distinguish substantive obligations from administrative, inspection and context-availability issues. (5/5) | GREEN #941 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| O4 | Track obligation dependencies so that resolving one foundational issue can address multiple dependent issues where justified. (4/5) | GREEN #941 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| O5 | Associate each obligation with its importance to the overarching objective. (4/5) | GREEN #941 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| O6 | Distinguish actionable, blocked, addressed, superseded, retracted and unresolved obligations. (4/5) | GREEN #941 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| O7 | Supply compact obligation summaries with access to the original supporting material. (5/5) | GREEN #941 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| O8 | Require supporting justification when an obligation is marked addressed, without demanding repeated justification on every turn. (4/5) | GREEN #941 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| O9 | Prevent unchanged evidence-acquisition failures from being repeatedly reintroduced as new research obligations. (4/5) | GREEN #941 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| O10 | Track obligation age and disposition history. (3/5) | GREEN #941 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| O11 | Provide an obligation ledger view showing accumulation, resolution and blocking dependencies. (3/5) | GREEN #941 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| A1 | Explicitly preserve the Skeptic's freedom to propose alternative research directions and substantive ideas. (4/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| A2 | Allow either agent to challenge whether the current inquiry is still worthwhile. (4/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| A3 | Enable agents to request missing historical material or external evidence. (5/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| A4 | Distinguish substantive disagreements from disagreements caused by unequal information access. (5/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| A5 | Allow agents to acknowledge a satisfactory result without manufacturing further objections. (4/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| A6 | Encourage development of promising independent ideas rather than requiring every turn to be a rebuttal. (4/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| A7 | Preserve legitimate unresolved disagreements without requiring artificial consensus. (3/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| A8 | Allow agents to recommend deferring an issue when further advancement requires unavailable evidence. (4/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| A9 | Improve output schemas so that useful research contributions do not require excessive procedural boilerplate. (4/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| A10 | Review output limits to ensure substantial arguments can be expressed completely when necessary. (3/5) | BLUE #940 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| R1 | Improve Current Understanding as a compact, evolving representation of established findings, uncertainties and unresolved questions. (5/5) | GRAY #943 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| R2 | Preserve original versions of foundational research definitions and analytical constructs so that later work can refer to them reliably. (4/5) | GRAY #943 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| R3 | Improve longitudinal tracking of what has changed substantively since previous turns. (4/5) | GRAY #943 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| R4 | Distinguish progress toward the overarching objective from progress on a locally interesting subproblem. (4/5) | GRAY #943 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| R5 | Improve relevance-based sharing of significant findings across strategies. (4/5) | GRAY #943 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| R6 | Support references to complete peer-strategy arguments, not merely short summaries of them. (4/5) | GRAY #943 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| R7 | Improve continuity between sessions so that resuming research does not require reconstructing earlier work. (5/5) | GRAY #943 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| R8 | Detect when a research direction is blocked by an unavailable prerequisite rather than intellectual difficulty. (4/5) | GRAY #943 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| R9 | Expose strategy overlap and complementary findings without forcing strategies to converge. (3/5) | GRAY #943 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| R10 | Improve the distinction between a new finding, a refinement, a correction and a repetition. (4/5) | GRAY #943 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| R11 | Track coverage of the project's desired outcomes without turning those outcomes into a rigid procedural checklist. (4/5) | GRAY #943 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| R12 | Improve session-end synthesis to clearly communicate what is new, what remains unresolved and why. (3/5) | GRAY #943 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| S1 | Give the Supervisor an accurate view of what information each participant actually received. (4/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| S2 | Distinguish infrastructure-induced research problems from deficiencies in agent behavior. (5/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| S3 | Audit the Supervisor's own context truncation to ensure its conclusions are adequately supported. (4/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| S4 | Track intervention delivery and subsequent behavior using durable identifiers. (3/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| S5 | Avoid repeating interventions that have already been delivered without producing an observable improvement. (3/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| S6 | Improve calibration of research health relative to substantive advancement and objective alignment. (3/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| S7 | Surface evidence-acquisition and context-access blockers to the human researcher separately from agent-directed nudges. (4/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| S8 | Investigate less expensive Supervisor models or reasoning levels using comparative evaluation. (2/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| S9 | Parallelize independent Supervisor assessments across strategies where dependencies permit. (2/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| S10 | Clearly report failed or unavailable Supervisor assessments without interrupting otherwise successful research. (2/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| S11 | Measure the effectiveness of Light and Heavy steering rather than relying solely on subjective impressions. (3/5) | RED #944 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M1 | Attribute input tokens to individual context categories. (5/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M2 | Display token usage and API-rate equivalent cost by role, strategy, turn and session. (4/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M3 | Measure repeated versus newly supplied context. (4/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M4 | Track input, cached input, output and reasoning tokens where the provider reports them. (3/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M5 | Measure useful substantive advancement relative to token expenditure. (5/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M6 | Track obligation creation, deduplication and resolution rates. (4/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M7 | Track source coverage and evidence-backed claim development. (4/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M8 | Provide longitudinal charts of the five Supervisor dimensions. (3/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M9 | Introduce repeatable RQ benchmark projects across different research domains. (5/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M10 | Support controlled A/B experiments against frozen starting project states. (5/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M11 | Evaluate RQ independently of the Supervisor's own scoring. (4/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M12 | Display diminishing returns and research blockers as advisory information to the human researcher. (4/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M13 | Improve pre-dispatch token and cost estimates. (3/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M14 | Explicitly account for failed calls, unavailable usage information and recovery attempts. (3/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| M15 | Export all RQ and token-efficiency metrics for offline analysis. (4/5) | YELLOW #945 | UNVERIFIED — assigned; reconcile existing implementation and demonstrate acceptance |
| D1 | Diagnose and fix the missing Investigator/Skeptic transcript entries. (4/5) | Blue #927 / #935 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| D2 | Reconcile transcript presentation against authoritative persisted research state. (4/5) | Blue #927 / #935 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| D3 | Include raw transcript events in exported project bundles. (4/5) | Green #928 / #933 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| D4 | Validate transcript request/response correlation across concurrency, interruption and resume. (4/5) | Blue #927 / #935 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| D5 | Distinguish actual execution order from transcript presentation order and regression-test the I–S–S invariant. (3/5) | Blue #927 / #935 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| D6 | Make diagnostics for provider failures and usage exhaustion more readily accessible. (3/5) | Red #929 / #937 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| D7 | Clearly distinguish accepted research calls, Supervisor calls and failed attempts in session statistics. (3/5) | YELLOW #945 + merged #938 | UNVERIFIED — #938 merged, integrated acceptance evidence required |
| D8 | Ensure elapsed research time consistently excludes suspended periods. (2/5) | Red #929 / #937 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| D9 | Improve visibility of unavailable research execution tools, such as Python and SageMath. (3/5) | Red #929 / #937 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| D10 | Preserve exact provider request snapshots and context-selection decisions in exports. (4/5) | Green #928 / #933 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| D11 | Record build SHA, model, reasoning effort and effective settings alongside comparative RQ metrics. (3/5) | Red #929 / #937 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| D12 | Extend provider-free regression testing to cover context integrity and research continuity. (5/5) | Gray #930 / #932 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| D13 | Preserve resumability through every new evidence, retrieval, obligation and context-management mechanism. (5/5) | Gray #930 / #932 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| D14 | Preserve existing project data and historical research artifacts when introducing new schemas. (5/5) | Gray #930 / #932 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| D15 | Provide replay-based diagnostics that do not consume additional model usage. (4/5) | Gray #930 / #932 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| V1 | Introduce Persistent Research Knowledge as a first-class architectural concept. | Yellow #931 / #934 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| V2 | Introduce Context Selection and Budgeting as a first-class architectural layer. | Yellow #931 / #934 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| V3 | Depict the feedback loop through which research enriches subsequent research. | Yellow #931 / #934 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| V4 | Describe the Skeptic as an intellectually independent participant. | Yellow #931 / #934 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| V5 | Depict Current Understanding and publications as projections of persistent knowledge. | Yellow #931 / #934 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
| V6 | Maintain architectural documentation and implementation consistency. | Yellow #931 / #934 | UNVERIFIED — implementation merged, reconcile criterion evidence and integrated result |
