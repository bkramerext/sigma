# Supervisor effectiveness — matched offline evaluation

Related requirements S8 and S11, ticket #944. The Supervisor remains a process-only
observer with the existing five research dimensions, Light/Heavy modes and provider
settings. No new calls or changes to default model/effort are authorized by this protocol.
Supervisor scores are not independent research-quality measures.

## Comparative design

1. Freeze a sanitized starting project/session snapshot and exact build/settings,
   including objective, enabled strategies, agent models/efforts, role and context
   policies, evidence versions, budget, provider permissions and replay fixture.
   Compute the shared canonical JSON digest of the starting-state object and
   fixed-settings object. Keep the three separately recorded Supervisor settings
   outside fixed settings; exactly one may differ between arms.
2. Use a matched case identifier and vary **one** of Supervisor model, reasoning effort
   or steering (Light versus Heavy). In cheaper-model investigations, compare actual
   recorded model and reasoning-effort pairs; lower effort is a candidate, not proof
   of lower cost. Keep research-agent settings and resource ceilings fixed.
3. Use provider-free replay or frozen historical records where compatible. A replay of
   recorded responses tests the infrastructure and steering policy, not what another
   model would have generated. Do not substitute recorded responses from a different
   wire request in strict replay. Synthetic fixtures exercise the comparison contract.
   If actual matched responses are unavailable, model judgment and live RQ effects
   remain unverified. No default switch based on synthetic results.
4. Have an independent human or approved independent RQ evaluation method assess
   substantive advancement, objective alignment, rigor, evidence, preserved
   uncertainty, intellectual freedom and adverse process steering. Preserve qualitative
   evidence and separate dimensions; never use Supervisor self-scores as RQ.
   Record per-arm independent assessment IDs and evaluation protocol version.
5. Compare reported tokens and API-rate equivalent cost (not subscription cost),
   accepted receipt of interventions, process-safety violations and independent
   dimensions. Use canonical saved attempt/usage and shared metrics where available;
   do not count attempts as accepted guidance or unknown cost as zero.
   Record missing or invalid measurements as unknown and retain the evidence.
6. For multiple cases/seeds report individual matched results, variation and limitations,
   including regressions on hard/slow cases, independent disagreement, local progress,
   evidence blockage and repetitive nudges. Avoid aggregate scores that conceal adverse
   effects. Real stochastic comparisons require separately authorized model runs,
   repeated matched trials and independent validation before any setting change.

## Offline comparator

`sigma.supervisor_evaluation.compare_matched_arms(baseline, candidate,
changed_setting="steering")` accepts saved observations already assessed by an
independent evaluator (including the shared Wave 2 RQ evaluator when available).
Required matching keys: case_id, starting_state_sha256, fixed_settings_sha256,
evaluation_protocol, observation_kind (synthetic/historical/controlled). Arms contain
model, reasoning_effort, steering, quality_source="independent",
independent_assessment_id (distinct per arm) and independent_output_sha256 (SHA-256
of that arm's output). For historical or controlled observations, provide
rq_observation with starting_state, fixed_settings, replay_result (saved result),
output (YELLOW's replay_output projection), reviewed_output_sha256, and independent
assessments. The comparator recomputes both control digests and the output from the
saved result, verifies the independent review's exact output digest, and checks
reported_tokens and API-rate equivalent cost against canonical complete saved
economics (unknown must remain null). It calls YELLOW's rq_benchmarks.evaluate;
absent evaluator or mismatched protocol fails explicitly. The provenance of an
offline execution is still externally established; matching digests are not
authentication or evidence of a causal model effect. Only synthetic contract fixtures may use manually
specified quality_dimensions. Optional numeric observations:
reported_tokens, api_rate_equivalent_usd, received_interventions,
process_safety_violations. The result is a per-dimension/per-observation comparison
with missing deltas left null, not a causal or quality verdict. It does not contact a
provider, mutate a project, generate scores, or choose a model.

Provider-free fixtures in `tests/research_ethos.py` use hypothetical cheaper-effort
and Light/Heavy arms and reject mismatched frozen states, confounded settings and
nonindependent quality inputs. These values are test data only; no matched empirical
cheaper-model or Light/Heavy efficacy results have been established.

## Existing surface and limits

Current Session review data and the existing diagnostic/export surfaces retain
Supervisor assessments. RED adds bounded input-observation metadata to saved
review records, including researcher-facing access limitations separately from
agent-directed guidance; this is not a new panel, tooltip or visible UI control.
If the operator wants a direct researcher-facing display beyond existing diagnostic
exports, propose exposing the read-only access limitations next to the existing
Supervisor observation (not in the participant instructions) and obtain approval
before implementing. No new polling or model requests.

New paired sessions freeze role-policy version 2. Version 1 and unversioned
historical sessions retain their legacy instructions and guidance wire behavior.
Version 2 requests an exact process code (clarify, reflect, uncertainty,
independence, evidence); the server renders fixed non-domain prompts and
never forwards arbitrary proposed guidance. The original proposal is retained
for human inspection, with an explicit not-delivered disposition if invalid.
The final dispatch boundary rejects unrecognized text. No domain blacklist,
additional calls or scientific steering. The saved observation distinguishes
initial selection from bounded final catalog, retrieval and readiness gaps.
Repeated process guidance is suppressed
only when exact action, target and text match a durably received intervention,
and the saved accepted pair output digests and observed access are unchanged,
with no recorded access blocker. This is a conservative recurrence observation,
not a claim of causal effectiveness; unknown or changed conditions do not qualify.
A bounded chain of completed continue reviews may preserve the original
confirmed receipt; any changed/unknown access or output invalidates the chain.
Real accumulating research can change evidence despite repeated output, so
recurrence comparison may be unavailable and is reported as such.

On the combined tree run `uv run --locked --no-sync python tests/research_ethos.py --integrated`
without skipping: this exercises the actual shared independent evaluator and
frozen-state/output/usage negative controls. The standalone suite also checks
three accepted pairs under process-only guidance and actual saved-wire access.
These scripted contract cases are not actual matched model judgments.
