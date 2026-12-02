# Opt-in parallel CI prototype (#1108)

This is an experimental offline runner, not a change to the required CI
execution model. Current eight core/four browser allocations, workflow
predicates, setup, exact mandatory steps and all production gates are untouched.
The operator authorized proceeding with the prototype after the investigation
in #1108. Do not treat its output as replacement required-gate evidence.

The original normal plan is captured from run_tooling using the same mocked
subprocess technique as the existing exhaustive/disjoint check. Dry-run mode
prints the plan without executing checks. A small explicit allowlist of
candidate normal checks runs concurrently only in consecutive blocks; unknown
or potentially conflicting commands are serial barriers. The original
post-failure skip predicate applies to barriers, with failures reported in
original order. This deliberately does not yet promise useful whole-shard
speedup: most large integration commands are still serial.

The six named unittest suites can be discovered and partitioned by stable case
ID, with a fresh process, state/project/auth/home/temp directories and log per
case. Custom class/module fixtures and ambiguous discovery fail closed.
Compare an unsplit baseline with powers of two through the detected cap
(e.g. 1/2/4/8 on an eight-core runner), plus the cap itself; the manifest
verifies actual started IDs and case count rather than merely planned IDs.
Nested subtests remain part of their case; existing assertions are unchanged.
The process runner clamps concurrency by affinity, visible cgroup quota,
memory headroom and an optional operator-specified lower cap. Without
--workers, both experimental commands automatically detect the resource ceiling. The default reservation is
1 GiB per worker plus 512 MiB for shared runtime, conservative estimates
rather than measured peak usage. Unknown memory caps at two workers.
Process groups are terminated on interruption; a leftover child group
after command exit fails the probe. Hard kills and descendants that deliberately
escape their process group are not a complete isolation boundary.

## Running the experiment

Use a disposable checkout with locked dependencies already installed,
no credentials or private data, and an externally enforced offline network
boundary. The flag --execute-isolated-offline is an explicit operator
attestation, NOT a network sandbox. The runner passes a minimal environment,
separate HOME/TMPDIR and SIGMA roots, and disables cloud auth/package downloads;
absolute paths, shared repository files, and escaped child processes still
need external isolation. Do not use a live user checkout.

Dry plan (no real checks; automatic resource limit):

    uv run --locked --no-sync python tests/ci_parallel_probe.py --shard 8

An offline case benchmark, first without splitting, then at 2/4/8 or
higher workers as resources allow (each invocation needs a new output directory):

    uv run --locked --no-sync python tests/ci_parallel_probe.py --suite adaptive --unsplit --workers 1 --execute-isolated-offline --output /tmp/sigma-adaptive-baseline
    uv run --locked --no-sync python tests/ci_parallel_probe.py --suite adaptive --workers 2 --execute-isolated-offline --output /tmp/sigma-adaptive-2

The other named suites are attention, iteration, architecture, combined, finite.
Architecture profiles uses custom load_tests composition and is not a
case-splitting candidate; its original executable must remain intact.
Do not assume those case groups are parallel-safe merely because discovery
succeeds; serial/parallel equivalence and repeated runs must establish that.
Run the same normal shard experiment using --shard 1 through 8. Output
report.json records requested/effective workers, wall time, exact plan,
ordered statuses and timings, skipped indices and inventory mismatch;
each check directory contains its retained log. Keep these reports private.

## Remaining acceptance work

Two delayed hosted pilot runs completed following the Actions incident.
Both passed their experimental manifest and exit-status comparisons;
the ZIP reports directly confirm ten ordinary checks and all 26 adaptive
test cases in every arm, without skipped cases, failures or errors.
Both ran on a runner capped at four workers (no eight-worker result).
Ordinary core and browser gates also passed on the latest measured head.
The experimental timing excludes dependency setup, queue, and job teardown.

