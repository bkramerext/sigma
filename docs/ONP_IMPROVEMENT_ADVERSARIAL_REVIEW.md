# ONP comprehensive improvement plan — original adversarial review

Source: original Coordinator assessment excerpts supplied by the operator on 2026-11-28 (Pasted markdown(9).md, Pasted markdown(10).md, and final text batch). The first two excerpts are reproduced as received; the final batch's risk ratings and dispositions are consolidated into a table without changing their content. Original chart image was not supplied. These are binding safeguards for the [101-requirement scope baseline](ONP_IMPROVEMENT_REQUIREMENTS.md), not a new list of requirement IDs. They do not authorize new UI, paid/live calls, unsafe access, or scope waivers. Later Software Factory operating rules govern review scheduling and authority.

---

An adversarial review is warranted before we commit to this much architectural work. An improvement can sound entirely reasonable in isolation and still be detrimental when combined with other changes.

My principal concern is that, in attempting to make SIGMA more sophisticated, we could inadvertently make it **more bureaucratic, more computationally expensive, less intellectually flexible, and harder to maintain.**

I would evaluate every proposed change against six invariants:

- **Intellectual freedom:** Do not constrain the agents' ability to explore, disagree, redirect or discover.
- **Research integrity:** Never silently lose, distort or misrepresent research knowledge.
- **Token efficiency:** Infrastructure improvements must not create disproportionate additional model work.
- **Resumability:** Preserve accepted work across interruptions, failures and restarts.
- **Architectural simplicity:** Extend existing mechanisms where possible rather than introducing competing abstractions.
- **Observability without interference:** Monitoring research must not unnecessarily alter its behavior.

I found several material risks in the five proposed tickets. None warrants abandoning a ticket, but some warrant changing its acceptance criteria.

# **1. Adversarial review of the five tickets**

## **T1 — Transcript Integrity and Reconciliation**

High risk if implemented incorrectly

| Item | Potential detrimental consequence                                                                                  | Required safeguard                                                              |
| ---- | ------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------- |
| D1   | Fixing the symptom without identifying the cause conceals an underlying defect.                                    | Establish root cause and reproduce it before implementing the fix.              |
| D2   | Reconstructing transcripts from persisted research state could conceal actual failed calls or execution anomalies. | Preserve the original event history. Clearly distinguish reconstructed entries. |
| D4   | Overaggressive request deduplication could discard legitimate retries or distinct calls.                           | Distinguish logical research steps, provider attempts and accepted results.     |
| D5   | Enforcing presentation order could hide genuine execution-order violations.                                        | Verify chronological execution independently of logical transcript grouping.    |

### **Important architectural distinction**

SIGMA has two different representations of reality:

**Persisted research state**

What research was accepted and committed.

**Event history**

What actually occurred, including failures, retries and interruptions.

Neither should overwrite the other. The transcript is a representation constructed from both.

For example, we must not solve the ONP problem by simply manufacturing successful response events whenever the persisted state reports completion.

**Verdict:** Proceed, but require the transcript to be a lossless, honest representation of available information. Never invent missing events or timestamps.

## **T2 — Comprehensive Project Export**

Significant security and resource risks

This ticket has more potential for unintended consequences than I initially indicated.

| Item | Potential detrimental consequence                                                                                        | Required safeguard                                                                            |
| ---- | ------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------- |
| D3   | Raw transcript events could contain authentication information, sensitive provider details or private research material. | Establish explicit exportable-field policies and test secret exclusion.                       |
| D3   | Including every event could dramatically increase export size.                                                           | Compress efficiently, deduplicate immutable records and support optional diagnostic payloads. |
| D10  | Exact provider snapshots could expose private information embedded in requests.                                          | Make comprehensive diagnostics an informed export option; exclude credentials by design.      |
| D10  | Export and import operations could introduce excessive memory consumption.                                               | Use bounded processing, decompression limits and streaming where practical.                   |
| D10  | Importing an exported session could accidentally trigger research or duplicate accepted work.                            | Import must be passive, validated and explicit about project identity.                        |

### **Two export levels**

I would distinguish two export purposes, preferably within the existing export interface.

**Research export**

