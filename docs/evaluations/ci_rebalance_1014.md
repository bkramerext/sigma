# CI rebalance #1014

## Baseline and estimates (not measured after the change)

Approved base 43b44f80bc69465ff18bb6b43ed4f620823a64b1. Reference
PR #1013: core run 46476556397, browser 46476556301, Ruff 46476556418.
The 14 baseline jobs all passed. Job elapsed seconds (excluding queue),
as recorded in #1014:

| Job | Baseline seconds | Estimated rebalance seconds |
|---|---:|---:|
| Core 1 |151|136|
| Core 2 |98|129|
| Core 3 |126|129|
| Core 4 |96|129|
| Core 5 |78|129|
| Core 6 |335|129|
| Core 7 |67|129|
| Core 8 |89|130|
| PDF |70|70|
| Browser 1 |199|~110–120|
| Browser 2 |90|~110–120|
| Browser 3 |118|~110–120|
| Browser 4 |not scheduled|~110–120|
| Browser aggregate |4|4 plus dependency/queue|
| Ruff |22|22|

Core sums 1040s; estimated redistribution preserves work, not runner
performance. The Part 6 normal command was 132.892s; supplemental steps
approximately 188s measured between consecutive step-start log timestamps.
Moving Sage (14.970s) from 1 to 8 and research_sessions_part4 (31.044s)
from 6 to 4 plus distributing all 21 supplemental steps yields the
estimates above. Part 4 uses its available capacity while Part 1's load falls.
Keep npm-dependent build/typecheck in 7/1 respectively. Preserve the regular
local test plan and failure handling.

Two additional successful comparable runs: BLUE #1008 core 46463491106,
browser 46463491225, Ruff 46463491193; GREEN #1011 core 46463416699,
browser 46463416378, Ruff 46463416273. Part 6 log spans 311s and 327s
respectively; browser group 1 spans 260s and 217s; groups 2/3 span
114/119s and 103/130s. These are log first/last spans, not exact billable
job durations or queue times. Workload revisions differ slightly.
The browser assignment uses median step-start intervals from the three runs,
with estimated suite-only totals of 88.7, 86.4, 86.4, 86.6s; runner/setup,
cache, artifact and post-job time remain additional. Do not assume the
estimate is achieved. Whole fixtures including their multiple commands,
ports, environment, traps, readiness and failure collection remain intact.
Only one extra browser runner is authorized.

## Inventory, failure semantics and timing

`tests/ci_rebalance_inventory.json` records every supplemental check's
new owner and every browser suite's old/new owner. The executable
`tests/ci_rebalance_inventory.py` reverses only these assignments and
timing/reporting edits, then compares the original Git blob digests. It
checks complete unchanged workflow text (including exact commands/args/env,
setup, all conditions, ordering, artifact retry/gate, real PDF and Ruff).
The existing `tests/tooling.py` additionally verifies all eight core
shards form an exhaustive disjoint normal test plan, and invokes the new
inventory and shell semantics test. Intentional future changes require a
reviewed inventory update; the guard is not permission to remove coverage.
Strict provider replay remains intentionally duplicated: once in normal
`./sigma test` and once independently mandatory. The host safety/lifecycle
checks still run on each core runner, hosted personal hotfix on Part 1
only, plus normal local-plan occurrences where already scheduled.

Supplemental suites stay as separate always-run workflow steps, rather
than introducing a second orchestration/failure mode inside the normal
test allocator. Browser groups are still independent after a test failure,
conditional on successful setup/Chromium and non-cancellation. The old
aggregate check identity "Browser acceptance" still depends on the entire
matrix; changing displayed shard denominators from /3 to /4 may affect
external rules requiring individual old shard names (no branch-protection
changes authorized). PDF and Ruff are untouched. Expected 15 jobs:
8 core + PDF + 4 browser + aggregate + Ruff.

Each instrumented existing shell script runs in its original default or
explicit strict shell, with its existing exit status and traps. The
timing JSONL (actual start/end timestamps, elapsed seconds and exit code)
is uploaded alongside existing normal core timing JSON or browser
evidence; each executed script also emits a human step-summary row and
a machine-readable log row. This captures core dependency/host/normal and
all supplemental scripts, browser dependency/version/smoke and all suite
scripts. Nonexecuted scripts have no row; setup actions, cache actions,
upload/gate, post-job overhead and queue are still available in Actions
metadata/logs, not represented as fabricated durations in JSONL. Existing
normal per-command timings remain intact. Do not sum both the full
repository verification row and its nested normal commands.

## Verification and rollback

Run available pinned local tooling, exact-head PR matrix and independent
GREEN review. Record actual before/after elapsed, workflow span, queue
(where available), total runner seconds and critical dependency path
after verification. Do not rerun merely to collect metrics. If regressions
or required-check failures occur, Coordinator can revert this single
change set to the preserved baseline allocation and three browser groups,
with the normal review/CI gates. No product/default/provider changes.