| Run / head | Serial | Two workers | Four workers | Four-worker reduction |
|---|---:|---:|---:|---:|
| 46934651201 / fa007bb9 | 237.600s | 215.393s | 210.147s | 11.55% |
| 46936150303 / f0c3a220 | 200.317s | 186.350s | 175.518s | 12.38% |

Evidence: Actions artifacts 15637241447 and 15639220882 (seven-day
retention), with run logs as durable timing references. Both runs used the
same randomized arm order (4, 2, 1); different commits/runner allocations
and no counterbalanced repetitions mean these are corroborating pilot
observations, not a controlled statistical performance estimate. The older
run registered after we had retriggered; no further pilot is authorized.
Across the two runs, the four-worker mean is 192.833s vs 218.959s serial,
or 11.93% less elapsed time. The latest four-worker mandatory suite took
166.114s vs 191.597s unsplit. Ordinary commands consumed only about 9s.

The limiting case in both artifacts is ScheduleWireTests.
test_fresh_eight_and_imported_historical_extension: 172.415/174.425s at
two/four workers in the first run and 156.218/152.889s in the second.
At four workers on the second run it accounts for 92% of the mandatory
suite's 166.114s wall time. The method loops sequentially over fresh,
productive, scientific_exhaustion and all_exhausted scenarios, each
calling the existing isolated historical-extension helper. The other
25 cases are much shorter. More workers cannot subdivide this method.
The sum of individual split-process durations increased from 211.813s
at two workers to 224.639s at four on the latest run (not CPU time).
Prioritize the longest case first using the observed durations in a
subsequent experiment, and investigate separating the four scenarios
into individually schedulable units with an explicit coverage mapping,
unchanged assertions and independent review. Do not alter production
behavior, required test selection or acceptance gates in this experiment.
The original 90-second aspiration was not borne out by these measurements.
A new benchmark is needed after scenario subdivision; no eight-core
extrapolation is supported by the measured pilots.

Ruff on f0c3a220 reported only the regex alias and formatting of two
regex declarations; both are corrected in the successor. Synthetic
regression and ordinary CI success on the measured head are recorded
in the hosted job logs. No independently verifiable local execution
record is required or claimed here. Remaining validation: successor
required CI, independent review, exact per-case outcome equivalence
including subtests, cancellation stress, CPU/RSS sampling, repeated
counterbalanced measurements and full matrix benchmarking.

Browser groups remain serial: current fixtures have fixed-port collisions,
shared server dependencies, fixed evidence paths and Vite cache/source writes.
The required 16 fixture groups and 24 scripts remain unchanged. A later
experimental browser runner must provide isolated ports (or isolated
network namespaces), writable fixture/cache roots, per-unit state/auth and
evidence, teardown and memory-aware limits. Do not concurrently launch the
existing fixed-port workflow blocks. The investigation in #1108 records all
fixture groups and measured timing projections.

Rebalance all eight core shards and four browser groups only after repeatable
full-matrix measurements, preserving exact inventory and gates. No default
CI changes are authorized. The temporary PR-specific Part 8 pilot workflow
used a private network namespace, private /tmp and non-root execution.
It is removed in the successor to prevent further automatic paid pilots.
Retain the opt-in runner and evidence; any additional paid benchmark needs
operator authorization. Independent review is required before landing.

## Round 2 — operator-authorized continued optimization

The original historical-extension method executed four scenarios sequentially
through the same async helper. Replace only that wrapper with four discoverable
methods, one per scenario (fresh, productive, scientific_exhaustion,
all_exhausted). The entire helper and its assertions are unchanged, as are
all other 25 test cases. Expected inventory: 29 cases; 26 original logical
cases with one 4-scenario case replaced by four scenario methods. Required
serial CI still executes every scenario. The new methods have independent
IsolatedAsyncioTestCase event loops and the existing per-scenario temp project.
No application code or workflow gates change. Compare exact case IDs and
outcome ID lists across arms, excluding durations from equivalence.

