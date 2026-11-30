# Paired research iteration architecture (#977)

## Boundary and ownership

This extraction does not change research decisions or add agents. The existing
scheduler owns provider execution, budget checks and durable commits. Research
decisions belong in replaceable pure policies, not in research_sessions.py.

| Responsibility | Existing owner / entry point | Intended consumer |
|---|---|---|
| Pair execution | research_sessions._portfolio_strategy_pipeline, _portfolio_role_call_with_recovery, _portfolio_role_call | AcceptedRole / PairObservation; B, E |
| Continuation | research_sessions._commit_portfolio_review | research_iteration.LegacyPolicy / IterationPolicy; B |
| Scheduling | _portfolio_worker, _portfolio_run_selected, research_budget | E: lifecycle and limits |
| Context | _portfolio_context, _agent_context, _role_request_payload; research_context_access, research_context_budget | D: selected question and scoped references |
| Evidence | research_evidence_catalog, research_supplied_evidence, _complete_pending_python | D: acquisition outcomes |
| Obligation attention | obligation_lifecycle, project_obligation_ids, _obligation_ledger | C: attention only; existing ledger owns disposition |
| Knowledge | research_state, research_continuity, saved artifacts | Scoped read-only observations |
| Supervisor | session_supervisor, _portfolio_supervisor_call | B: process signals |
| Persistence | _save, _read, _save_unlocked, project_bundle, project_copy | Existing checkpoints; E |
| Diagnostics | session_observability, research_metrics, rq_experiment_packets | F: actual dispatch and decision evidence |

Before: research_sessions owns both orchestration and coordinate_decision.

```mermaid
flowchart TD
  S[research_sessions orchestration and inline continuation] --> C[existing context services]
  S --> L[existing ledger and evidence services]
  S --> B[existing budget and provider controls]
  S --> W[existing persistence]
  S --> V[existing Supervisor]
```

After: research_iteration owns the legacy algorithm and scoped immutable inputs;
research_sessions adapts existing records and retains scientific and budget
overrides. No provider, storage or scheduler import in the policy module.
The read-only research_iteration_checkpoints adapter validates accepted role order,
identity and output consistency. Its dispatch action identity is stable per
session/strategy/cycle/role, distinct from the unique provider attempt ID.
Future contracts must be introduced at actual integration seams, not as facades.

```mermaid
flowchart TD
  S[research_sessions orchestration] --> P[research_iteration pure policy]
  S --> C[existing context services]
  S --> L[existing ledger and evidence services]
  S --> B[existing budget and provider controls]
  S --> W[existing persistence]
  S --> V[existing Supervisor]
```

## Checkpoint order

1. New paired standard sessions freeze iteration_contract_version (paired-v1;
   SIGMA_RESEARCH_ITERATION_CONTRACT=legacy-v1 opts out). Existing sessions
   lacking the field and Brainstorm retain their prior behavior. Save rejects
   mutation of the frozen version.
2. Existing dispatch step and reservation persist before provider I/O. Step
   metadata includes action cycle, selected question and context artifact IDs;
   existing session/strategy/role/cycle and step identifiers supply scope.
3. Accepted role output is saved before coordinator commit. Pair observation
   binds the accepted step IDs for the same strategy and cycle.
4. The coordinator reconciles a copy of the accepted review, then persists the
   scoped policy proposal before applying it. Resume validates and reuses the
   saved proposal, never rerunning its selection. The existing scientific and
   budget guards still apply to the final decision. The artifact records both
   proposal and final decision; consuming the pending proposal and updating
   the branch cursor share the existing session commit.
5. Copy/import uses existing record traversal and remapping; nested IDs are
   exact references, not hashes containing previous project/session IDs.

## Boundary consumers and compatibility