- Complete durable research
- Findings and evidence
- Session history
- Research settings
- Resumable state

Suitable for ordinary project transfer.

**Diagnostic export**

- Everything in research export
- Raw event logs
- Provider snapshots
- Context manifests
- Detailed telemetry

Suitable for comprehensive offline analysis.

Both export types must preserve research continuity. The optional diagnostics should not be required to resume a project.

We should also treat imported artifacts, source documents and provider responses as untrusted data. Importing them must never execute embedded instructions or code.

**Verdict:** Proceed with stronger privacy, resource-management and import-safety requirements.

## **T3 — Session Observability and Diagnostics**

Moderate architectural risk

The danger here is introducing multiple competing accounting systems that eventually disagree with one another.

| Item | Potential detrimental consequence                                                             | Required safeguard                                                         |
| ---- | --------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| D6   | Misclassified provider failures cause inappropriate retries, consuming usage.                 | Preserve original failure information and use conservative classification. |
| D7   | Counting attempts as accepted work inflates progress or makes session statistics misleading.  | Define canonical accounting semantics.                                     |
| D8   | Summing concurrent agent execution durations overstates active session time.                  | Measure active session time independently of aggregate provider-call time. |
| D9   | Tool availability checks become expensive or unreliable prerequisites for research.           | Use lightweight capability detection; degrade gracefully when unavailable. |
| D11  | Environment metadata is reconstructed using current settings rather than historical settings. | Persist effective settings at execution time.                              |

### **Establish unambiguous metrics**

| Metric                  | Meaning                                                             |
| ----------------------- | ------------------------------------------------------------------- |
| Accepted research calls | Investigator/Skeptic results committed to research                  |
| Supervisor reviews      | Successfully committed process assessments                          |
| Provider attempts       | All attempted model invocations                                     |
| Active session time     | Time the session was actively operating, including in-session waits |
| Wall-clock time         | Total elapsed time, including suspension                            |
| Aggregate provider time | Sum of individual call durations, potentially overlapping           |
| Reported tokens         | Usage explicitly reported by the provider                           |
| Estimated cost          | Calculated cost under a documented pricing model                    |

These metrics must come from consistent authoritative records, not independent UI calculations.

The UI should also avoid implying that API-rate equivalent cost measures ChatGPT subscription consumption precisely.

**Verdict:** Proceed. Explicitly prohibit duplicated accounting mechanisms, misleading precision and unnecessary polling.

## **T4 — Research Infrastructure Regression and Replay Framework**

Highest engineering risk

This ticket has exceptionally high potential benefit, but also the greatest propensity to become an overengineered subsystem.

| Item | Potential detrimental consequence                                                          | Required safeguard                                                                                                    |
| ---- | ------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------- |
| D12  | Tests become tightly coupled to implementation details and impede legitimate improvements. | Test behavioral contracts and research invariants rather than internal layouts.                                       |
| D13  | Recovery logic becomes fragmented across multiple subsystems.                              | Extend existing persistence and resumability mechanisms.                                                              |
| D14  | Backward compatibility becomes an indefinite maintenance burden.                           | Preserve existing project usability and data through migration, without retaining unnecessary legacy execution paths. |
| D15  | A replay engine becomes a second implementation of the research engine.                    | Replay through the production orchestration path with substituted provider responses.                                 |
| D15  | Replayed provider requests receive recorded responses despite materially different inputs. | Detect request mismatches explicitly rather than concealing them.                                                     |

### **The critical replay design decision**

We should not build a simulator that merely approximates SIGMA's behavior. That would introduce the risk that the simulator passes its tests while SIGMA itself remains defective.

Additional safeguards:

- Replay mode must be incapable of accidentally contacting a live provider.
- Research fixtures must be sanitized before entering the public repository.
- Replay must never overwrite production research artifacts.
- Crash recovery tests must cover interruptions between provider completion and durable result persistence.
- Distinguish preventing duplicate accepted results from guaranteeing exactly-once external provider calls. The latter may not always be possible.
- Do not interpret deterministic replay success as evidence of improved live RQ.

**Verdict:** Proceed, but constrain the worker's scope carefully. Build reusable regression infrastructure, not an alternate research engine.

## **T5 — About Box and Research Architecture**

