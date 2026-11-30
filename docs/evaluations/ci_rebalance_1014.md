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
