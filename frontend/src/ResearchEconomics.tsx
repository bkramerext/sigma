import type { ReactNode } from 'react';
import './research-economics.css';
import { DiagnosticLabel, DiagnosticSummary } from './DiagnosticDisclosure';
import { diagnosticStatusId } from './diagnosticHoverText';

// The saved projection is the only source of values. Rendering never dispatches,
// reconstructs totals, imputes missing scores, or changes a research decision.
type Row = Record<string, unknown>;
const object = (value: unknown): Row => value && typeof value === 'object' && !Array.isArray(value) ? value as Row : {};
const rows = (value: unknown): Row[] => Array.isArray(value) ? value.filter(item => item && typeof item === 'object' && !Array.isArray(item)) : [];
const label = (value: unknown, fallback = 'Unavailable'): string => typeof value === 'string' && value.trim() ? value : fallback;
const numeric = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const cycleLabel = (value: unknown) => numeric(value) && Number.isInteger(value) ? String(value) : 'Unavailable';
const humanize = (value: unknown) => label(value).replaceAll('_', ' ');
const fields = [
  ['input_tokens', 'Input tokens'],
  ['cached_input_tokens', 'Cached input (subset)'],
  ['output_tokens', 'Output tokens'],
  ['reasoning_tokens', 'Reasoning (subset)'],
  ['api_rate_equivalent_usd', 'API-rate equivalent (USD)'],
] as const;
const dimensions = [
  ['objective_alignment', 'Objective alignment'],
  ['originality', 'Originality'],
  ['substantive_advancement', 'Substantive advancement'],
  ['evidence_validation', 'Evidence & validation'],
  ['research_health', 'Research health'],
] as const;

function amount(value: unknown, cost: boolean): string {
  if (!numeric(value)) return 'Unavailable';
  if (!cost) return value.toLocaleString('en-US');
  if (value > 0 && value < 0.001) return '<$0.001';
  return value.toLocaleString('en-US', { style: 'currency', currency: 'USD', minimumFractionDigits: 3, maximumFractionDigits: 3 });
}

function Usage({ row }: { row: Row }) {
  return <dl className="economics-values">
    {fields.map(([key, title]) => {
      const value = object(row[key]);
      const cost = key === 'api_rate_equivalent_usd';
      const complete = row.inventory_complete === true && numeric(value.total);
      return <div key={key}><dt><DiagnosticLabel id={key}>{title}</DiagnosticLabel></dt><dd>
        {complete ? amount(value.total, cost) : <DiagnosticLabel id="missingUsage">Unavailable</DiagnosticLabel>}
        {!complete && numeric(value.known_subtotal) && <small><DiagnosticLabel id="subtotal">At least {amount(value.known_subtotal, cost)} recorded ({numeric(value.reported_attempts) ? value.reported_attempts : '?'} of {numeric(row.attempts) ? row.attempts : '?'} identified attempts)</DiagnosticLabel></small>}
      </dd></div>;
    })}
    <div><dt><DiagnosticLabel id="inventory">Attempt inventory</DiagnosticLabel></dt><dd>{numeric(row.attempts) ? row.attempts : 'Unavailable'} · <DiagnosticLabel id={row.inventory_complete === true ? 'inventoryComplete' : 'inventoryIncomplete'}>{row.inventory_complete === true ? 'Complete' : 'Incomplete or unknown'}</DiagnosticLabel></dd></div>
  </dl>;
}

function Scope({ name, row, compact = false }: { name: string; row: Row; compact?: boolean }) {
  if (compact) return <section className="economics-usage-row"><h6><DiagnosticLabel id="usage">{name}</DiagnosticLabel></h6><Usage row={row}/></section>;
  return <details className="outcome-subsection economics-scope"><DiagnosticSummary id="usage">{name}</DiagnosticSummary><div className="outcome-subsection-content"><Usage row={row}/></div></details>;
}