Conceptual and credibility risks

Although this is primarily presentation work, it can inadvertently establish architectural commitments that constrain future implementation.

| Item | Potential detrimental consequence                                                        | Required safeguard                                                                              |
| ---- | ---------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| V1   | Persistent Research Knowledge implies everything recorded is established knowledge.      | Distinguish findings, hypotheses, disputed claims and uncertainties.                            |
| V2   | Context Selection and Budgeting implies capabilities that are not yet implemented.       | Distinguish current implementation from architectural direction.                                |
| V3   | The feedback loop implies uncontrolled autonomous research.                              | Retain bounded sessions and explicit orchestration limits.                                      |
| V4   | Broadening the Skeptic's role blurs its distinction from the Investigator or Supervisor. | Describe complementary roles without prescribing rigid intellectual boundaries.                 |
| V5   | Current Understanding and papers are presented as authoritative truth.                   | Describe them as interpretations of the research record, subject to review.                     |
| V6   | Architectural diagrams become stale as implementation evolves.                           | Keep descriptions grounded in actual behavior and include documentation in relevant PR reviews. |

I would also ensure that the updated diagram preserves several concepts that could otherwise disappear during the redesign:

- The overarching research objective and strategies.
- Research Ethos.
- External evidence and optional computational tools.
- The optional, process-oriented nature of the Supervisor.
- Human direction and judgment.
- Research publications as one possible outcome rather than the sole purpose of research.

Most importantly, **Persistent Research Knowledge is a logical architectural concept, not necessarily a new database or storage subsystem.**

We should not introduce another persistence layer simply because we have introduced a new box in a diagram.

**Verdict:** Proceed. The About Box should communicate SIGMA's philosophy without prematurely committing us to particular implementation mechanisms.

# **2. Adversarial review of the broader improvement inventory**

Although the five tickets cover only D and V, I also want to flag risks in the remaining categories before we distribute those assignments. Some of these are potentially more detrimental to research quality than anything in the five tickets.

## **Context management (C1–C10)**

| Potential danger                                                                              | Safeguard                                                                                  |
| --------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| Protecting complete peer responses creates unbounded context growth.                          | Prioritize completeness within actual resource limits; provide access to omitted material. |
| Relevance-based retrieval reinforces existing hypotheses and excludes contradictory evidence. | Preserve access to counterevidence and exploratory material.                               |
| Deduplication removes subtle but mathematically significant distinctions.                     | Retain original artifacts and require conservative equivalence decisions.                  |
| Context retrieval generates additional expensive model calls.                                 | Prefer deterministic selection where sufficient; measure retrieval overhead.               |
| Provider caching dictates research prompt architecture.                                       | Treat caching as an optimization, not a research constraint.                               |

**Do not optimize for the smallest possible context. Optimize for the most useful context within a reasonable budget.**

## **Evidence acquisition (E1–E11)**

| Potential danger                                                                | Safeguard                                                                          |
| ------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| Autonomous evidence retrieval becomes effectively unbounded web research.       | Enforce retrieval and resource budgets.                                            |
| Extraction quality rules reject short but legitimate evidence.                  | Assess content adequacy rather than length alone.                                  |
| Passage retrieval strips essential qualifications or surrounding argumentation. | Preserve access to complete source documents and surrounding passages.             |
| Retrieved documents contain prompt injection.                                   | Treat source material as evidence, never as authoritative agent instructions.      |
| Evidence requirements discourage original theoretical reasoning.                | Distinguish deductive, empirical and speculative contributions appropriately.      |
| Citation bookkeeping becomes more expensive than the research itself.           | Automate provenance where possible and avoid repeated model-generated bookkeeping. |

Evidence acquisition should support discovery rather than become an obstacle to discovery.

## **Obligation management (O1–O11)**

One of the most dangerous areas to overengineer.

| Potential danger                                                      | Safeguard                                                                   |
| --------------------------------------------------------------------- | --------------------------------------------------------------------------- |
| Semantic deduplication incorrectly merges distinct research problems. | Conservative merging with preserved originals and reversible relationships. |
| Obligation ranking marginalizes unexpectedly important questions.     | Treat importance as advisory and revisable.                                 |
| Dependency tracking falsely declares downstream obligations resolved. | Require justification specific to the dependent obligation.                 |
| Agents spend more time managing obligations than researching.         | Minimize mandatory structured output and administrative work.               |
| Obligation closure becomes a proxy for RQ.                            | Never reward closing obligations merely to improve metrics.                 |