Reintroduce the temporary pilot for one synchronization, with two repetitions
in opposite order (first serial, randomized parallel levels; then reverse).
Use measured serial per-case durations as fixed longest-first launch weights
for every split arm. Keep dynamic capacity; no runner upgrade or eight-core
result assumed. Preserve complete reports and case durations. This is a
paired exploratory comparison with ordinary CI gates intact, not permission
to merge or enable a default parallel scheduler. Operator explicitly
superseded the earlier additional-paid-run restriction on Dec 2 and requested
iterative CI experiments until optimizations are tested and chosen.

## Round 3 — successful paired Part 8 experiment

Exact head `ecf8c579cb965448bbb872c4a1112639f2ba972c`, Actions run
46953802529, job 143722266198, artifact 15646503703. The two counterbalanced
repetitions passed, with every arm eligible and no failed repeats. These
are actual hosted measurements from the job log, not projections:

| Workers | Repeat 1 | Repeat 2 | Median | Reduction vs serial |
|---|---:|---:|---:|---:|
| 1 | 196.878s | 194.832s | 195.855s | — |
| 2 | 121.466s | 118.701s | 120.084s | 38.69% |
| 4 | 93.258s | 93.279s | 93.269s | 52.38% |

The four-worker arm is 2.10x faster for this workload; it is not yet a
whole-workflow performance claim. Both repetitions preserved benchmark
manifest/outcome parity. The prior fresh-scenario cleanup race did not
recur after registering the transcript flush before temp cleanup. All
eight ordinary core shards, four browser groups and their aggregate, and
the real PDF gate passed; Ruff reported one extra blank line in the new
regression test, corrected in the matrix experiment successor.

## Round 4 — all eight core shards

The temporary pilot now runs an eight-job experimental matrix, with the
same locked setup selection as verify.yml (full frontend setup for 1/7,
backend-only setup otherwise). Each runner compares the captured normal
and mandatory plan for its assigned shard at 1, 2, 4 and the resource cap,
two reversed-order repetitions. Part 8 remains a positive control.
The four additional explicit split candidates are attention, iteration,
combined and finite, whose modules use unittest.main and no custom class
or module fixtures were found by source inspection. Discovery still fails
closed for custom fixtures. These are provisional isolation candidates,
not preapproved production parallelism; failed or inequivalent arms
remain ineligible. All ordinary checks outside the prior explicit
allowlist, noncandidate mandatory steps, and browser groups remain serial.
The arm report now includes reaped-child user plus system CPU seconds;
this is not a process-tree peak-RSS measurement and does not account for
unreaped/escaped descendants. Peak memory sampling and browser isolation
remain outstanding. Separate unchanged host safety/setup/cleanup overhead
is outside the arm timers; actual job timing must be considered for overall
CI. No required workflows, runner size, shard assignments or gates change.

The hosted runner has exposed four effective cores so far; an actual
eight-or-more-core Linux environment is still required. The automatic cap
uses detected CPU and memory; a larger label must be confirmed available
rather than guessed. Mac host memory discovery is not implemented and
falls back to a conservative cap of two, so a native Mac run is not yet
a valid higher-concurrency benchmark. No simulated or extrapolated
eight-worker timing is claimed.

## Round 4 evidence and Round 5 corrections

Hosted matrix run 46957602584, head `d3bfd800430d1b6b02c154e3407dc00a40c91d82`.
All 15 required gates passed. Five experimental shards passed all six
arms; three failed even in the isolated serial baseline.

| Shard | Serial median | Two-worker median | Four-worker median | Artifact |
|---|---:|---:|---:|---:|
| 1 | 121.053s | 121.833s | 120.182s | 15646619348 |
| 2 | ineligible | ineligible | ineligible | 15646363823 |
| 3 | 82.408s | 73.347s | 69.822s | 15645239974 |
| 4 | 86.807s | 80.172s | 79.297s | 15648146638 |
| 5 | ineligible | ineligible | ineligible | 15645939806 |
| 6 | 93.809s | 92.361s | 91.819s | 15649090384 |
| 7 | 99.834s | 89.001s | 82.813s | 15648151416 |
| 8 | ineligible | ineligible | ineligible | 15646469346 |