| Contract | Consumer | Compatibility rule |
|---|---|---|
| PairObservation, LegacyInput, IterationPolicy | B iteration policy | Accepted roles and scoped immutable inputs; no provider or ledger mutation |
| ContinuationDecision, CandidateAction, ReopeningCondition | E scheduler; B policy | Proposals cannot close claims; E owns dispatch, lifecycle, and budget gates |
| dispatch_checkpoint, selected question, artifact references | D context builder | D projects authorized relevant evidence; it cannot mutate the policy or bypass the hard wire guard |
| LegacyInput.obligations (tuple of scoped review text) | C attention curator, B policy | C will extend this boundary with typed projection and canonical IDs, not replace the authoritative ledger |
| ReopeningCondition | D evidence service, E scheduler | Stable scoped dependency and fingerprint; an acquisition failure is not scientific refutation |
| IterationObservation / Opportunity / PriorAttempt / AdaptiveProposal | research_adaptive_iteration_records.build_checkpoint and selected_question | Policy sees frozen tuples, accepted-pair scope, and typed dependencies; validates candidates without importing persistence or providers |
| iteration_checkpoint.proposal.adaptive | research_adaptive_schedule.after_pair; rq_architecture_profiles; rq experiment replay | Scoped accepted step IDs, candidate/review inventory, selected question, version and frozen revision; scheduler may defer but cannot change disposition or rerank |
| role_context / iteration_dispatch | research_sessions._portfolio_context / _portfolio_role_call / _role_request_payload | Existing wire and budget guard remain authoritative; human priority is delivered via existing targeted interventions, never by adding a policy-generated role |

Before extraction: orchestration directly implements coordinate_decision and reads mutable session state.
After extraction: orchestration calls the record adapter, which constructs the immutable policy input;
the pure policy does not import the adapter. The adapter owns serialization and scoped identity
validation, while the existing scheduler retains final scientific/budget overrides and persistence.
B–E extend these actual seams as their requirements introduce new behavior. Each extension must
update this table and tests, not introduce a parallel state store.

## Outstanding acceptance

CandidateAction and ReopeningCondition now provide the first typed attention
contract; legacy policy emits a scoped candidate when continuing. Additional
B–E implementation-specific extensions belong to their owning tickets. The CI suite
now includes real Save As and bundle export/import checks, plus cancellation and
Resume immediately after persisted predispatch, Investigator, Skeptic, decision,
and pair commit boundaries, including reconstruction from the pre-cancellation durable image.
An actual interrupted dispatch fixture verifies retained unknown budget liability on recovery.
Exact-head test execution must establish their results. Adaptive policy is disabled by default. No
research-quality improvement is claimed. B replaces the proposal, not scientific
validity gates. C–E must not duplicate authoritative scientific state.

## #978 adaptive policy (opt-in, under implementation)

`SIGMA_RESEARCH_ITERATION_POLICY=adaptive-v1` freezes the policy version and
candidate/repeat limits (defaults 6 and 1) on a new paired non-Brainstorm
session. The creation-only environment settings
SIGMA_RESEARCH_ITERATION_CANDIDATE_LIMIT (1–12) and
SIGMA_RESEARCH_ITERATION_REPEAT_LIMIT (1–4) are validated and persisted.
Changing these settings cannot alter an existing session. The normal default
remains legacy. The separate policy module consumes immutable
opportunities and scoped prior attempts; the records adapter owns wire
suggestions, provenance, and checkpoint serialization. No additional call is
introduced. Two optional opportunity suggestions per role, with a legacy next
question and an evidence-linked computational follow-up, fit the six-candidate
cap. An unselected suggestion remains in the accepted role output. A reported
answered/stalled prior opportunity is an attention observation, not proof.