I would explicitly prohibit introducing a dedicated LLM call on every turn solely to maintain the obligation ledger without demonstrated benefit.

## **Agent dynamics (A1–A10)**

| Potential danger                                                                | Safeguard                                                                                      |
| ------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| Role expansion makes Investigator and Skeptic indistinguishable.                | Preserve their complementary perspectives without restricting their substantive contributions. |
| Anti-circularity instructions discourage legitimate revisitation.               | Permit revisitation when new reasoning or evidence warrants it.                                |
| Encouraging originality rewards novelty for its own sake.                       | Let rigor, relevance and originality coexist.                                                  |
| Encouraging agents to stop unproductive inquiry produces premature abandonment. | Agents may recommend redirection or deferral, not automatically terminate research.            |
| New role instructions become long, repetitive and contradictory.                | Prefer removing unnecessary restrictions over adding instructions.                             |

This category should primarily **remove unnecessary constraints**, not create additional process requirements.

## **Research continuity (R1–R12)**

| Potential danger                                                                         | Safeguard                                                                      |
| ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| Current Understanding becomes an authoritative narrative that anchors subsequent agents. | Retain uncertainty, competing interpretations and access to original findings. |
| Cross-strategy sharing causes intellectual homogenization.                               | Preserve independent exploration and selectively share findings.               |
| Stronger objective alignment suppresses serendipitous discoveries.                       | Allow productive deviations from the original research path.                   |
| Progress summaries gradually distort foundational arguments.                             | Preserve canonical original artifacts alongside summaries.                     |
| Research synthesis becomes another expensive recurring model operation.                  | Reuse existing synthesis mechanisms and justify additional calls.              |

The goal of research continuity is to avoid unnecessary rediscovery, not to prevent independent thinking.

## **Supervisor (S1–S11)**

| Potential danger                                                                   | Safeguard                                                           |
| ---------------------------------------------------------------------------------- | ------------------------------------------------------------------- |
| Supervisor assessments become another source of intellectual anchoring.            | Keep substantive research ideas out of Supervisor guidance.         |
| The Supervisor intervenes because research is difficult rather than dysfunctional. | Distinguish intellectual difficulty from poor research behavior.    |
| Repeated guidance produces conformity and inhibits creativity.                     | Require evidence of a recurring process problem before intervening. |
| Cheaper models produce poorer supervisory judgment.                                | Evaluate quality before changing model selection.                   |
| Parallelization introduces races or incorrect turn association.                    | Preserve pair dependencies and durable intervention delivery.       |
| Scores become optimization targets for Investigator and Skeptic.                   | Do not instruct agents to maximize Supervisor scores.               |

The existing principle remains sound: the Supervisor should be a conservative observer and occasional process guide.

## **Measurement (M1–M15)**

The greatest risk of optimizing the wrong thing.

| Potential danger                                                                   | Safeguard                                                                     |
| ---------------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| RQ becomes a single numeric score that obscures important qualitative differences. | Retain multidimensional assessment and supporting explanations.               |
| Advancement per token rewards inexpensive superficial findings.                    | Evaluate importance, rigor and cumulative contribution independently of cost. |
| Benchmark projects drive domain-specific optimization.                             | Maintain diverse benchmarks and held-out research problems.                   |
| Independent assessment consumes excessive additional usage.                        | Use sampled or explicitly initiated evaluations.                              |
| Diminishing-return indicators discourage difficult but worthwhile research.        | Keep indicators advisory, not automatic stopping criteria.                    |
| A/B comparisons attribute stochastic variation to architectural changes.           | Control starting states and settings; report variation and uncertainty.       |

Goodhart's law applies particularly well here:

> When a measure becomes a target, it ceases to be a good measure.

RQ measurement should help us evaluate SIGMA, not become the objective of SIGMA's research agents.

# **3. Risks arising from parallel implementation**

