import './research-diagnostics.css';
import { DiagnosticLabel, DiagnosticSummary } from './DiagnosticDisclosure';
import { diagnosticStatusId, getDiagnosticHoverText } from './diagnosticHoverText';

type Row = Record<string, unknown>;
const row = (value: unknown): Row => value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Row : {};
const rows = (value: unknown): Row[] => Array.isArray(value) ? value.map(row) : [];
const number = (value: unknown): number | null => typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
const count = (value: unknown) => number(value)?.toLocaleString() ?? 'Unknown';
const money = (value: unknown) => number(value) === null ? 'Unknown' : '$' + number(value)!.toLocaleString(undefined, { maximumFractionDigits: 8 });
const label = (value: unknown, labels: Record<string, string>, fallback = 'Unknown') => typeof value === 'string' && Object.prototype.hasOwnProperty.call(labels, value) ? labels[value] : fallback;
const roleLabels = { investigator: 'Investigator', skeptic: 'Skeptic', supervisor: 'Supervisor', compiler: 'Compiler', reference_compiler: 'Compiler' };
const blockerLabels = {
  actual_access_unknown: 'Actual request access unknown',
  incomplete_peer_argument: 'Incomplete peer argument',
  saved_peer_output_access_limited: 'Saved peer output access limited',
  mandatory_source_omitted: 'Mandatory source omitted',
  uploaded_source_access_limited: 'Uploaded source access limited',
  methodology_excerpt_unavailable: 'Methodology excerpt unavailable',
  methodology_extraction_limited: 'Methodology extraction limited',
  final_context_access_gap: 'Final context access gap',
  final_retrieval_gap: 'Final retrieval gap',
  mandatory_source_readiness_gap: 'Mandatory source readiness gap',
  optional_source_readiness_gap: 'Optional source readiness gap',
  blocked_obligations_in_context: 'Blocked obligations in context',
  optional_source_extraction_limited: 'Optional source extraction limited',
};
const retrievalLabels = {
  external_service_unavailable: 'External service unavailable',
  omitted_dispatch_budget: 'Omitted by dispatch budget',
  source_changed_since_previous_attempt: 'Source changed',
  omitted_or_invalid_passage: 'Omitted or invalid passage',
  conflicting_source_identity: 'Conflicting source identity',
  saved_original_not_available: 'Saved original unavailable',
  omitted_result_budget: 'Omitted by result budget',
  peer_lineage_not_checked: 'Peer lineage not checked',
  not_found: 'Not found',
  not_found_or_inaccessible: 'Not found or inaccessible',
  missing: 'Missing',
  omitted: 'Omitted',
  unavailable: 'Unavailable',
  denied: 'Denied',
  ambiguous: 'Ambiguous',
  history_unavailable: 'History unavailable',
  not_authorized: 'Not authorized',
  no_match: 'No match',
  retracted: 'Retracted',
  unknown: 'Unknown',
};
const providerLabels = {
  subscription_usage_exhausted: 'Subscription usage exhausted',
  quota_or_billing_exhausted: 'Quota or billing exhausted',
  rate_limited: 'Rate limited',
  http_429_unspecified: 'HTTP 429 (cause unspecified)',
  rate_limit_unspecified: 'Rate limit (cause unspecified)',
  provider_limit_unspecified: 'Provider limit (cause unspecified)',
};
const attemptLabels = {
  failed: 'Failed', interrupted: 'Interrupted', incomplete: 'Incomplete', running: 'In progress',
  skipped_budget: 'Skipped: budget', skipped_connection: 'Skipped: connection',
  failed_preflight: 'Preflight failed', rejected: 'Rejected', unknown: 'Unknown usage',
  dispatched_unknown: 'Dispatch outcome unknown', not_dispatched: 'Not dispatched',
  reserved: 'Reserved', settled: 'Settled', unknown_supervisor_abandoned: 'Unknown Supervisor liability retained',
  unknown_compiler_abandoned: 'Unknown compiler liability retained',
};
const safeGuidance = new Set([
  'Could you clarify your own claim and its assumptions?',
  'What has changed in your own reasoning?',
  'Could you distinguish your own established and unresolved points?',
  'Would independent reflection help you articulate your own perspective?',
  'Could you distinguish what you have checked from what remains uncertain?',
]);
const isProblem = (attempt: Row) => ['failed', 'interrupted', 'incomplete', 'running', 'skipped_budget', 'skipped_connection', 'failed_preflight', 'rejected'].includes(String(attempt.status)) ||
  ['unknown', 'dispatched_unknown', 'reserved', 'rejected', 'unknown_supervisor_abandoned', 'unknown_compiler_abandoned'].includes(String(attempt.attempt_status));