## Round 2: measured-load feedback (operator-directed)

Exact green head `4268845c8efd508ecf5bfe0b6f387bf179eb443e` passed all 15
jobs: core 46481395455, browser 46481396035, Ruff 46481395265. First/last
job log spans (seconds) for core 1–8: 139, 122, 96, 144, 117, 158, 186, 166; mean 141.
Browser spans 134/128/124/124, aggregate 2, PDF 84, Ruff 16. Core workflow
log span 186.8s and browser including aggregate 144.0s. Queue-inclusive
workflow times are unavailable from the connector; these are log spans.

The first-round estimate was too optimistic: Part 7's mandatory finite
replay and obligation attention ran 35.692s and 55.545s respectively,
while Part 3 completed in 96s. Redistribute based on this actual successful
run, not the older predicted totals. Every move below preserves the exact
command, flags, local isolated environment or independent workflow step,
and preserves source order within its new shard. No browser changes.

| Whole check | From | To | Measured seconds |
|---|---:|---:|---:|
| tests/project_settings.py | 7 | 3 | 2.851 |
| tests/test_sample_copies.py | 7 | 3 | 2.371 |
| tests/reference_compiler_integration.py | 8 | 2 | 14.075 |
| tests/cloud_auth_part2.py | 8 | 5 | 7.295 |
| tests/papers_part1.py | 6 | 5 | 12.432 |
| tests/recents.py | 6 | 2 | 4.870 |
| Mandatory question-dependent finite research replay | 7 | 3 | 35.692 |

| Core | Round 1 actual log span | Round 2 arithmetic projection |
|---|---:|---:|
| 1 | 139 | 139.0 |
| 2 | 122 | 140.9 |
| 3 | 96 | 136.9 |
| 4 | 144 | 144.0 |
| 5 | 117 | 136.7 |
| 6 | 158 | 140.7 |
| 7 | 186 | 145.1 |
| 8 | 166 | 144.6 |

Projected range 136.7–145.1s,
versus 96–186s. This is a same-run arithmetic projection, not a prediction
of runner speed or guarantee of a 145s maximum. Earlier run timings were
variable (e.g. research session Part 1 and papers Part 2 were slower than
in the latest run); a slower Part 3 could be the next long pole. Average
141s means redistribution alone cannot guarantee every shard under 140s.
The latest allocation adds only seven whole-suite transfers and does not
alter the browser groups, npm setup, PDF, Ruff or job count. Verify exact
new head before further claims; review and integrated main remain required.

## Round 3: operator-directed core and browser transfers

Exact head 7dd639f8 passed all 15 jobs (core 46486961751, browser
46486961690, Ruff 46486961666). Core log spans 118/135/152/138/169/130/93/139; browser
117/127/110/156. Earlier round-two spans 149/135/113/109/164/120/94/118 and
112/141/112/129. The latest core Part 5/7 pair is 169/93s; Part 1
is now 118s (previous 149), Part 3 152s (previous 113), Part 4 138s
(previous 109). Move the two measured independent mandatory checks to 7;
use small Part 1 transfers so the explicitly requested destination Part 3
is not loaded with another large suite during a slow run.

| Check | From | To | Latest seconds | Earlier seconds |
|---|---:|---:|---:|---:|
| Mandatory adaptive scheduling boundaries | 5 | 7 | 23.747 | 34.107 |
| Mandatory adaptive research iteration policy | 5 | 7 | 15.230 | 13.314 |
| tests/research_state.py | 1 | 3 | 0.801 | 1.073 |
| tests/research_supplied_evidence_integration.py | 1 | 4 | 4.349 | 10.553 |
| Save As browser acceptance | 2 | 1 | 4.922 | 3.830 |
| Obligation recovery and public legal pages browser acceptance | 2 | 3 | 15.697 | 13.032 |
| Independent persistent source quality browser acceptance (E11) | 4 | 2 | 18.628 | 20.828 |
| Hosted sponsored provider and OAuth readiness browser regression | 4 | 1 | 6.013 | 8.349 |

| Core shard | Latest actual | Latest projection | Earlier projection |
|---|---:|---:|---:|
| 1 | 118 | 112.8 | 137.4 |
| 2 | 135 | 135.0 | 135.0 |
| 3 | 152 | 152.8 | 114.1 |
| 4 | 138 | 142.3 | 119.6 |
| 5 | 169 | 130.0 | 116.6 |
| 6 | 130 | 130.0 | 120.0 |
| 7 | 93 | 132.0 | 141.4 |
| 8 | 139 | 139.0 | 118.0 |