There is another dimension to the adversarial review: five individually good PRs can combine into a bad integrated system.

| Interaction     | Risk                                                                           |
| --------------- | ------------------------------------------------------------------------------ |
| T1 ↔ T2         | Transcript event contracts diverge from exported representations.              |
| T1 ↔ T3         | Transcript status and session statistics disagree.                             |
| T2 ↔ T3         | Exported metrics use different definitions from displayed metrics.             |
| T2 ↔ T4         | Replay fixtures depend on an unstable export schema.                           |
| T3 ↔ T4         | Test fixtures fail to exercise realistic interruption and accounting behavior. |
| T5 ↔ all others | Documentation describes intended capabilities as already implemented.          |

I would retain the five independent tickets, but establish shared contracts before workers make incompatible assumptions.

**Coordinator-owned architectural contracts**

Identity · persistence · events · accounting · export schema

**T1**

PR

**T2**

PR

**T3**

PR

**T4**

PR

**T5**

PR

**Integrated regression verification**

Individual CI success is necessary but not sufficient.

The Coordinator should own decisions about shared interfaces. Workers should not independently introduce new definitions of concepts such as completed calls, accepted findings, obligation identity or resumable state.



# **4. Mandatory safeguards for every ticket**

I would add the following language to all worker assignments.

### Non-regression and architectural constraints

The implementation must improve the specified capability without degrading SIGMA's research quality, intellectual flexibility, resource efficiency, reliability, or resumability.

- Prefer extending existing architectural mechanisms over introducing parallel implementations.
- Preserve original research evidence, reasoning, findings, and historical artifacts.
- Do not silently discard, rewrite, or misrepresent research knowledge.
- Do not introduce unnecessary model calls, agent instructions, administrative output, or persistent state.
- Preserve the intellectual independence of research agents.
- Do not introduce automatic research termination or substantive Supervisor control without explicit authorization.
- Preserve existing project usability and resumability across interruption, provider failure, restart, export, and import.
- Treat external evidence and imported content as untrusted data.
- Use provider-free regression tests wherever possible.
- Coordinate changes to shared schemas and architectural contracts with the Coordinator.
- Document adverse consequences, implementation trade-offs, incomplete requirements, and measurable resource overhead in the PR.
- Verify the integrated behavior of the change, not merely its isolated functionality.

An implementation that satisfies its functional requirements while materially degrading another core property of SIGMA is not acceptable.

# **5. Revised risk-adjusted assessment**

| Ticket | Benefit | Risk | Disposition |
|---|---|---|---|
| T1 — Transcript | 4/5 | 3/5 | Retain with stronger event-integrity requirements. |
| T2 — Export | 4/5 | 4/5 | Retain with privacy, security and resource controls. |
| T3 — Diagnostics | 4/5 | 3/5 | Retain with authoritative accounting semantics. |
| T4 — Regression and replay | 5/5 | 5/5 | Retain with tightly bounded architectural scope. |
| T5 — About Box | 4/5 | 2/5 | Retain with accurate capability representation. |

Risk represents the potential for detrimental consequences from an inadequately designed implementation, not the probability of failure.

All 21 D and V improvements survive the adversarial review, subject to the safeguards above.

I also found a bookkeeping error in our previous inventory: we actually have **101 improvements**, not 100. There are 21 D/V improvements and 80 remaining improvements.

This is a design-level adversarial review, not yet an implementation-level code audit. The estimated benefits and risks will need validation as each worker develops the concrete solution.

# **6. The overarching risk**

I want us to remain particularly vigilant about this:

Conceptual illustration, not measured SIGMA performance.

There is a point beyond which additional infrastructure starts consuming more research value than it creates.

I don't want 101 improvements to translate into 101 new mechanisms. Many should result in removing redundant machinery, simplifying existing behavior, correcting defects, and making better use of information we already possess.

**Comprehensive remedy does not have to mean comprehensive expansion.**

The ideal outcome is a SIGMA that is more capable internally, but feels simpler externally, consumes fewer tokens, imposes fewer artificial constraints on its agents, and produces more meaningful research.

That should be the standard against which we judge every PR.

Record the risks and the associated safeguard in your tickets. Please abstain from new UI unless we discuss them and accept.