Part 8's only failure in all six actual report manifests is normal check
index 8, deployment_package.py. Its offline wheel build cannot resolve
Hatchling because the new HOME lacks the warmed UV cache. The adaptive
suite itself passed. Use a disposable explicit UV_CACHE_DIR initialized
during locked setup, validate its offline wheel build before Part 8's
experiment, and forward only that directory into the sanitized offline
environment. No network access, assertions, required CI or build check
is removed. The cache is shared within one isolated runner, with UV's
normal locking; it is not user credentials or a live checkout.

ORANGE and GREEN supplied independently scoped fixture corrections from
the actual failed artifacts, integrated verbatim after inspecting their
detached changes: ORANGE 740552e2b30126c7c2c948f1d27d2cd482ab5f4d
(reference compiler deterministic verified catalog), GREEN
6e2eb788481eeb3b98a808cfb9afb37cdcf90416 (synthetic HTTP 401 and
deterministic OAuth rediscovery). No production behavior changed.
Native validation of all three corrections is still required.

Part 1 is the next long pole: the first serial sample spends 39.810s
in make_sample.py and 29.582s in crucible_scheduler_evidence.py.
The former patches the samples catalog and project/state roots to its
own temporary tree; the latter uses separate temporary projects,
mocked provider transport and an explicit transcript flush. The
intervening research_ethos, model_connection, agentic, research_batch,
and preceding lifecycle/project_bundle checks use temporary roots or
pure fixture checks. Treat the contiguous first block as provisional
independent subprocess candidates (no concurrency within a check).
Unknown checks, build and deployment steps remain barriers. Repeated
manifest, outcome and exit-status parity is required before selection;
source inspection alone is not proof of contention safety.

Measured serial arm durations exclude checkout, setup, host safety,
artifact handling and teardown. Some normal commands also run materially
faster than the corresponding required CI commands, despite matching
inventory; runner variability and isolated-network behavior are not
yet disentangled. Do not equate these raw arm medians with production
commit-to-green. On the prior exact head, longest regular job was 223s
while other core jobs took up to 187s. Current 20–25% overall estimate
and roughly 39% test-execution estimate are projections contingent on
successful corrected comparisons and actual critical-path adoption.

## Next measurement instrumentation

The next experiment records sampled process-tree RSS for the benchmark
supervisor and visible descendants every 250 ms, independently of the
reaped-child CPU counter. Missing observations are counted explicitly;
unavailable RSS is null, not zero. RSS sums can double-count shared
pages, snapshots may miss short-lived peaks and reparented descendants,
and this is neither a cgroup peak nor a hard memory bound. No extra
monitor subprocesses are spawned. Synthetic fixtures cover nested
descendants, unrelated processes, disappearing proc entries, peak
aggregation and unavailable measurements. No production gate changes.

## Matrix comparison and evidence identity

`tests/ci_parallel_matrix.py` reads private ZIP evidence without extraction,
reconciles raw paired reports against summaries and rejects missing arms,
failed outcomes, altered inventories, incorrect labels and inconsistent
statistics. Future hosted artifacts include the PR head, actual checkout
SHA, workflow run/attempt and shard. Do not mix runs or treat an older
archive as identified: legacy evidence requires explicit opt-in and external
provenance verification. A matrix is complete only when all eight serial
baselines are eligible; parallel configurations are compared only if every
required shard has eligible evidence for that configuration. The output
reports the maximum per-shard median, sum of shard medians, CPU and sampled
RSS when available, plus the fastest eligible configuration per shard.
This is a test-execution projection across independently timed jobs, not
measured commit-to-green latency; fixed overhead and queue time are excluded.
Synthetic controls cover partial matrices, rejected arms, missing reports
and mixed workflow runs. No required workflow is changed.