function observedAt(value: unknown) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}T/.test(value)) return 'Time unknown';
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toLocaleString() : 'Time unknown';
}
function Blocker({ item }: { item: Row }) {
  const counts = row(item.counts);
  return <li>{label(item.role, roleLabels, 'Participant')}: <DiagnosticLabel id={diagnosticStatusId("blocker", item.kind)}>{label(item.kind, blockerLabels, 'Unclassified access limitation')}</DiagnosticLabel>
    {item.kind === 'final_context_access_gap' && <> · <DiagnosticLabel id="contextCategory">{label(item.category, { own: 'Own', prior: 'Prior', continuation: 'Continuation', peer: 'Peer' }, 'Source')}</DiagnosticLabel> · <DiagnosticLabel id="contextStatus">{label(item.status, { omitted: 'Omitted', pointer_only: 'Pointer only', conflicted: 'Conflicted' })}</DiagnosticLabel></>}
    {number(item.count) !== null && <> · <DiagnosticLabel id="observationCount">{count(item.count)} observations</DiagnosticLabel></>}
    {item.kind === 'final_retrieval_gap' && <ul>{Object.entries(retrievalLabels).filter(([key]) => (number(counts[key]) ?? 0) > 0).map(([key, name]) => <li key={key}><DiagnosticLabel id={diagnosticStatusId("retrieval", key)}>{name}</DiagnosticLabel>: {count(counts[key])}</li>)}</ul>}
  </li>;
}
export default function ResearchDiagnostics({ session, path, guest }: { session: unknown; path: string; guest: boolean }) {
  const saved = row(session);
  const outcome = row(saved.outcome);
  const metrics = row(outcome.metrics);
  const sources = row(metrics.sources);
  // Never project diagnostics from an unrelated session. Authorization of the
  // owning record and log remains at the existing server boundary.
  if (guest || typeof saved.id !== 'string' || (sources.session_id != null && sources.session_id !== saved.id)) return null;
  const resources = row(metrics.resources);
  const economics = row(metrics.economics);
  const usage = row(economics.session);
  const optimization = row(economics.context_optimization);
  const recordedOptimization = row(optimization.recorded_projection);
  const recordedBasis = 'recorded_native_projection_not_raw_wire_replay';
  const reviews = rows(saved.supervisor_reviews);
  const recent = reviews.slice(-8);
  const attempts = rows(economics.attempts);
  const compiler = row(row(outcome.source_material).compilation);
  const fallbackAttempts: Row[] = [
    ...rows(saved.steps),
    ...reviews.map(review => ({ ...review, role: 'supervisor' })),
    ...rows(compiler.attempts).map(attempt => ({ ...attempt, role: 'compiler' })),
  ];
  const problemAttempts = (attempts.length ? attempts : fallbackAttempts).filter(isProblem);
  const categories = row(resources.provider_limit_categories);
  const liability = row(resources.ledger_call_counts);
  const heldCost = row(resources.ledger_cost_bound_usd_by_status);
  const capabilities = row(resources.tool_capabilities);
  const blockerCount = recent.reduce((sum, review) => sum + rows(row(review.input_observation).researcher_access_blockers).length, 0);
  const stoppedByUser = saved.termination_reason_code === 'user_stop' || (saved.status === 'stopped' && typeof saved.message === 'string' && /stopped by user|stopped by you/i.test(saved.message));
  const tokenSummary = (field: string) => {
    const metric = row(usage[field]);
    if (number(metric.total) !== null) return count(metric.total);
    return number(metric.known_subtotal) !== null ? `${count(metric.known_subtotal)} known subtotal; total unknown` : 'Total unknown; no known subtotal';
  };
  return <details className="outcome-subsection research-diagnostics" data-testid="research-diagnostics-disclosure">
    <DiagnosticSummary id="diagnostics">Research Diagnostics</DiagnosticSummary>
    <div className="outcome-subsection-content research-diagnostics-content">
      <p>Recorded observations, not live probes or research instructions. Missing historical data remains unknown.</p>
      <p>{blockerCount} recent blocker observations · {problemAttempts.length} recorded problem attempts</p>
      <details className="outcome-subsection diagnostic-group"><DiagnosticSummary id="evidence">Evidence and access — for the researcher</DiagnosticSummary><section className="outcome-subsection-content" aria-label="Evidence and access">
        {!recent.length && <p>No saved Supervisor access observations; access unknown.</p>}
        {reviews.length > recent.length && <p>{reviews.length - recent.length} earlier reviews not shown; see Session log.</p>}
        {recent.map((review, index) => {
          const obs = row(review.input_observation);
          const blockers = rows(obs.researcher_access_blockers);
          return <details className="outcome-subsection diagnostic-record" key={index}><DiagnosticSummary id="evidence">Review {reviews.length - recent.length + index + 1}{number(review.cycle) !== null ? ` · Pair ${count(review.cycle)}` : ''} · {blockers.length} recorded blockers</DiagnosticSummary>
            {!Array.isArray(obs.researcher_access_blockers) ? <p>Access observation unknown.</p> : !blockers.length ? <p>No blockers recorded in this observation.</p> : <ul>{blockers.slice(0, 12).map((item, i) => <Blocker key={i} item={item}/>)}</ul>}
            {blockers.length > 12 && <p>{blockers.length - 12} additional blocker observations not shown.</p>}
          </details>;
        })}
        <p>Access limitations are not evidence of poor agent behavior. Optional omissions do not imply mandatory evidence is missing.</p>
      </section></details>
      <details className="outcome-subsection diagnostic-group"><DiagnosticSummary id="guidance">Agent process guidance — separate from infrastructure</DiagnosticSummary><section className="outcome-subsection-content" aria-label="Agent process guidance">
        {!recent.length && <p>No recorded guidance; delivery unknown.</p>}
        {recent.map((review, index) => {
          const assessment = row(review.assessment);
          const guidance = typeof assessment.guidance === 'string' && safeGuidance.has(assessment.guidance) ? assessment.guidance : null;
          const access = row(row(review.input_observation).participant_access);
          const receiptLabels = { accepted_response_not_acknowledgment: 'Receipt observed (not acknowledgment)', uncertain: 'Receipt uncertain', none_in_saved_request: 'None in saved request' };
          return <details className="outcome-subsection diagnostic-record" key={index}><DiagnosticSummary id="guidance">Review {reviews.length - recent.length + index + 1} · {assessment.action === 'continue' ? 'No intervention' : guidance && ['nudge', 'redirect'].includes(String(assessment.action)) ? guidance : 'Guidance unavailable or not a safe process template'}</DiagnosticSummary>
            <p><DiagnosticLabel id="receiptGuidance">Prior guidance receipt</DiagnosticLabel>: Investigator — <DiagnosticLabel id="guidanceDelivery">{label(row(access.investigator).guidance_receipt, receiptLabels)}</DiagnosticLabel>; Skeptic — <DiagnosticLabel id="guidanceDelivery">{label(row(access.skeptic).guidance_receipt, receiptLabels)}</DiagnosticLabel>.</p>
            {review.recurrence_status === 'exact_observed_recurrence_suppressed' && <p><DiagnosticLabel id="guidanceRecurrence">Repeated guidance suppressed</DiagnosticLabel>; causal effect not established.</p>}
          </details>;
        })}
      </section></details>
      <details className="outcome-subsection diagnostic-group"><DiagnosticSummary id="funding">Provider and funding</DiagnosticSummary><section className="outcome-subsection-content" aria-label="Provider and funding">
        {stoppedByUser ? <p>Stopped by user; previous dispatch liability may remain.</p> : saved.provider_usage_limited === true ? <p>Provider usage exhausted. Review existing stop guidance before Resume.</p> : null}
        <ul>{Object.entries(providerLabels).filter(([key]) => (number(categories[key]) ?? 0) > 0).map(([key, name]) => <li key={key}><DiagnosticLabel id={diagnosticStatusId("provider", key)}>{name}</DiagnosticLabel>: {count(categories[key])}</li>)}</ul>
        {!problemAttempts.length && <p>No problem attempts in the available inventory; missing history may be unknown.</p>}
        {problemAttempts.length > 0 && <ul>{problemAttempts.slice(-8).map((attempt, index) => <li key={index}>{label(attempt.role, roleLabels, 'Unattributed role')} · <DiagnosticLabel id={diagnosticStatusId("attempt", attempt.status)}>{label(attempt.status, attemptLabels)}</DiagnosticLabel> · <DiagnosticLabel id={diagnosticStatusId("attempt", attempt.attempt_status)}>{label(attempt.attempt_status, attemptLabels)}</DiagnosticLabel>{number(attempt.cycle) !== null && <> · Pair {count(attempt.cycle)}</>}</li>)}</ul>}
        {problemAttempts.length > 8 && <p>{problemAttempts.length - 8} earlier problem attempts not shown.</p>}
        <p><DiagnosticLabel id="input_tokens">Input tokens</DiagnosticLabel>: <DiagnosticLabel id={number(row(usage.input_tokens).total) === null ? "subtotal" : "input_tokens"}>{tokenSummary('input_tokens')}</DiagnosticLabel>. <DiagnosticLabel id="output_tokens">Output tokens</DiagnosticLabel>: <DiagnosticLabel id={number(row(usage.output_tokens).total) === null ? "subtotal" : "output_tokens"}>{tokenSummary('output_tokens')}</DiagnosticLabel>.</p>
        <p><DiagnosticLabel id="api_rate_equivalent_usd">Recorded API-rate equivalent</DiagnosticLabel>: {money(row(usage.api_rate_equivalent_usd).total)} (not actual charges). <DiagnosticLabel id="reservedTokens">Reserved tokens</DiagnosticLabel>: {count(resources.reserved_tokens)}. <DiagnosticLabel id="reservedCost">Reserved cost</DiagnosticLabel>: {money(resources.reserved_cost_usd)}.</p>
        <p><DiagnosticLabel id="ledgerStatus">Ledger inventory</DiagnosticLabel>: <DiagnosticLabel id="ledgerStatus">{resources.ledger_inventory_complete === true ? 'Complete' : 'Unknown or incomplete'}</DiagnosticLabel>.</p>
        <ul>{['unknown', 'unknown_supervisor_abandoned', 'unknown_compiler_abandoned', 'reserved'].filter(key => (number(liability[key]) ?? 0) > 0).map(key => <li key={key}><DiagnosticLabel id={diagnosticStatusId("attempt", key)}>{label(key, attemptLabels)}</DiagnosticLabel>: {count(liability[key])} · <DiagnosticLabel id="retainedBound">retained bound</DiagnosticLabel> {money(heldCost[key])}</li>)}</ul>
        <p>Unknown usage is not zero. Opening this disclosure never retries a request. Existing Resume safeguards remain in effect.</p>
      </section></details>
      {optimization.version === 1 && (row(optimization.config).compression === true || row(optimization.config).compact_json === true || row(optimization.config).toon === true) && <details className="outcome-subsection diagnostic-group"><DiagnosticSummary id="usage">Context compression</DiagnosticSummary><section className="outcome-subsection-content" aria-label="Context compression">
        <p>{count(optimization.measured_attempts)} of {count(optimization.identified_role_attempts)} identified role attempts measured{optimization.coverage_complete !== true ? ' (partial coverage)' : ''}.</p>
        <p>Context bytes: {count(optimization.baseline_context_bytes)} → {count(optimization.final_context_bytes)}. Saved: {count(optimization.saved_context_bytes)} bytes{number(optimization.saved_context_percent) !== null ? ' (' + Number(optimization.saved_context_percent).toFixed(1) + '%)' : ''}.</p>
        <p>Serialized request bytes saved: {count(optimization.saved_request_bytes)}. Applied: {count(optimization.applied_attempts)} · fallback: {count(optimization.fallback_attempts)}.</p>
        {number(optimization.saved_tokens) !== null ? <p>Estimated context token savings: {Number(optimization.saved_tokens).toLocaleString('en-US')}{number(optimization.saved_tokens_percent) !== null ? ' (' + Number(optimization.saved_tokens_percent).toFixed(1) + '%)' : ''} · {count(optimization.token_measured_attempts)} measured attempts. Local o200k_base proxy, not a verified GPT-6 tokenizer or billed usage.</p> : <p>Local token estimate unavailable. Bytes are not tokens.</p>}
        <p>Only independently verified raw-wire measurements are credited above. Provider-reported usage remains separate.</p>
        {attempts.filter(attempt => row(attempt.context_optimization).status != null).map((attempt, index) => {
          const measured = row(attempt.context_optimization);
          return <p key={index}>{label(attempt.role, roleLabels, 'Unattributed role')} · Pair {count(attempt.cycle)} · {String(measured.status)} · {count(measured.saved_context_bytes)} context bytes saved</p>;
        })}
        {recordedOptimization.basis === recordedBasis && (number(recordedOptimization.attempts) ?? 0) > 0 && <div data-testid="recorded-compression-projection">
          <p><strong>Recorded compression projection (not independently verified)</strong></p>
          <p>{count(recordedOptimization.attempts)} recorded role attempts. Context bytes: {count(recordedOptimization.baseline_context_bytes)} → {count(recordedOptimization.final_context_bytes)}. Recorded reduction: {count(recordedOptimization.saved_context_bytes)} context bytes.</p>
          <p>Applied: {count(recordedOptimization.applied_attempts)} · fallback: {count(recordedOptimization.fallback_attempts)}.</p>
          <p>These saved native projections are not raw-wire replay evidence. They do not count toward verified coverage, request or token savings, or billing.</p>
          {attempts.filter(attempt => row(attempt.recorded_context_optimization).basis === recordedBasis && row(attempt.context_optimization).status == null).map((attempt, index) => {
            const recorded = row(attempt.recorded_context_optimization);
            return <p key={index}>{label(attempt.role, roleLabels, 'Unattributed role')} · Pair {count(attempt.cycle)} · {label(recorded.status, { applied: 'Applied', unchanged: 'Unchanged', fallback: 'Fallback' })} · {count(recorded.saved_context_bytes)} recorded context bytes reduced</p>;
          })}
        </div>}
      </section></details>}
      <details className="outcome-subsection diagnostic-group"><DiagnosticSummary id="capability">Execution capability</DiagnosticSummary><section className="outcome-subsection-content" aria-label="Execution capability">
        {(['python', 'sagemath'] as const).map(runtime => {
          const tool = row(capabilities[runtime]);
          const step = rows(saved.steps).find(item => item.id === tool.step_id);
          return <p key={runtime}><strong><DiagnosticLabel id="runtime">{runtime === 'python' ? 'Python' : 'SageMath'}</DiagnosticLabel>:</strong> {tool.available === true ? 'Available at saved observation' : tool.available === false ? 'Unavailable at saved observation' : 'Availability unknown'} · {observedAt(tool.observed_at)}{step && <> · {label(step.role, roleLabels, 'Participant')}{number(step.cycle) !== null && <> · Pair {count(step.cycle)}</>}</>}.</p>;
        })}
        <p>Availability is historical, not a current runtime probe. No recorded executions does not mean a runtime is unavailable.</p>
      </section></details>
      <p className="research-diagnostics-log"><a className="text-view-link" data-tooltip={getDiagnosticHoverText("diagnosticsLog")} href={`/session?${new URLSearchParams({ session_log: saved.id, path })}`}>Inspect authorized saved diagnostics in the Session log</a>.</p>
    </div>
  </details>;
}
