# CI rebalance #1100 (YELLOW)

## Baseline frozen at kickoff

Latest 20 completed pull-request SIGMA verification runs through
46911382467, as observed at kickoff on main 0d287e0385cf196aa52dc10ca6be1a455532040a.
Implementation base 9dd40debc00ebb211d6ae2a8cb321c1327501f9f: identical allocator, workflow, inventory and tooling tests.
All 13 successful core runs have identical verify.yml blob
dabcafc1c792d48f80f0a15dfdf01390510df498 and tooling.py blob
e8304083516b4a712e2c4bb090adb613ebf2d303. Seven cancelled runs are excluded:
46828275375, 46828051507, 46827789386, 46812263203, 46812048415,
46812040235, 46812031447. Some cancelled runs had no job records;
46812263203 also had a paired iteration failure. A successful core workflow
is not necessarily an overall green PR. Different product revisions and
runner variation remain confounders even with identical allocations.

Raw Actions job timestamps give execution (completed_at minus started_at)
and queue (started_at minus created_at), seconds. Whole normal check
durations use SIGMA_CI_STEP_SECONDS log rows; mandatory timings use named
Actions step timestamps, rounded to seconds and checked against
SIGMA_CI_WORKFLOW_STEP in representative logs. Workflow wall uses
creation-to-update; core job span includes PDF and queue. Full observed PR
cycle is earliest creation to latest update among returned completed
workflows for that exact head. The observed sibling count varies (filters
and possible missing/cancelled siblings); do not treat incomplete sets as
proof of complete required PR wall time. No queue savings are attributed
to allocation.

| Core run | P1 | P2 | P3 | P4 | P5 | P6 | P7 | P8 | Max core queue | Core job span | Observed cycle wall | Workflows |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 46911382467 | 166 | 184 | 114 | 156 | 107 | 200 | 338 | 156 | 122 | 453 | 453 | 5 |
| 46911169659 | 150 | 135 | 117 | 168 | 179 | 130 | 272 | 141 | 174 | 315 | 317 | 7 |
| 46909658839 | 151 | 172 | 139 | 177 | 146 | 235 | 301 | 119 | 8 | 303 | 305 | 7 |
| 46906874157 | 164 | 177 | 141 | 146 | 170 | 186 | 333 | 143 | 3 | 336 | 337 | 7 |
| 46835955801 | 157 | 139 | 148 | 164 | 139 | 179 | 274 | 114 | 2 | 276 | 278 | 7 |
| 46830285318 | 155 | 157 | 120 | 144 | 153 | 195 | 316 | 125 | 3 | 319 | 320 | 7 |
| 46828548356 | 116 | 184 | 125 | 113 | 127 | 165 | 277 | 130 | 2 | 279 | 466 | 7 |
| 46826776755 | 152 | 199 | 128 | 146 | 138 | 178 | 289 | 158 | 3 | 291 | 292 | 6 |
| 46826105993 | 150 | 174 | 136 | 114 | 148 | 201 | 301 | 105 | 3 | 303 | 304 | 6 |
| 46825349012 | 130 | 122 | 129 | 140 | 108 | 205 | 304 | 143 | 2 | 306 | 308 | 6 |
| 46823893808 | 160 | 134 | 167 | 111 | 147 | 157 | 300 | 142 | 3 | 303 | 304 | 6 |
| 46822196780 | 138 | 175 | 125 | 152 | 140 | 178 | 355 | 139 | 3 | 357 | 358 | 5 |
| 46812788816 | 152 | 131 | 112 | 129 | 166 | 153 | 388 | 142 | 3 | 390 | 500 | 3 |