This initial wiring applies a feasible selected question within the existing
scientific/budget guards. A terminal proposal is consumed by the opt-in scheduler
(#981); the legacy scheduler retains its configured protocol. #980 owns durable
cross-turn evidence dependency fingerprints. New opt-in adaptive sessions freeze
repeat_matching=1 in their existing
iteration_policy_config. Missing repeat_matching means revision 0 (exact
matching) and keeps historical sessions unchanged. Revision 1 recognizes
only explicitly equivalent task frames ("Check whether", "Determine whether",
"Test whether"; "Check", "Examine") with identical case-sensitive proposition
and condition fingerprint, action mode and observable target. Accepted prior
selection supplies the provenance; no fuzzy similarity or claim-level equivalence
is inferred. Negation, changed variables/quantifiers and changed evidence
conditions remain distinct. New eligible evidence citations from accepted role
outputs also change the condition fingerprint. Dependency-bound question frames
cannot be reintroduced by an unstructured or dependency-free paraphrase.
Revision 1 identities and repetition checks also bind the specific dependency
ID and condition, independently of the pair-wide evidence fingerprint. Two
otherwise identical questions tied to different sources remain distinct; the
original revision 0 identity and serialized checkpoint shape are unchanged.
On replay, revision 1 validates all candidate IDs, review dispositions, bound
and terminal/reopening consistency before reusing the exact selected question.
The next role's context adds the selected mode and reason; explicit human
priority overrides Supervisor process guidance without granting access or funds.
The existing iteration.adaptive_proposed event links the committed artifact,
accepted step IDs, policy revision, selected candidate/mode and bounded
disposition codes. Reported past outcomes are not independent verification,
and a selected target is projected, not a demonstrated advance.
Arbitrary paraphrases are intentionally not classified. This is a conservative
attention rule, not a scientific disposition. Production-wire and recovery
coverage must establish behavior at the exact reviewed head. Do not claim
research-quality improvement from policy fixtures.


## #979 obligation attention (opt-in, under implementation)

`SIGMA_OBLIGATION_ATTENTION=attention-v1` freezes the version and
`SIGMA_OBLIGATION_ATTENTION_LIMIT` (default 48) at paired session creation.
The attention service receives the complete available strategy ledger before the
normal count cap, selects dispatch copies, and records omission counts and reasons.
Critical objective blockers, current Investigator requirements, incomplete notes,
transitive prerequisites and retractions are protected through the soft byte
budget. The hard whole-request guard is unchanged. Attention never changes
scientific status or grants closure authority. The existing prior-session frozen
snapshot is still bounded; its separately disclosed omissions are not recovered
by this initial projection. The synthetic 199-row case and production wire
fixture are not empirical quality evidence. Model-assisted grouping, durable
administrative operations, source reopening and full historical retrieval remain
outstanding.

The opt-in historical snapshot now has a distinct saved-pool ceiling of 512
rows per strategy and approximately 1 MB total shared evenly across strategies.
It prioritizes critical items and dependencies before routine history, restores
chronological ordering before dispatch, and retains existing omission accounting.
Legacy snapshots keep their original 24-row and 64 KB limits. The larger
snapshot is not itself model context: the attention policy and hard wire guard
still apply. A synthetic 199-row snapshot test checks this distinction. Routine
dependency deferral is reversible when the prerequisite receives an
accepted exact-wire disposition; critical obligations remain visible.

### Optional administrative curation model

The opt-in `SIGMA_OBLIGATION_MODEL_CURATION=true` setting freezes the
model (default `gpt-6-luna`), effort (default `low`), and bounded request
policy in the saved Session. Server configuration variables
`SIGMA_CURATION_MAXIMUM_CALLS`, `SIGMA_CURATION_MINIMUM_CHANGED_ROWS`,
`SIGMA_CURATION_MINIMUM_CYCLE_GAP`, `SIGMA_CURATION_MAXIMUM_ROWS`,
`SIGMA_CURATION_MAXIMUM_PAYLOAD_BYTES` and
`SIGMA_CURATION_OUTPUT_TOKEN_BOUND` override the reviewed defaults. This
uses the current authorized provider, not a separate funding connection.
Streaming transports reserve the reviewed model's full output ceiling.
No administrative call can resolve a scientific obligation. Supported
subsumption is restricted to exact explicitly parenthesized conjuncts of
a proof requirement with identical scope, dependencies and evidence basis.
Other proposed implications remain separate. An authorized targeted human
intervention whose entire text is `Reactivate obligation ID` makes that
open requirement and its dependencies visible for the next target dispatch.
The accepted scientific ledger is unchanged.

### Funding portability

A project may move between authorized funding connections. Curation policy is
frozen independently of funding: each new attempt records its original funding
source, identity digest, provider mode, transport and resource reservation.
The currently authorized connection is revalidated immediately before transport.
A stopped Session may use the existing explicit provider-rebind operation;
settled usage remains attributed to its original payer. Unknown sponsored
liabilities follow the existing sponsored-retirement path, and uncertain
unmetered local Personal calls keep their original history without transferring
their token hold to new sponsor funding. Neither a new funding source nor
a provider error replays an ambiguous historical auxiliary request. Existing
hard-ledger and unresolved paid-liability guards still apply.

## Closure-wave dependency and ownership audit (#1003)

The executable child-module dependency check in
`test_research_iteration_contracts.py::test_child_module_dependency_direction`
checks exact direct SIGMA imports of the policy, adapters, scheduling classifier,
budget, targeted context, context compaction, evidence-dependency and attention/
curation-validation modules. It also checks their internal graph for cycles.
The closure-wave graph covers the policy and projection modules, verification
observations, context access/catalog, curation service, funding, transport
and port, and the source quality/reference helpers. It includes function-local
imports, not only module-level imports. Curation has no reverse session import:
the Session orchestrator assembles a frozen CurationPort of explicit callable
capabilities and owns persistence, authorization, locks and budget mutation.
FundingHeadroom and WaveQuote carry detached preview values; the actual
reservation and settlement use the same authoritative Session ledger. Effectful
callbacks may update the owner's record; scientific policy receives immutable
facts and returns proposals instead.

Before the final optional-evidence I/O port, research_supplied_evidence had
three local reverse imports of research_sessions: acquisition membership,
supplied alternatives and role acquisition read/save. These were real runtime
coupling. The final EvidenceIOPort (#1050) replaces those imports and the
dynamic context resolver with explicit read, save, current_authority and
resolve_requests capabilities, bound by research_sessions._evidence_io_port.
Both optional role acquisition and supplied-alternative discovery use that
port; mandatory compilation without it cannot discover alternatives. Membership,
source-editor authorization, current slot/authority rechecks, durable attempt
journaling and existing locks remain authoritative. The graph test requires
this final service dependency direction, including local imports. Its
verification depends on integrating #1050; the documentation and graph test
alone do not remove the runtime edge.

```mermaid
flowchart TD
  S[Session orchestrator: state, locks, provider and persistence] --> P[Pure iteration policy and typed checkpoints]
  S --> H[Typed scheduling facts and proposals]
  S --> C[Scoped context and evidence observations]
  S --> A[Curation service through explicit CurationPort]
  A --> F[Detached funding preview and existing ledger mutation]
  S --> B[Single research budget ledger]
  F --> B
  S --> E[Optional evidence service through EvidenceIOPort]
  E --> D[Typed acquisition facts and decisions]
  S --> W[Existing durable session and artifact stores]
```

The scheduler's final role-wire recheck projects ReopeningWireFacts, invokes
propose_repark and applies the resulting ReparkProposal in the owner. Parked
strategy reconsideration constructs ReopeningAdmission and immutable human or
evidence reopening facts, then applies only a validated proposal. Peer
selection uses a scoped PeerSelectionScope; verification context annotation
and accepted audit extraction use frozen verification observations. None of
these scientific attention decisions gains authority to spend, fetch, alter
accepted conclusions or commit evidence.

| Boundary | Caller / authoritative owner | Compatibility invariant |
|---|---|---|
| Adaptive checkpoint | research_sessions / accepted pair transaction | Scheduler consumes selected question and accepted step IDs; no reranking |
| after_pair, evidence_reopening, recheck_reopened_dispatch | research_sessions / existing strategy worker | Preview is not delivery; actual wire must match; no grant of access or budget |
| project_attention, dispatch_projection | context assembly / saved scientific ledger | Projection copies only; original IDs, disposition and prerequisite basis retained |
| validate_curation, validate_result, restore_delta | optional curation service / saved auxiliary attempts | Scoped validated administrative proposal only; no closure authority |
| targeted_peer_candidates, select_prior_findings | role context assembly / evidence catalog | Relevance changes selection, not permission; hard guard remains authoritative |
| acquisition_condition, acquisition_decision | optional evidence service / durable acquisition ledger | Changed trusted condition required; unknown pending dispatch not replayed |
| reserve_before_dispatch, settle_after_response, mark_unknown | existing session and auxiliary funding admission | Single hard budget ledger; unknown liability retained |
| budget_diagnostics, schedule diagnostics | session/API, batch CLI, paper input | Observational projection; parked is incomplete, ceilings are not completion targets |

The prerequisite traversal `prerequisite_ids` builds an ID map once and visits
any reachable ID at most once. With V rows and E dependency references, time
and temporary storage are O(V+E), assuming amortized constant-time hash access;
cycles terminate via the visited set. This statement is specific to that
traversal, not all semantic consolidation or context assembly. No optimization
or broader policy redesign follows from the bound alone.

### Recovery and peer evidence constraints

The combined-profile fault matrix exercises the actual provider wire at
predispatch, accepted Investigator, accepted Skeptic, persisted proposal and
committed-pair boundaries, then restores the pre-cancellation durable image,
changes process defaults, resumes and checks exact accepted prefixes, request
hashes, unique IDs, ledger settlements and export/import. Existing external
three-lane and human reopening cases cover park and reactivation boundaries.
This does not substitute for accepted auxiliary/evidence service faults.

A peer request is authorized by the origin-role wire's visible or explicitly
omitted artifact IDs and the matching saved lineage digest. A guessed future
artifact ID or a changed digest must not bypass that fence. A newly committed
peer artifact has a different identity from an old blocked dependency; treating
it as an equivalent prerequisite requires an explicit attributable relationship,
not a general relaxation of peer permissions. The exact peer reopening case is exercised through the actual worker by
`test_new_attributable_peer_result_reopens_parked_pair`, including recovery
and stale, foreign, retracted, corrupt, duplicate and unchanged controls.

The compiler-enabled parity fixture invokes the existing real reference compiler
integration test under frozen legacy and paired contract settings and compares
selected/omitted reference IDs, compact guidance and digest, metered compiler
usage and ordered scientific artifacts. The combined-profile ambiguous HTTP
fixture interrupts a real synthetic receipt after an accepted pair and accepted
next Investigator, then verifies the exact settled prefix and unknown full
reservation after durable recovery and export/import. It does not authorize a
replacement request or claim scientific completion.

The known-peer delivery fixture changes only the offline result-size ceiling
for the initial request and unchanged resume. It retains the previously known
same-session peer ID and saved digest, and then restores the ordinary ceiling
before another explicit Resume. It requires the exact original pair in the
actual reopened Investigator wire, not a new guessed peer identity. The narrow
future contract for a genuinely new peer result would need an explicit scoped
prerequisite request (origin role, receiving strategy, relevant authorized peer
scope, condition identity), trusted immutable artifact attribution after commit,
versioned revalidation before dispatch and negative tests for stale, foreign,
retracted, unrelated and unchanged results. No permission expansion is made here.
The T95 Chrome fixture generates a separate parked project through the real
worker using offline HTTP, then opens it through the real API/UI and checks
visible incomplete status, unused call slots, Resume affordance and saved bytes.

The same five-boundary recovery, ambiguous HTTP dispatch and attributable peer
reactivation fixtures run under both frozen combined deterministic attention-v1
and attention-v2 arms. Each preserves the original scientific and accounting
assertions and validates the saved profile rather than assuming current defaults.