## Round 5 complete: 893dc67a

All 15 required gates and eight paired experimental jobs passed on PR
head `893dc67a71c3d4f0734ea9286137e2ac55c01e1c`, workflow run
46961449294 attempt 1. Every shard measured 1/2/4 workers (actual capacity
four), twice in reversed order. Part 2/5 fixture and Part 8 cache corrections
passed all six arms. These timings are the eligible medians from job logs.

| Shard | Serial s | 2 workers s | 4 workers s | Artifact |
| --- | ---: | ---: | ---: | ---: |
| 1 | 72.693 | 52.469 | 51.837 | 15647964142 |
| 2 | 87.300 | 81.993 | 79.106 | 15649167188 |
| 3 | 111.359 | 101.417 | 98.079 | 15650341124 |
| 4 | 85.796 | 80.582 | 76.984 | 15650136990 |
| 5 | 62.224 | 60.123 | 59.935 | 15648662301 |
| 6 | 98.042 | 94.206 | 93.817 | 15647614969 |
| 7 | 80.033 | 71.429 | 64.572 | 15648099225 |
| 8 | 265.068 | 168.675 | 133.072 | 15651308105 |
| Maximum median | 265.068 | 168.675 | 133.072 | |
| Sum of medians | 862.516 | 710.894 | 657.403 | |

The 4-worker test-execution critical-path reduction is 49.8%; this is
not a measured end-to-end workflow reduction. The regular Part 8 job
took 289s on this round, including overhead. Runner variability remains
material; compare within matched arms rather than across historical runs.
Operator waived an actual >4-core benchmark; keep CPU/memory-aware
automatic capacity without a 4/8-worker clamp. Do not claim >4 speedup.

Round 6 combines RED's exact nine-path group qualification and ORANGE's
two-path experimental browser namespace implementation with resource
sampling and run-identified artifacts. Native browser and grouped tests
are unqualified until their new pilot jobs succeed. Group qualification
runs separately from core comparison; group times must not be attributed
to the unchanged core timing arm. Both temporary pilot workflows are
one-shot, and neither replaces a required gate.

## Round 6 outcome and Round 7 selection

Exact e47f73d4: 24/27 green; required Ruff and required/pilot Part4 failed.
ORANGE's exact format-only patch f381b016 and CYAN's RecordingRunner fix
92473cd7 are combined without weakening checks. Browser run 46965518358
all four groups passed concurrent isolation and both counterbalanced
comparisons; fixture wall medians (serial/auto) 80.554/76.569,
94.876/60.055, 81.885/39.123, 125.998/56.092. Critical-path reduction
39.2%, excluding setup. Browser pilot artifacts by group:
15652821540, 15653685761, 15652971194, 15652391822. Core run 46965518114:
Part8 249.972/157.827/124.1465; Part4 six arms ineligible solely due
Pyright. Group qualification: make_sample 23.239/23.545 and Crucible
17.958/18.610, so revert their experimental partitions; keep original
independent whole-script scheduling. Sessions 3c 50.025/35.430,
architecture 31.968/27.139, sessions 3b 40.037/32.514 all passed
manifest qualification. Round 7 integrates only these three selected
partitions into the timed comparison; native-all controls, exact module
and direct-call inventories, outcome IDs and aggregate session fault caps
must match before eligible. Original required commands remain unchanged.
No additional browser pilot rerun until browser implementation changes.

Part8 Round6 artifact 15653968735 first serial arm spent 237.128s
in adaptive scheduling versus 111.490s in first 4-worker arm. Fresh,
productive, scientific-exhaustion and all-exhausted historical cases
took 57.810/49.888/40.294/20.843s serial; corresponding concurrent case
durations 94.209/89.336/72.584/35.983s. Sampled total process-tree RSS
351739904 bytes serial versus 889212928 bytes four workers. CPU
contention, not demonstrated memory pressure, is a remaining candidate
for cross-shard redistribution. No cross-shard speedup claimed.