| Part | Mean | Median | P90 | Min | Max | Sample SD | Projected mean |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 149.3 | 152.0 | 163.2 | 116.0 | 166.0 | 13.9 | 149.3 |
| 2 | 160.2 | 172.0 | 184.0 | 122.0 | 199.0 | 25.1 | 160.2 |
| 3 | 130.8 | 128.0 | 146.6 | 112.0 | 167.0 | 15.3 | 162.4 |
| 4 | 143.1 | 146.0 | 167.2 | 111.0 | 177.0 | 21.3 | 171.8 |
| 5 | 143.7 | 146.0 | 169.2 | 107.0 | 179.0 | 21.5 | 158.0 |
| 6 | 181.7 | 179.0 | 204.2 | 130.0 | 235.0 | 26.9 | 152.9 |
| 7 | 311.4 | 301.0 | 351.6 | 272.0 | 388.0 | 34.2 | 163.1 |
| 8 | 135.2 | 141.0 | 153.4 | 105.0 | 158.0 | 15.7 | 237.6 |

Mean paired job maximum 311.4s → 237.6s; P90
351.6s → 279.9s. Mean per-run
spread 194.5s → 102.1s.
All 13/13 projected maxima improve. This is paired arithmetic, not fresh
CI measurement. Queue, caches and runner variation may dominate wall time.

## Paired whole-check moves

| Run | Adaptive schedule 7→8 | Attention (stays 7) | Finite replay 6→4 | Architecture replay 8→3 | Sessions 3b 8→7 | Sage 8→5 |
| --- | --- | --- | --- | --- | --- | --- |
| 46911382467 | 228 | 58 | 33 | 39 | 54.82 | 17.662 |
| 46911169659 | 182 | 41 | 23 | 30 | 51.251 | 15.748 |
| 46909658839 | 182 | 59 | 37 | 25 | 46.051 | 8.883 |
| 46906874157 | 204 | 72 | 31 | 30 | 52.915 | 15.306 |
| 46835955801 | 186 | 41 | 31 | 28 | 46.192 | 10.347 |
| 46830285318 | 195 | 63 | 27 | 34 | 50.712 | 11.566 |
| 46828548356 | 181 | 49 | 24 | 34 | 52.61 | 11.8 |
| 46826776755 | 193 | 53 | 30 | 38 | 66.743 | 17.114 |
| 46826105993 | 187 | 60 | 36 | 26 | 39.445 | 12.173 |
| 46825349012 | 185 | 59 | 35 | 31 | 53.865 | 15.551 |
| 46823893808 | 184 | 60 | 20 | 29 | 52.814 | 15.268 |
| 46822196780 | 241 | 63 | 27 | 30 | 52.819 | 15.48 |
| 46812788816 | 256 | 74 | 20 | 36 | 55.985 | 18.739 |

| Run | Projected P1 | P2 | P3 | P4 | P5 | P6 | P7 | P8 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 46911382467 | 166.0 | 184.0 | 153.0 | 189.0 | 124.7 | 167.0 | 164.8 | 272.5 |
| 46911169659 | 150.0 | 135.0 | 147.0 | 191.0 | 194.7 | 107.0 | 141.3 | 226.0 |
| 46909658839 | 151.0 | 172.0 | 164.0 | 214.0 | 154.9 | 198.0 | 165.1 | 221.1 |
| 46906874157 | 164.0 | 177.0 | 171.0 | 177.0 | 185.3 | 155.0 | 181.9 | 248.8 |
| 46835955801 | 157.0 | 139.0 | 176.0 | 195.0 | 149.3 | 148.0 | 134.2 | 215.5 |
| 46830285318 | 155.0 | 157.0 | 154.0 | 171.0 | 164.6 | 168.0 | 171.7 | 223.7 |
| 46828548356 | 116.0 | 184.0 | 159.0 | 137.0 | 138.8 | 141.0 | 148.6 | 212.6 |
| 46826776755 | 152.0 | 199.0 | 166.0 | 176.0 | 155.1 | 148.0 | 162.7 | 229.1 |
| 46826105993 | 150.0 | 174.0 | 162.0 | 150.0 | 160.2 | 165.0 | 153.4 | 214.4 |
| 46825349012 | 130.0 | 122.0 | 160.0 | 175.0 | 123.6 | 170.0 | 172.9 | 227.6 |
| 46823893808 | 160.0 | 134.0 | 196.0 | 131.0 | 162.3 | 137.0 | 168.8 | 228.9 |
| 46822196780 | 138.0 | 175.0 | 155.0 | 179.0 | 155.5 | 151.0 | 166.8 | 281.7 |
| 46812788816 | 152.0 | 131.0 | 148.0 | 149.0 | 184.7 | 133.0 | 188.0 | 287.3 |

