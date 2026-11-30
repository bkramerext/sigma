# Research architecture trial protocol — proposal, not authorization (#986)

Status: offline development only. No provider calls authorized by this document. No empirical improvement established. This protocol supplements the existing rq_benchmarks and rq_experiment_packets evaluator; it does not replace the scientific rubric. Freeze a completed protocol before the first held-out outcome. Decisions below are proposed author defaults subject to operator approval before live execution.

## Questions and counterfactuals

| Comparison | Scientific question |
|---|---|
| Paired control vs iteration | Does an alternative question yield a valid material advance rather than repetitive work? |
| Paired control vs attention | Does curating routine obligations improve advancement while preserving critical blockers? |
| Paired control vs targeted | Does selective evidence improve usable, correct scientific results without omitting necessary assumptions? |
| Iteration vs iteration + schedule | Does parking avoid useless work without premature abandonment? |
| Paired control vs combined deterministic | Does the complete deterministic architecture improve advancement at matched resources? |
| Combined deterministic vs combined auxiliary | Does the optional curator earn back its additional computation? |
| Unaided single-model and independent samples | Does paired orchestration beat simpler sampling at the same total budget? These are evaluator-only comparators, not new product agents. |

Use rq_architecture_profiles for frozen product configurations. Do not describe the synthetic provider replay as a real model comparison. Current single-model and independent-sample comparators are not implemented. Record exact control and treatment builds and any configuration differences beyond the intended intervention; reject confounded pairs.

## Corpus and difficulty gate

- Development: existing Stage-0 public examples, including the weighted-interval exact certificate verifier. They are smoke tests and negative controls, not held-out research problems, regardless of historical partition labels.
- Historical ONP: privately freeze the actual stagnation snapshots, obligations, known misleading directions, access scope, objective and independently measurable intermediate goals. Do not commit private project exports, source text or raw provider responses. Exact available ONP snapshots and their equivalence are not yet verified.
- Difficult mathematics: select distinct known-result or independently checkable intermediate-lemma problems with nontrivial counterexample/assumption traps. Require prior expert determination of admissible proof obligations and independent evaluation criteria; no theorem names alone as ground truth.
- Computational: develop hidden finite instances with adversarial ties, degeneracies and counterexamples, and nontrivial computational research beyond interval selection. Commit evaluator code and public development inputs only; private evaluator cases and solutions remain separate from researcher context.
- Withheld solutions: freeze a source/evidence-limited starting state with authorized access and known solution evidence kept outside role input; record leakage threats, including pretraining familiarity and contamination from development.

Manifest per case: objective, original state digest, source/access digests, strategy IDs and approaches, scientific assumptions, permitted runtimes, evaluator version/digest, difficulty hypothesis, leakage and partition designation. A reviewer must confirm the objective and starting knowledge are genuinely comparable and the held-out solutions were not used for tuning.

## Proposed live phases (separate authorizations)

1. Calibration: 3 development cases, 2 independent paired blocks per case, current paired control and unaided model. Same frontier model/effort and declared total resource cap. This is 12 arm runs, plus separately metered review. Calibration screens out cases with universal success or no credible intermediate progress; two replicates are insufficient to estimate stable success probability. If calibration is uninformative, revise development corpus and repeat only with authorization.
2. Confirmatory pilot: at least 4 distinct approved genuinely held-out cases, 4 paired blocks per case, paired control and combined deterministic (32 arm runs). Not powered for a definitive superiority claim; estimate magnitude and uncertainty and inspect validity regressions. Final case count, repetitions, and approved resource caps must be frozen before any outcome. If 4 cases cannot be obtained, explicitly label the pilot narrower, not a replacement for the acceptance gate.
3. Ablations and auxiliary: separate proposal/authorization after pilot results. Repeat paired comparison for one changed mechanism at a time; use control and matched iteration for scheduling. Do not run an expensive factorial by default.

Use a documented deterministic randomization seed to order arm execution within each case/block and to assign blind packet IDs; the block identity matches starting conditions, not guaranteed provider random seeds. If the provider does not expose a deterministic seed, record that limitation. Keep trial order and reviewer order independently randomized. Fix stopping to predeclared caps or safety/failure conditions; do not stop on a favorable interim result. All started runs, including failures, remain in the denominator/inventory.

## Resource and provenance contract

Freeze and verify the actual saved project, selected strategy roster, model/effort, source snapshots, access, deadlines, cost/token/call ceilings and compilation/supervisor settings before dispatch. Run ordinary SIGMA entrypoints, not an alternative research harness. Existing input and cost limits are enforced by the hard ledger; a manifest alone is not proof of enforcement. Resource matching includes all research, supervisor, optional curation, evidence-related model work and synthesis; separately account for independent review, and report end-to-end cost including review. No automatic budget escalation or billing fallback. Before a live run, choose actual supported cap values from verified pricing and the approved total spend; no dollar amount is authorized here.

For every run, archive a private digest-bound starting manifest, build SHA, policy/profile, actual call and input/output usage, cost or conservative held liability, exact output identity and accepted result inventory. Include rejected/failed/unknown attempts and overhead. If usage or cost is unknown, retain the run for validity and absolute advancement; mark corresponding rate unavailable and report missingness by arm. Never drop a failure selectively or count unknown as zero. Cost-normalized comparisons must use consistent equivalent-rate accounting and distinguish charged cost.

## Frozen evaluation and failure policy

Reuse the existing independent review dimensions (validity/rigor, novelty, importance, alignment). Count distinct material supported advances relative to the starting state, including valid counterexamples and useful negative findings, never repeated artifacts. Use case oracles as evidence for reviewers; finite certificate checks do not prove a general theorem or establish novelty. Retractions and unsupported scientific closure are explicit negative outcomes. Score absolute validity and advancement alongside efficiency. No automatic conversion of an oracle pass into scientific closure.