function score(row: Row, key: string): number | null {
  const value = object(row.scores)[key];
  return row.committed === true && numeric(value) && value <= 10 ? value : null;
}

function DimensionChart({ slots, dimension, title }: { slots: Row[]; dimension: typeof dimensions[number][0]; title: string }) {
  const x = (index: number) => 28 + (slots.length === 1 ? 132 : index * 264 / Math.max(1, slots.length - 1));
  const y = (value: number) => 110 - value * 10;
  const values = slots.map(row => score(row, dimension));
  return <figure className="economics-chart">
    <figcaption><DiagnosticLabel id={dimension}>{title}</DiagnosticLabel></figcaption>
    <svg viewBox="0 0 304 136" role="img" aria-label={title + ' over recorded review slots, scale zero to ten'}>
      {[0, 5, 10].map(value => <g key={value}><text x="3" y={y(value) + 4} fontSize="10" fill="currentColor">{value}</text><line x1="28" x2="292" y1={y(value)} y2={y(value)} stroke="currentColor" opacity=".22"/></g>)}
      {values.map((value, index) => {
        const previous = values[index - 1];
        const from = slots[index - 1]?.cycle;
        const to = slots[index].cycle;
        // Preserve retry order, and do not bridge either an explicit missing
        // review or an unobserved cycle in the saved timeline.
        return value !== null && index > 0 && previous != null && numeric(from) && numeric(to) && to >= from && to - from <= 1
          ? <line key={index} data-score-segment="true" x1={x(index - 1)} x2={x(index)} y1={y(previous)} y2={y(value)} stroke="currentColor" strokeWidth="1.6"/> : null;
      })}
      {values.map((value, index) => value === null
        ? <text key={index} data-missing-score="true" x={x(index)} y="130" textAnchor="middle" fontSize="12" fill="currentColor">×</text>
        : <circle key={index} cx={x(index)} cy={y(value)} r="3" fill="currentColor"/>)}
    </svg>
    <small>× = unavailable review; gaps are not interpolated. Exact values below.</small>
  </figure>;
}

function Timeline({ value }: { value: unknown }) {
  const groups = new Map<string | null, Row[]>();
  for (const row of rows(value)) {
    const id = typeof row.strategy_id === 'string' && row.strategy_id ? row.strategy_id : null;
    const group = groups.get(id) ?? [];
    group.push(row);
    groups.set(id, group);
  }
  return <details className="outcome-subsection economics-group economics-peer"><DiagnosticSummary id="supervisor">Supervisor dimensions over time</DiagnosticSummary><section className="outcome-subsection-content" aria-label="Supervisor longitudinal dimensions">
    <p>Recorded process observations, not independent research quality. Fixed 0–10 scale; missing assessments are not zero.</p>
    {!groups.size && <p>No recorded Supervisor assessments.</p>}
    {[...groups.entries()].map(([id, slots], groupIndex) => <details key={groupIndex} className="outcome-subsection economics-scope">
      <DiagnosticSummary id="supervisor">Supervisor timeline · Strategy {id ?? 'unattributed'}</DiagnosticSummary><div className="outcome-subsection-content">
      <div className="economics-charts">{dimensions.map(([key, title]) => <DimensionChart key={key} slots={slots} dimension={key} title={title}/>)}</div>
      <details className="outcome-subsection economics-scope"><DiagnosticSummary id="reviewSlots">Recorded review slots</DiagnosticSummary><div className="outcome-subsection-content">
      {slots.map((slot, index) => <details className="outcome-subsection economics-slot" key={index}>
        <DiagnosticSummary id="recordedSlot">Cycle {cycleLabel(slot.cycle)} · slot {index + 1} · {humanize(slot.status)}</DiagnosticSummary>
        <dl className="economics-values">
          {dimensions.map(([key, title]) => <div key={key}><dt><DiagnosticLabel id={key}>{title}</DiagnosticLabel></dt><dd>{score(slot, key) ?? <DiagnosticLabel id="missingScore">Unavailable</DiagnosticLabel>}</dd></div>)}
          <div><dt><DiagnosticLabel id="latch">Latch</DiagnosticLabel></dt><dd>{slot.latch === true ? 'Recorded as latched' : slot.latch === false ? 'Recorded as not latched' : 'Not recorded'}</dd></div>
        </dl>
      </details>)}
      </div></details></div>
    </details>)}
  </section></details>;
}