The dominant Part 7 mandatory adaptive schedule now averages
200.3s, and obligation attention
57.8s, before ordinary tests and overhead.
For example 46911169659: Part 7 272s, locked setup 5s, normal 22s,
mandatory schedule 182s, attention 41s, other 22s. For
46906874157: 333s, setup 4s, normal 26s, schedule 204s, attention 72s,
other 27s. Unlike prior #1033, the schedule alone now exceeds the
previous whole-shard target. A one-move attention transfer 7→3
projects a 253.5s mean maximum; moving attention alone plus modest
Part 6 and Part 2 work does not improve that maximum. The chosen
five whole-check transfers put the large scheduling suite on Part 8,
which has no npm build requirement, and move the two largest normal
checks and mandatory architecture replay off Part 8. Part 7 retains
the frontend build and attention projection, receiving sessions 3b.
Part 6's finite replay moves to Part 4, which has spare capacity.
Part 5 takes Sage rather than putting both normal transfers on 7.
All eight parts were evaluated; remaining mean jobs are 149–172s
except Part 8 at 238s. The indivisible schedule plus runner overhead
imposes a floor. Do not split a suite, change commands, or add a runner
under this ticket. Moving residual tiny checks would add many overrides
for relatively little benefit. Further substantial improvement would
require separate authorization for suite profiling/splitting.

## Preservation and validation

Only three existing mandatory step ownership predicates and two normal
owners change. Exact reverse replacements restore the kickoff workflow
and allocator byte-for-byte (checked before commit); existing historical
inventory digest guard remains and reverses the new overrides before
older rounds. The inventory records the new owners, and tooling tests
retain exhaustive/disjoint normal plan, split suite uniqueness and npm
setup constraints. All 21 independent mandatory checks, their commands,
args, shell modes, always-run failure semantics and ordering in the
workflow remain unchanged. Normal checks retain order and isolated
state; the split research suite and Sage were independent skip-npm
checks already, and all runners have the same locked Python and native
setup. The scheduling suite uses provider-free fixtures, not frontend
npm. Strict replay remains intentionally duplicated. Eight core and
four browser jobs, browser assignment, gates, permissions, triggers,
PDF, migration, parity, Ruff, artifacts, runner types and timeouts
unchanged. No product code or test assertions modified.

Local pinned Ruff, full repository verification and browser execution
are not available in this connector workflow. Exact-head CI and INDIGO
review are required; actual post-change timing remains pending. No
self-merge; rollback is reverting this single PR through normal gates.

## First measured candidate (#1103)

Exact head `d942c2bf7cd41d945e815a34a58bf4bbf2b00274`, core run
[46914279914](https://github.com/bkramerext/sigma/actions/runs/46914279914):
all eight core jobs and PDF passed; browser workflow 46914280172 passed.
Ruff 46914280217 failed on two SIM114 branch consolidations and one
formatter change; all three corrected together, retaining byte-exact
allocator reversal and identical execution plan.

| Part | Execution seconds | Queue seconds | Normal | Mandatory |
|---|---:|---:|---:|---:|
|1|138|2|98|13|
|2|186|68|75|67|
|3|162|2|95|45|
|4|185|2|130|34|
|5|186|2|153|10|
|6|164|51|91|54|
|7|170|97|76|67|
|8|261|2|14|227|

PDF: 50s execution, 2s queue. Core mean execution 181.5s, maximum 261s
(16.2% below baseline mean max 311.4s), range 138–261s, spread 123s.
Part 8's single 227s scheduling suite dominates. The measured maximum is
within the projected cohort P90 (279.9s), not proof of a sustained gain.
Queue makes Part 7's queue-inclusive 267s slightly longer than Part 8's
263s. No retuning based on this one observation; next exact-head CI and
independent review remain required.