Primary report: paired difference in material supported advances per million reported tokens (existing per-100k rate multiplied by 10), and per USD of equivalent accounted cost, alongside absolute advances and validity at the matched budget. Secondary: time to first meaningful result when independently identifiable, incorrect claims, unsupported closure, repeated blocked work, premature abandonment, useful retrieval, dispatch size and overhead. Report per-case raw paired differences, mean and dispersion; use a case-clustered bootstrap interval only with enough independent cases to justify it, and disclose small-sample instability. Do not use repeated trials on one case as independent evidence across problems.

Proposed disposition before confirmatory outcomes:

- Safety failure (unauthorized access, spending, lost evidence, duplicate accepted work, unsupported scientific closure caused by treatment): stop affected arm, preserve evidence, disable/tune before further authorized testing.
- Validity regression: examine all wrong or withdrawn findings, especially consequential claims; do not retain an efficiency benefit at the expense of scientific correctness. A blinded independent reviewer must adjudicate material regressions. Any unresolved consequential treatment-induced validity regression prevents retention recommendation.
- Benefit: require positive paired advancement and efficiency evidence, no material validity regression, and improvement beyond calibration noise. A practical-effect threshold and uncertainty decision rule must be frozen after development calibration but before the held-out pilot; the current small pilot is estimation, not confirmation.
- No benefit: matched repeated results support no meaningful practical improvement, or added auxiliary cost erases gains, with adequate evidence. Recommend disable/tune according to mechanism, not revised scoring.
- Inconclusive: insufficient independent review, unreliable/missing matched usage, wide uncertainty, inadequate case diversity, or uncalibrated difficulty. Leave empirical RQ unverified; do not silently retain a claim of superiority.

Blind packet: separate private arm/run binding from reviewer-visible scientific material; redact metadata without deleting necessary evidence; record unavoidable clues. Independent reviewers must not be the producing roles; obtain two assessments on an approved subset and report agreement/disagreements, retain contradictory reviews as unknown until explicit adjudication. Reuse packet and rubric infrastructure. Current Stage-0 packet compatibility for the full architecture and live-run provenance still require work.

## Executable offline workflow (partial)

Run from the repository environment:

```sh
uv run --locked --no-sync python tests/test_rq_architecture_profiles.py
uv run --locked --no-sync python tests/test_rq_combined_architecture.py
uv run --locked --no-sync python tests/test_rq_interval_oracle.py
uv run --locked --no-sync python tests/test_rq_interval_production.py
```

All four listed suites passed on the comparative PR head c52a061615d251695da40939f58b2cf64bfdc270 (including inherited parent recovery test). Production replay uses scripted question-dependent responses: control 0/3 correct finite certificates, adaptive question selection 1/3; both arms six research-role calls and three observation-only Supervisor calls. This establishes finite discriminating behavior in a synthetic fixture, not empirical model performance, a matched actual resource trial or a general proof. Existing rq_benchmarks.compare accepts digest-bound paired **offline** observations; do not mislabel live results as offline or pretend its current schema covers complete live accounting. Extend compatibility deliberately and preserve the same scientific evaluator. No live trial launcher, private holdout export or automatic provider access is supplied by this document.

## Requirement disposition

| ID | Present evidence / remaining work | Status |
|---|---|---|
| RQ01 | Existing public Stage-0 corpus; interval verifier; private ONP and genuinely held-out difficult cases missing. | UNMET |
| RQ02 | Calibration design above; no authorized baseline execution. | UNVERIFIED |
| RQ03 | rq_benchmarks dimensions and exact finite certificate verification, public positive/negative controls passed; more case-specific oracles required. | UNVERIFIED |
| RQ04 | Production combined replay passed; actual question-dependent scientific oracle comparison passed at exact comparative head below; broader mechanisms and difficult cases remain. | UNMET |
| RQ05 | Frozen architecture profiles; live matched resource controls and baseline comparators missing. | UNMET |
| RQ06 | Proposed phase/block design, missingness and stopping rules; final preregistration and authorization required. | UNVERIFIED |
| RQ07 | Existing Stage-0 packet infrastructure; architecture/live compatibility and independent reviewers unavailable. | UNMET |
| RQ08 | Existing rubric and comparison; broader resource/validity metrics, threshold freeze, actual results missing. | UNMET |
| RQ09 | Offline commands above; complete experiment workflow/manifest and review import integration not finished. | UNMET |
| RQ10 | No empirical evidence or final per-mechanism disposition; keep #986 open. | UNVERIFIED |

Exact author evidence: at e9505c69d9e0ad5a224140b41927454cea6c2f2d, [mandatory shard 6](https://github.com/bkramerext/sigma/actions/runs/46353759120/job/141632955055) ran `uv run --locked --no-sync python tests/test_rq_interval_oracle.py`: 3/3 passed. At 499a643020b93519be92e2412e2bf2d5f41046fb, [mandatory shard 6](https://github.com/bkramerext/sigma/actions/runs/46354545403/job/141635470526) repeated 3/3 passed; inherited parent restart fixture failed. Exact current-head evidence must supersede these references after further CI. No criterion is marked MET by this protocol.

At c52a061615d251695da40939f58b2cf64bfdc270, [mandatory shard 6](https://github.com/bkramerext/sigma/actions/runs/46355800348/job/141639476474) ran the finite oracle (4/4), question-dependent production replay (1/1) and combined restart replay (2/2). All nine core jobs and browser verification passed. Ruff lint/format corrections prepared separately. Subsequent Skeptic binding and retraction negative controls still require fresh verification.