| Browser group | Latest actual | Latest projection | Earlier projection |
|---|---:|---:|---:|
| 1 | 117 | 127.9 | 124.2 |
| 2 | 127 | 125.0 | 145.0 |
| 3 | 110 | 125.7 | 125.0 |
| 4 | 156 | 131.4 | 99.8 |

The requested Group 2 to Groups 1 and 3 moves are complemented by two
whole independent Group 4 moves (to 2 and 1), because Group 4 became the
latest long pole. Browser average across the latest and earlier runs is
125.5s (runner/setup variation remains); redistribution preserves work,
not elapsed time. The latest projection uses actual latest suite times,
and the earlier projection illustrates volatility. No test content,
fixture split, flags, npm dependencies, workflow failure rules, artifact
coverage, or job count changes. Actual new exact-head CI required.

## Round 4: operator-approved follow-up

Exact head 7614430d passed all 15 jobs: core 46487945019, browser
46487945002, Ruff 46487944992. Core log spans 137/124/136/171/92/135/163/138; browser
145/119/123/84. The latest measured long poles are Parts 4 and 7
and browser Group 1; Part 5 and browser Group 4 have available capacity.

| Check | From | To | Measured seconds |
|---|---:|---:|---:|
| tests/cloud_research.py | 4 | 5 | 15.347 |
| tests/session_log.py | 4 | 5 | 9.403 |
| tests/research_supplied_evidence_integration.py | 4 | 5 | 9.061 |
| Mandatory adaptive research iteration policy | 7 | 5 | 15.463 |
| Hosted sponsored provider and OAuth readiness browser regression | 1 | 4 | 8.503 |
| Public Samples guest star and PDF acceptance | 1 | 4 | 15.445 |

| Core shard | Actual | Projection |
|---|---:|---:|
| 1 | 137 | 137.0 |
| 2 | 124 | 124.0 |
| 3 | 136 | 136.0 |
| 4 | 171 | 137.2 |
| 5 | 92 | 141.3 |
| 6 | 135 | 135.0 |
| 7 | 163 | 147.5 |
| 8 | 138 | 138.0 |

| Browser group | Actual | Projection |
|---|---:|---:|
| 1 | 145 | 121.1 |
| 2 | 119 | 119.0 |
| 3 | 123 | 123.0 |
| 4 | 84 | 107.9 |

Part 4 transfers total 33.811s, Part 7 transfers 15.463s, and browser
Group 1 transfers 23.948s. Whole existing checks and original failure
semantics remain intact; the round-four inventory reverses the prior
supplied-evidence override before undoing round three. Actual timings
will vary; arithmetic projections are not CI results. Browser average
cannot be changed by redistribution alone. Fresh CI and peer review required.

## Round 5: partial correction and core redistribution

Exact head 98ab649c passed all 15 jobs (core 46489013124, browser
46489013103, Ruff 46489013089). Core job log spans 123/120/156/93/172/105/120/120;
browser 110/119/134/122s. Browser distribution is accepted by the operator
and unchanged. Undo about half of the Part 4 to 5 transfer: session log
and supplied-evidence integration move back to 4; cloud research remains
in 5. Their latest measured 16.361s total is 48% of the original 33.811s
transfer. Move the independent mandatory finite production replay from 3
to 6 (29.439s). The inventory records the remaining round-four override;
round-three ownership is restored for supplied evidence, and the normal
round-robin owner is restored for session log. Commands, arguments,
environment and failure rules remain unchanged.

| Core shard | Latest actual | Arithmetic projection |
|---|---:|---:|
| 1 | 123 | 123.0 |
| 2 | 120 | 120.0 |
| 3 | 156 | 126.6 |
| 4 | 93 | 109.4 |
| 5 | 172 | 155.6 |
| 6 | 105 | 134.4 |
| 7 | 120 | 120.0 |
| 8 | 120 | 120.0 |