function Advisory({ value }: { value: unknown }) {
  const row = object(value);
  const state = row.state;
  const explanation = state === 'review_possible_diminishing_returns' ? 'Review possible diminishing returns — independently assessed saved windows showed no material supported objective contribution.'
    : state === 'mixed_or_observed_advancement' ? 'Mixed or observed advancement in independently assessed saved windows.'
    : state === 'prerequisite_review' ? 'Review recorded prerequisites or blockers; this is not a stagnation finding.'
    : 'Insufficient independent evidence to assess diminishing returns.';
  const blockers = Array.isArray(row.blockers) ? rows(row.blockers) : rows(row.recorded_blockers);
  const categories = object(row.provider_limit_categories);
  return <details className="outcome-subsection economics-peer"><DiagnosticSummary id="advisory">Research advisory</DiagnosticSummary><section className="outcome-subsection-content" aria-label="Research advisory">
    <p>{explanation}</p>
    <p>Advisory only — no automatic stop. Difficult, worthwhile research can have long periods without a resolved result.</p>
    <h6><DiagnosticLabel id="advisoryBlockers">Recorded blockers</DiagnosticLabel></h6>
    {blockers.length ? <ul>{blockers.map((item, index) => <li key={index}><DiagnosticLabel id="advisoryCode">{humanize(item.kind)} · {humanize(item.code)}</DiagnosticLabel>{typeof item.source_id === 'string' && <> · source {item.source_id}</>}</li>)}</ul>
      : <p>{Array.isArray(row.blockers) || Array.isArray(row.recorded_blockers) ? 'No blockers recorded in this inventory.' : 'Blocker inventory unavailable.'}</p>}
    <h6><DiagnosticLabel id="advisoryLimits">Provider access and limits</DiagnosticLabel></h6>
    {Object.entries(categories).filter(([, count]) => numeric(count)).length ? <ul>{Object.entries(categories).filter(([, count]) => numeric(count)).map(([key, count]) => <li key={key}><DiagnosticLabel id={diagnosticStatusId('provider', key)}>{humanize(key)}</DiagnosticLabel>: {String(count)}</li>)}</ul> : <p>No provider-limit counts available.</p>}
    <p>Provider access and recovery are not scientific closure.</p>
  </section></details>;
}

