# Supervisor effectiveness — matched offline evaluation

Related requirements S8 and S11, ticket #944. The Supervisor remains a process-only
observer with the existing five research dimensions, Light/Heavy modes and provider
settings. No new calls or changes to default model/effort are authorized by this protocol.
Supervisor scores are not independent research-quality measures.

## Comparative design

1. Freeze a sanitized starting project/session snapshot and exact build/settings,
   including objective, enabled strategies, agent models/efforts, role and context
   policies, evidence versions, budget, provider permissions and replay fixture.
   Compute SHA-256 of the starting-state bytes and a canonical fixed-settings record
   excluding exactly the Supervisor setting being tested.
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
rq_observation with the frozen output (including finding_ids and evidence_ids)
and the independent assessments. The comparator verifies the output digest
and calls YELLOW's rq_benchmarks.evaluate; absent evaluator or mismatched
protocol fails explicitly. Only synthetic contract fixtures may use manually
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

The role-policy revision is frozen for newly created paired sessions; historical
sessions retain their legacy instructions. Repeated process guidance is suppressed
only when exact action, target and text match a durably received intervention,
and the saved accepted pair output digests and observed access are unchanged,
with no recorded access blocker. This is a conservative recurrence observation,
not a claim of causal effectiveness; unknown or changed conditions do not qualify.