Projected Part 5 remains somewhat above the mean; this intentionally avoids
another large transfer based on a single variable runner measurement. On
the preceding run, the same partial reversal would have left Part 4 near
156s and Part 5 near 123s (using that run's whole-check times). The two-run
projection averages for these two shards are approximately 132s and 139s.
The browser workflow is untouched. Fresh exact-head CI and review required.

## Round 6: conservative Part 3 to Part 1 transfer

Exact head a49f09977 passed all 15 jobs. Core job log spans
86/106/133/128/112/115/117/106s; browser 123/128/131/123s.
Part 3's two largest checks (research sessions part 1 and papers part 2)
took 48.040s and 47.317s, respectively; transferring either whole would
overshoot the 23.5s pairwise equalization target. Instead transfer six
small normal checks and two independent mandatory checks, preserving
all commands, ordering rules, fixtures, and failure behavior. Browser
and other core owners are unchanged.

| Check | From | To | Measured seconds |
|---|---:|---:|---:|
| tests/project_bundle.py | 3 | 1 | 2.625 |
| tests/research_qa.py | 3 | 1 | 3.746 |
| tests/model_connection.py | 3 | 1 | 0.875 |
| tests/research_batch.py | 3 | 1 | 0.667 |
| tests/test_paper_preview_markdown.py | 3 | 1 | 0.611 |
| tests/test_provider_schema_contract.py | 3 | 1 | 0.689 |
| Mandatory combined obligation and context contract | 3 | 1 | 0.703 |
| Mandatory combined measurement contract | 3 | 1 | 1.942 |

Total 11.858s. Latest-run projection: Part 1 97.9s,
Part 3 121.1s, other shards unchanged. The smaller
transfer limits exposure to runner variability; fresh CI and review required.

## RGB fine tuning (#1020)

Frozen BLUE/RED/GREEN successful workflow baselines: core 46494608078,
46498252978, 46498355201; browser 46494607791, 46498253043, 46498355254.
Ticket job elapsed seconds (includes setup/cleanup; not queue delay):

| Shard | BLUE | RED | GREEN | Mean | Range | Projected mean |
|---|---:|---:|---:|---:|---:|---:|---:|
| Core 1 | 133 | 123 | 141 | 132.3 | 18 | 132.3 |
| Core 2 | 128 | 127 | 102 | 119.0 | 26 | 119.0 |
| Core 3 | 126 | 121 | 102 | 116.3 | 24 | 125.3 |
| Core 4 | 115 | 134 | 121 | 123.3 | 19 | 133.0 |
| Core 5 | 146 | 136 | 124 | 135.3 | 22 | 135.3 |
| Core 6 | 189 | 166 | 174 | 176.3 | 23 | 157.8 |
| Core 7 | 150 | 145 | 124 | 139.7 | 26 | 139.7 |
| Core 8 | 132 | 141 | 110 | 127.7 | 31 | 127.7 |
| Browser 1 | 114 | 132 | 104 | 116.7 | 28 | 116.7 |
| Browser 2 | 120 | 136 | 130 | 128.7 | 16 | 128.7 |
| Browser 3 | 130 | 139 | 170 | 146.3 | 40 | 133.4 |
| Browser 4 | 108 | 122 | 115 | 115.0 | 14 | 128.0 |

Per-check timings (BLUE/RED/GREEN): provider replay 8.964/8.962/8.818s;
cloud auth part 1 9.466/9.665/9.619s; model availability browser
12.956/14.291/11.211s. Move provider replay 6→3 and cloud auth part 1
6→4 (18.581s median relief); model availability browser 3→4 (12.956s).
The commands run independently; recipient shards already install identical
locked Python dependencies and browser fixtures are independently invoked.
No change to npm setup, check multiplicity, flags, gates or artifacts.
Part 6's indivisible 75–85s research suite and 27–35s mandatory replay
remain in place. Browser 3 GREEN has large setup/other overhead: Chromium
version step 10.677s vs 0.811/0.961s; suite runtime alone is not job elapsed.
Part 8 RED dependency installation 34.894s vs 1.421/2.288s illustrates
setup variability. Queue delay not available in connector job metadata.
Projection is arithmetic, not measured. Stop after this tuning pass;
only blocking CI corrections allowed. Fresh exact-head CI and GREEN review.

### Operator-directed Part 5 fine tune

Exact head 858f830f all 15 jobs passed. Part 5 elapsed 178s and 170s
on same-head focused rerun 142144453309. Other elapsed times are carried
forward from the original attempt, not new measurements. Operator
explicitly supersedes the one-pass limit for Part 5 only: flatten
Parts 1–5 using latest times, preserving 6–8 and browser assignments.
Latest core elapsed: 112/109/132/112/170/129/156/144s. Target first-five mean 127s.

| Whole check | From | To | Latest measured seconds |
|---|---:|---:|---:|
| tests/project_types.py | 5 | 2 | 3.414 |
| tests/publication_reference_compiler.py | 5 | 4 | 1.962 |
| tests/cloud_research_api.py | 5 | 2 | 5.898 |
| Mandatory adaptive research iteration policy | 5 | 1 | 15.169 |
| Mandatory scoped evidence dependency outcomes | 5 | 2 | 6.537 |
| Mandatory targeted context selection | 5 | 2 | 2.082 |
| tests/cloud_research.py | 5 | 4 | 12.729 |

Projection: 127.2/126.9/132.0/126.7/122.2/129.0/156.0/144.0s. Restore cloud
research to its original round-robin owner 4; update exact inventory
normalization for the new overrides and mandatory owners. No changes
to check commands, args, environment, failure semantics, or browser
workflow. Actual timing variability remains; fresh CI and GREEN review.
