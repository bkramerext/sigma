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

No actual SIGMA parallel benchmark has been executed. Local checkout failed
DNS; the exact standalone sources were locally compiled and the synthetic
provider-free regression executed, covering result order, failure attribution,
private env/state, missing executable, serial barrier skips and duplicate/wrong
case rejection. Pinned Ruff, full source integration, real suite equivalence,
process cancellation stress, memory/CPU usage sampling and repeated paired
performance results remain outstanding. Production activation is prohibited
until those are addressed and reviewed.

Browser groups remain serial: current fixtures have fixed-port collisions,
shared server dependencies, fixed evidence paths and Vite cache/source writes.
The required 16 fixture groups and 24 scripts remain unchanged. A later
experimental browser runner must provide isolated ports (or isolated
network namespaces), writable fixture/cache roots, per-unit state/auth and
evidence, teardown and memory-aware limits. Do not concurrently launch the
existing fixed-port workflow blocks. The investigation in #1108 records all
fixture groups and measured timing projections.

Once actual parallel results exist, rebalance all eight core shards and all
four browser groups from repeatable measured distributions, preserving exact
inventory and gates. No default CI changes are authorized. The operator authorized one bounded
Part 8 pilot in PR #1110, with automatic resource detection and one repeat
per arm. The temporary workflow uses a private network namespace, private
/tmp and non-root execution, and has a 25-minute job timeout. It fails
closed if the host cannot provide isolation. No additional runner expense
or repeat beyond that pilot is authorized. Remove the temporary workflow
before merge; actual hosted measurements and independent review are pending.