## Final measured selection (Round 7)

PR head `1740fa580de1fc149c683da92eac53f4da0f28a7`, core workflow run 46970260971 attempt 1,
all 48 actual benchmark arms successful and eligible. All 14 functional
required gates passed; the remaining required Ruff gate reported two
lint diagnostics and one format hunk. Those three exact corrections
are in 4f05d73e; successor required CI must validate them. Do not
confuse the intentionally failing synthetic regression arms in logs
with the actual paired measurements.

| Shard | Serial s | 2 workers s | 4 workers s | Artifact ID |
| --- | ---: | ---: | ---: | ---: |
| 1 | 102.340 | 68.117 | 71.710 | 15656155034 |
| 2 | 89.366 | 84.335 | 83.551 | 15656185174 |
| 3 | 81.736 | 72.286 | 68.897 | 15653204576 |
| 4 | 83.692 | 80.810 | 77.651 | 15655427029 |
| 5 | 71.984 | 69.659 | 69.038 | 15655450635 |
| 6 | 128.192 | 102.948 | 99.835 | 15656050598 |
| 7 | 111.350 | 93.993 | 86.710 | 15653634957 |
| 8 | 199.609 | 128.038 | 97.442 | 15655393491 |
| Max median | 199.610 | 128.038 | 99.835 | |
| Sum of medians | 868.270 | 700.187 | 654.834 | |

Select the resource-aware maximum worker capacity for the provisional
core scheduler (no arbitrary four/eight-worker ceiling). The 4-worker
critical path is 50.0% shorter and the sum of per-shard medians is
24.6% shorter. Individual shard medians vary;
Part 1 is slightly faster at two workers in this run, but this does not
change the critical path. Keep whole-script Part 1 overlap, selected
unittest cases, and qualified session 3b/3c and architecture module
partitions. Do not activate rejected Part 1 script subdivisions.
The final core critical path is now Part 6, not Part 8.

Browser selection: preserve the original 16 fixture blocks and 24 scripts
across the four existing groups. Use actual CPU and memory-qualified
capacity up to fixture count. Round 6 measured 125.998 to 76.569 s on
the browser critical path (39.2% reduction). All 16 actual serial/
parallel group arms and concurrent namespace probes passed. Browser
evidence belongs to the Round 6 exact checkout; later browser changes
were format-only. No additional high-core experiment is required by
operator; higher-core speedup remains unmeasured.

Operator directed wrap-up after Round 7. Stop additional performance
experiments and remove the two temporary trigger workflows. Preserve
the experimental implementation, tests, results and qualification
documentation. Required CI remains serial and unchanged; these results
are a qualified candidate, not a production deployment or an observed
commit-to-green reduction. Production adoption needs explicit approval
and review of gate-preserving integration. Cross-shard redistribution
is optional future work, not a current acceptance requirement. Final
successor requires all existing required checks green and Coordinator-
routed adversarial review before merge. No review bypass.

## Production activation

Operator explicitly authorized activation after 7ea85c8b passed all 15
required checks. The required workflows now dispatch the qualified core
and browser schedulers. Original serial workflow recipes are retained
as auditable inventory, and the existing guard verifies both production
workflow integrity and their historical baseline restoration. Selected
session manifests are from Round 7 native all runs; changes to direct
driver identity or fault caps must be reconciled explicitly. New unittest
cases are discovered at runtime, with exact coverage and previously empty
non-success outcome categories enforced. Adaptive longest-first weights
are hints from Round 7; unknown cases are never omitted. Core namespace
runs remain offline and unprivileged, browser groups retain their original
fixture order within each block and isolated ports, existing aggregate and
artifact-retry gates remain. Production CI must validate this new head;
measured end-to-end speedup has not yet been established.