export default function ResearchEconomics({ value, children }: { value: unknown; children?: ReactNode }) {
  const data = object(value);
  if (data.version !== 1) return <div className="research-economics" aria-label="Research measurement details">{children}
    <details className="outcome-subsection economics-peer"><DiagnosticSummary id="usage">Token usage</DiagnosticSummary><div className="outcome-subsection-content"><p className="outcome-unavailable">Detailed token economics and longitudinal observations are unavailable for this session.</p></div></details>
    <details className="outcome-subsection economics-peer"><DiagnosticSummary id="supervisor">Supervisor dimensions over time</DiagnosticSummary><div className="outcome-subsection-content"><p className="outcome-unavailable">Recorded Supervisor assessments are unavailable for this session.</p></div></details>
    <details className="outcome-subsection economics-peer"><DiagnosticSummary id="advisory">Research advisory</DiagnosticSummary><div className="outcome-subsection-content"><p className="outcome-unavailable">Research advisory is unavailable for this session.</p></div></details>
  </div>;
  return <div className="research-economics" aria-label="Research measurement details">{children}
    <details className="outcome-subsection economics-peer"><DiagnosticSummary id="usage">Token usage</DiagnosticSummary><section className="outcome-subsection-content" aria-label="Token usage">
      <p>{label(object(data.definitions).price_basis, 'Historical pricing basis unavailable.')} Cached input is part of input; reasoning is part of output. Costs are estimates, not a provider bill or subscription allowance.</p>
      <h6><DiagnosticLabel id="sessionTotals">Session totals</DiagnosticLabel></h6><Usage row={object(data.session)}/>
      <details className="outcome-subsection economics-group"><DiagnosticSummary id="roles">Usage breakdown</DiagnosticSummary><div className="outcome-subsection-content economics-breakdown">
      <h6><DiagnosticLabel id="roles">By role</DiagnosticLabel></h6>{rows(data.roles).map((row, index) => <Scope compact key={index} name={'Role · ' + humanize(row.role)} row={row}/>)}
      <h6><DiagnosticLabel id="strategies">By strategy and turn</DiagnosticLabel></h6>
      {rows(data.strategies).map((row, index) => <Scope compact key={index} name={'Strategy · ' + label(row.strategy_id, 'unattributed')} row={row}/>)}
      {rows(data.turns).map((row, index) => <Scope key={index} name={'Turn · ' + label(row.strategy_id, 'unattributed') + ' · cycle ' + cycleLabel(row.cycle) + ' · ' + humanize(row.role)} row={row}/>)}
      <h6><DiagnosticLabel id="unattributed">Unattributed usage</DiagnosticLabel></h6>{Object.entries(object(data.unattributed_usage)).map(([key, row]) => <Scope compact key={key} name={'Unknown ' + humanize(key)} row={object(row)}/>)}
      </div></details><details className="outcome-subsection economics-scope"><DiagnosticSummary id="receipts">Attempt receipts and recovery</DiagnosticSummary><div className="outcome-subsection-content">
        {rows(data.attempts).map((row, index) => <details className="outcome-subsection economics-slot" key={index}>
          <DiagnosticSummary id="receiptState">{humanize(row.role)} · {label(row.strategy_id, 'unattributed')} · cycle {cycleLabel(row.cycle)} · {humanize(row.status)}</DiagnosticSummary>
          <p><DiagnosticLabel id="receiptState">{humanize(row.receipt)} receipt</DiagnosticLabel> · <DiagnosticLabel id={diagnosticStatusId('attempt', row.status)}>{humanize(row.status)}</DiagnosticLabel> · <DiagnosticLabel id={diagnosticStatusId('attempt', row.attempt_status)}>{humanize(row.attempt_status)}</DiagnosticLabel> · <DiagnosticLabel id={['partial', 'partial_reported'].includes(String(row.usage_status)) ? 'partialReported' : 'usage'}>usage {humanize(row.usage_status)}</DiagnosticLabel>{typeof row.automatic_retry_of === 'string' && <> · <DiagnosticLabel id="retryOf">retry of {row.automatic_retry_of}</DiagnosticLabel></>}{numeric(row.resume_sequence) && <> · <DiagnosticLabel id="resumeSequence">resume sequence {row.resume_sequence}</DiagnosticLabel></>}</p>
          <dl className="economics-values">{fields.map(([key, title]) => <div key={key}><dt><DiagnosticLabel id={key}>{title}</DiagnosticLabel></dt><dd>{amount(row[key], key === 'api_rate_equivalent_usd')}</dd></div>)}</dl>
        </details>)}
        <p><DiagnosticLabel id="unrecordedAttempts">Unrecorded attempts</DiagnosticLabel>: {numeric(data.unrecorded_attempts) ? data.unrecorded_attempts : 'Unavailable'} · <DiagnosticLabel id="notDispatched">Not dispatched</DiagnosticLabel>: {numeric(data.not_dispatched_attempts) ? data.not_dispatched_attempts : 'Unavailable'}</p>
      </div></details>
    </section></details>
    <Timeline value={data.supervisor_timeline}/>
    <Advisory value={data.advisory}/>
  </div>;
}
