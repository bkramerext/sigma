# CI final measured rebalance (#1033)

## Frozen baseline

Snapshot of latest 20 completed pull-request **SIGMA verification** runs
through 46515924591 (workflow sequence 7234), via raw Actions REST listing
and per-run job metadata. Exact job duration = completed_at - started_at;
queue proxy = job started_at - workflow created_at. Wall = last job completion
minus workflow creation (includes the separate PDF job, not sibling workflows).
Seconds below exclude queue unless marked wall. No cancelled runs in this
snapshot. Source-identical allocator/workflow blobs fd097492 / 0e9ccc2c:
16 successful core runs and 3 failed runs. A successful core workflow can
coexist with a failed sibling Ruff workflow; it is not overall PR acceptance.
The older allocation on #1022 (different override/mandatory ownership)
is excluded from current-layout estimates. Prior #1015/#1020 runs are historical,
not mixed into the cohort. The older 394s failed Part 6 observation cited in
the issue is outside this snapshot; do not treat it as ordinary workload.

| Core run ID | Cohort | P1 | P2 | P3 | P4 | P5 | P6 | P7 | P8 | Max core queue | Wall |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|46515924591|current success|151|126|111|127|124|170|169|131|136|302|
|46515846299|current success|147|123|119|168|117|162|161|172|127|299|
|46515527053|current success|142|159|130|164|123|134|169|144|106|261|
|46514583215|current success|153|158|135|120|94|142|183|137|234|356|
|46513977855|current success|159|202|173|121|118|133|167|132|488|620|
|46513935202|current failure|106|164|132|124|100|145|159|141|326|458|
|46513910008|current success|142|129|113|179|112|160|163|108|497|663|
|46513880804|current success|157|130|147|136|100|126|160|148|328|468|
|46513527380|current failure|148|152|139|120|97|177|133|135|126|278|
|46513248975|current success|159|193|129|151|77|147|168|149|137|288|
|46512975071|current success|152|130|113|151|67|163|160|143|25|166|
|46512122142|current success|167|126|132|165|96|163|155|141|223|390|
|46512085616|current success|133|165|112|187|89|159|154|116|210|374|
|46511671181|current success|148|150|130|127|99|165|159|140|226|376|
|46511619384|current success|111|120|101|166|78|132|167|111|147|313|
|46511352588|current success|139|116|131|178|80|149|163|117|58|233|
|46510903339|current success|149|148|138|162|98|147|130|141|77|225|
|46510679632|current failure|153|117|139|170|89|163|135|121|89|242|
|46507508648|older success|157|172|109|116|132|125|124|107|3|175|
|46507191774|current success|109|128|135|164|89|96|140|140|3|167|

Failure diagnostics: 46513935202 pyright (4); 46513527380 papers_part2
(3), pyright (4), mandatory adaptive scheduling (7); 46510679632 mandatory
targeted context (2). Failed jobs may skip dependent checks. Do not
include their durations in successful throughput projections.

Current success cohort n=16 per shard; SD is sample SD, P90 linear
interpolation. Setup means only the locked dependency installation step;
normal is the full ./sigma test step. Other includes mandatory supplemental
checks, remaining setup actions, host safety, uploads and teardown (not queue).

| Part | Mean | Median | SD | Min | Max | P90 | Setup mean | Normal mean | Other mean | Queue mean |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|1|144.9|148.5|16.0|109|167|159.0|4.4|98.9|41.6|138.1|
|2|143.9|130.0|25.8|116|202|179.0|2.3|73.6|68.1|124.9|
|3|128.1|130.0|17.2|101|173|142.5|1.9|102.2|23.9|146.8|
|4|154.1|163.0|21.7|120|187|178.5|2.2|123.5|28.4|164.4|
|5|97.6|97.0|17.5|67|124|120.5|1.9|73.1|22.6|119.6|
|6|146.8|148.0|19.3|96|170|164.0|2.0|81.4|63.4|120.3|
|7|160.5|162.0|12.2|130|183|169.0|4.1|47.4|109.0|115.8|
|8|135.6|140.0|16.4|108|172|148.5|2.4|76.9|56.3|120.1|

Core mean job time 138.9s (8 jobs, roughly 1111s total). Mean per-run
maximum 173.8s, P90 190s, range 160–202s. Queue-inclusive core/PDF
workflow wall mean 343.8s, median 307.5s, range 166–663s, P90 544s.
Core queue max 497s; reductions in queuing must not be attributed to
shard redistribution. Runner/test runtime differences and different
product heads remain confounders even with identical allocation.

## Whole-check timing and projection

Use actual SIGMA_CI_STEP_SECONDS and independent SIGMA_CI_WORKFLOW_STEP
rows, not the full normal shard as an individual check. Selected moves:

| Check | From | To | Mean | Median | Range |
|---|---:|---:|---:|---:|---:|
| Mandatory scoped evidence dependency outcomes |2|3|7.44|6.82|5.79–12.64|
| tests/session_log.py |4|5|7.42|6.97|5.90–9.46|
| Mandatory strict production replay |6|5|6.90|6.29|5.32–8.85|
| tests/cloud_research_sponsored_api.py |7|5|21.82|22.36|15.78–26.65|
| tests/research_supplied_evidence_integration.py |4|3|7.69|8.69|4.07–10.98|

Paired, same-run arithmetic transfer of each observed check duration, not
cross-run estimates or promised CI timing. Move scoped evidence to Part 3
instead of loading all four donors into Part 5; that alternative would
raise one sampled maximum by 1.1s. Part 5 receives about 36.1s and Part 3
about 15.1s. Part 7's single backend check is larger than the initial
10–15s hypothesis, but it has recurring spare capacity to absorb in
Part 5 and moving it is more coherent than a broad collection of tiny
checks. Do not split tests, shift frontend setup, or move the 25–70s
mandatory schedule/attention suites. Part 4 supplies two modest checks,
rather than moving pyright or the large research sessions suite.

| Part | Before mean | Projected mean |
|---|---:|---:|
|1|144.9|144.9|
|2|143.9|136.5|
|3|128.1|143.2|
|4|154.1|139.0|
|5|97.6|133.7|
|6|146.8|139.9|
|7|160.5|138.7|
|8|135.6|135.6|

Paired mean maximum 173.8→163.1s, P90 190→177.9s; 14/16
improved, two unchanged, none worse. Maximum mean shard spread
62.9→11.2s. This is a projection from recorded durations, not
a demonstrated improvement on fresh CI; fixed historical queue
projection is illustrative only.

## Preservation and verification

Only three normal owner overrides and two existing always-run workflow
step shard predicates change. The normal strict provider replay remains
on Part 3, independent mandatory replay moves 6→5, preserving multiplicity.
Normal checks have isolated state/environment and original order within
each assigned shard. The session log's Node source test already ran on
a non-npm shard (4); destination 5 retains Node 22 and identical
skip-npm setup. The sponsored API test uses fake credentials and
mocked provider/isolated test app, not frontend build. Keep npm
typecheck/build on Parts 1/7. Browser matrix, workflow shell, artifact,
PDF/Ruff and other gates unchanged. Inventory guard reverses the new
overrides before previous rounds; exact workflow predicate inventory and
normal owner/disjoint exhaustive tests updated.

Connector checkout fallback authorized: local GitHub DNS failed and pinned
Ruff unavailable (system Python 3.13, not pinned 3.12). Source round-trip
verification: reverse only the new normal owner overrides and the two
workflow predicates; each file must byte-match the branch base. Also
reverse only the inventory changes and compare the previous inventory.
No local pinned full test/lint result claimed. Exact-head required CI and
independent Coordinator review required, with all jobs terminal before any
batched correction. One tuning pass; no reallocation on noisy results.
Coordinator owns merge/integration; rollback by reverting this single PR.
