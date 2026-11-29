import { lazy, Suspense, useEffect, useRef, useState, type ComponentType, type ReactNode } from 'react';
import './persistent-research-knowledge.css';
import { useProjectDisclosureReset, useProjectDisclosureResetGeneration } from './project-disclosure-reset';
import { knowledgeTip, getKnowledgeHoverText, type KnowledgeHoverTextId } from './knowledgeHoverText';

type EvidencePointer = { project_id: string; session_id: string; session_number: number; artifact_id: string; available: true };
type Reference = EvidencePointer | { available: false };
type History = { truncated?: boolean; kind?: string; event_type?: string; text?: string; status?: string; previous_status?: string; observed_at?: string; merge_at?: string; alias_id?: string; rationale?: string; basis_validation?: string };
type Obligation = {
  obligation_id: string; text: string | null; text_complete: boolean; status: string; reported_status: string; kind?: string;
  justification_status?: string; rationale?: string; first_observed_at?: string; last_observed_at?: string;
  chronology_status?: string; importance?: { level?: string; reason?: string } | null;
  depends_on: string[]; blocking_dependencies: string[]; dependency_rationale?: string; omitted_dependency_count: number;
  alias_ids: string[]; alias_count: number; alias_observations: History[]; omitted_alias_event_count: number; source_refs: Reference[]; omitted_source_count: number;
  original_observations: History[]; omitted_original_count: number; disposition_history: History[];
  omitted_disposition_count: number; acquisition_access_status?: string | null;
};
type Ledger = {
  coverage_status: string; counts: Record<string, number> | null; reported_counts: Record<string, number> | null;
  rows: Obligation[]; omitted_row_count: number | null; unavailable_session_count: number;
  chronology_status?: string; alias_history_complete?: boolean;
};
type Snapshot = { project_id: string; snapshot_revision: string | null; obligations: Ledger; source_quality: unknown };
type Props = { path: string; projectId: string; visible: boolean; revision: string; onEvidence: (source: EvidencePointer) => void };

// Independent worker branches intentionally contain only their owned component.
// The integrated acceptance test requires the real source helper and component.
const sourceModules = import.meta.glob<{ default: ComponentType<{ value: unknown }> }>('./SourceQuality.tsx');
const sourceLoader = sourceModules['./SourceQuality.tsx'];
const SourceQuality = sourceLoader ? lazy(sourceLoader) : null;

const labels: Record<string, string> = {
  unresolved: 'Unresolved', actionable: 'Actionable', blocked: 'Blocked', addressed: 'Addressed',
  superseded: 'Superseded', retracted: 'Retracted', unknown: 'Unknown',
  accepted_exact_wire: 'Supported by accepted request', accepted_basis_unavailable: 'Accepted basis unavailable',
  reopened: 'Reopened', basis_retracted: 'Basis retracted', prerequisite_unavailable_or_invalidated: 'Prerequisite unavailable or invalidated',
  chronology_unavailable: 'Chronology unavailable', cross_session_order_unavailable: 'Cross-session order unavailable',
  substantive: 'Substantive', context_access: 'Context access', administrative: 'Administrative',
  inspection: 'Inspection', mixed: 'Mixed', recorded_unverified: 'Recorded, unverified',
};
const label = (value?: string | null) => value ? labels[value] ?? value.replaceAll('_', ' ') : 'Unknown';
const dateLabel = (value?: string | null) => value || 'Unknown time';
const statuses = ['unresolved', 'actionable', 'blocked', 'addressed', 'superseded', 'retracted', 'unknown'] as const;
function statusTip(value?: string | null) {
  const key = statuses.find(status => status === value) ?? 'unknown';
  return knowledgeTip(key);
}
function basisTip(value?: string | null) {
  const known = ['accepted_exact_wire', 'accepted_basis_unavailable', 'basis_retracted', 'prerequisite_unavailable_or_invalidated', 'chronology_unavailable', 'cross_session_order_unavailable', 'recorded_unverified', 'reopened'] as const;
  return knowledgeTip(known.find(id => id === value) ?? 'basis');
}
function Term({ id, children }: { id: KnowledgeHoverTextId; children: ReactNode }) {
  return <span {...knowledgeTip(id)}>{children}</span>;
}
function Chevron() {
  return <svg aria-hidden="true" className="disclosure-chevron" viewBox="0 0 12 12"><path d="m4 2 4 4-4 4"/></svg>;
}

export default function PersistentResearchKnowledge({ path, projectId, visible, revision, onEvidence }: Props) {
  const [open, setOpen] = useState(false);
  const generation = useProjectDisclosureResetGeneration();
  const generationRef = useRef(generation);
  useProjectDisclosureReset(() => { generationRef.current = generation; setOpen(false); });
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(false);
  const [retry, setRetry] = useState(0);
  const [filter, setFilter] = useState('all');
  const rowRefs = useRef(new Map<string, HTMLDetailsElement>());
  const requestSerial = useRef(0);

  useEffect(() => {
    if (!open || !visible) return;
    const abort = new AbortController();
    const serial = ++requestSerial.current;
    setLoading(true);
    setError(false);
    void (async () => {
      try {
        const response = await fetch('/api/projects/persistent-research-knowledge?' + new URLSearchParams({ path }), {
          signal: abort.signal, cache: 'no-store', headers: { 'X-Sigma-Error-Handled': 'true' },
        });
        if (!response.ok) throw new Error('Knowledge unavailable');
        const data = await response.json() as Snapshot;
        if (data.project_id !== projectId || !data.obligations || !Array.isArray(data.obligations.rows)) throw new Error('Invalid knowledge snapshot');
        if (!abort.signal.aborted && serial === requestSerial.current) setSnapshot(data);
      } catch {
        if (!abort.signal.aborted && serial === requestSerial.current) setError(true);
      } finally {
        if (!abort.signal.aborted && serial === requestSerial.current) setLoading(false);
      }
    })();
    return () => abort.abort();
  }, [open, visible, path, projectId, revision, retry]);

  // The workspace keys this component by project ID. Also fence stale data by
  // response project, including when a delayed request is resolved on switch.
  const current = snapshot?.project_id === projectId ? snapshot : null;
  const ledger = current?.obligations;
  const counts = ledger?.counts;
  const sourceAvailable = !!current && !!current.source_quality && typeof current.source_quality === 'object' && 'coverage_status' in current.source_quality && current.source_quality.coverage_status !== 'unavailable';
  const displayed = ledger?.rows.filter(row => filter === 'all' || row.status === filter) ?? [];
  function revealDependency(id: string) {
    setFilter('all');
    const requestedGeneration = generationRef.current;
    requestAnimationFrame(() => {
      if (requestedGeneration !== generationRef.current) return;
      const row = rowRefs.current.get(id);
      if (!row) return;
      const ancestor = row.closest<HTMLDetailsElement>('.knowledge-subsection');
      if (ancestor) ancestor.open = true;
      row.open = true;
      row.querySelector('summary')?.focus();
      row.scrollIntoView({ block: 'nearest' });
    });
  }

  return <details className="outcome-subsection persistent-research-knowledge" data-testid="project-knowledge-disclosure" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="knowledge-disclosure-heading" aria-label="Research ledger"><Chevron/><span><Term id="knowledge">Research ledger</Term>
      {counts && <span className="knowledge-summary"> · <Term id="open">{counts.unresolved + counts.actionable + counts.blocked} open</Term> · <Term id="blocked">{counts.blocked} blocked</Term> · <Term id="addressed">{counts.addressed} addressed</Term></span>}
      {ledger && ledger.coverage_status !== 'complete' && <span className="knowledge-summary"> · <Term id="historyCoverage">{label(ledger.coverage_status)} history</Term></span>}
    </span></summary>
    {open && <div className="knowledge-content">
      {loading && <p role="status">{current ? 'Refreshing saved knowledge…' : 'Loading saved knowledge…'}</p>}
      {error && <p role="alert">Saved knowledge is unavailable. {current && 'Showing the last saved view. '}<button type="button" className="text-view-link" data-tooltip={getKnowledgeHoverText('retry')} onClick={() => setRetry(value => value + 1)}>Retry</button></p>}
      {ledger && <>
        <details className="knowledge-subsection" data-testid="knowledge-obligations-disclosure">
          <summary className="knowledge-disclosure-heading"><Chevron/><span><Term id="obligations">Obligations</Term>{counts && <span className="knowledge-summary"> · <Term id="open">{counts.unresolved + counts.actionable + counts.blocked} open</Term> · <Term id="addressed">{counts.addressed} addressed</Term></span>}</span></summary>
          <section aria-label="Obligations">
          {ledger.coverage_status !== 'complete' && <p><Term id="historyCoverage">History {label(ledger.coverage_status).toLowerCase()}; totals may be incomplete.</Term></p>}
          {counts ? <dl className="knowledge-counts">{statuses.map(status => <div key={status}><dt {...knowledgeTip(status)}>{label(status)}</dt><dd>{counts[status] ?? 0}</dd></div>)}</dl> : <p>Obligation counts unavailable.</p>}
          {ledger.reported_counts && <p><Term id="reportedAddressed">Reported addressed:</Term> {ledger.reported_counts.addressed ?? 0}. <Term id="supportedAddressed">Currently supported addressed:</Term> {counts?.addressed ?? 'unknown'}. Recorded closure is not independent scientific proof.</p>}
          {ledger.chronology_status === 'partial' && <p><Term id="chronology">Some saved chronology is unknown.</Term></p>}
          {ledger.alias_history_complete === false && <p><Term id="mergeTime">Historical alias timing is incomplete.</Term></p>}
          {!!ledger.unavailable_session_count && <p><Term id="unavailableHistory">{ledger.unavailable_session_count} unavailable or invalid saved history entries.</Term></p>}
          {ledger.omitted_row_count ? <p><Term id="bounded">{ledger.omitted_row_count} additional obligations omitted from this bounded view.</Term></p> : null}
          {ledger.rows.length > 0 && <label className="knowledge-filter"><Term id="filter">Status</Term> <select value={filter} onChange={event => setFilter(event.target.value)}><option value="all">All</option>{statuses.map(status => <option key={status} value={status}>{label(status)}</option>)}</select></label>}
          {!ledger.rows.length && ledger.coverage_status === 'complete' && <p>No saved obligations.</p>}
          {ledger.rows.length > 0 && !displayed.length && <p>No obligations match this filter.</p>}
          <ul className="knowledge-rows">{displayed.map(row => <li key={row.obligation_id}>
            <details ref={element => { if (element) rowRefs.current.set(row.obligation_id, element); else rowRefs.current.delete(row.obligation_id); }}>
              <summary className="knowledge-disclosure-heading"><Chevron/><span>{row.obligation_id} · {row.text || 'Original text unavailable'}</span><span className="knowledge-row-status" {...statusTip(row.status)}>{label(row.status)}</span></summary>
              <div className="knowledge-row-content">
                <p><Term id="effectiveStatus">Effective status:</Term> <span {...statusTip(row.status)}>{label(row.status)}</span> · <Term id="reportedStatus">Reported status:</Term> <span {...knowledgeTip('reportedStatus')}>{label(row.reported_status)}</span></p>
                <p><Term id="kind">Kind:</Term> {label(row.kind)} · <Term id="basis">Basis:</Term> <span {...basisTip(row.justification_status)}>{label(row.justification_status)}</span></p>
                {!row.text_complete && <p><Term id="bounded">Bounded summary; inspect the saved original for complete wording.</Term></p>}
                {row.rationale && <p>{row.rationale}</p>}
                <p><Term id="firstObserved">First observed:</Term> {dateLabel(row.first_observed_at)} · <Term id="lastObserved">Last observed:</Term> {dateLabel(row.last_observed_at)}</p>
                {row.chronology_status && <p><Term id="chronology">{label(row.chronology_status)}</Term></p>}
                {row.importance && <p><Term id="importance">Advisory importance:</Term> {label(row.importance.level)}. {row.importance.reason}</p>}
                <details className="knowledge-subsection"><summary className="knowledge-disclosure-heading"><Chevron/><span><Term id="dependencies">Dependencies · {row.depends_on.length}</Term></span></summary>
                {row.depends_on.length ? <ul>{row.depends_on.map(id => <li key={id}>
                  {ledger.rows.some(candidate => candidate.obligation_id === id) ? <button type="button" className="text-view-link" data-tooltip={getKnowledgeHoverText('dependencyAction')} onClick={() => revealDependency(id)}>{id}</button> : <span>{id} (original unavailable in this view)</span>}
                   — {row.blocking_dependencies.includes(id) ? <Term id="blocking">Blocking</Term> : <Term id="nonblocking">Not currently blocking</Term>}
                </li>)}</ul> : <p>No recorded prerequisites.</p>}
                {row.omitted_dependency_count > 0 && <p>{row.omitted_dependency_count} additional prerequisites omitted.</p>}
                {row.dependency_rationale && <p>{row.dependency_rationale}</p>}
                </details>
                {(row.alias_count > 0 || row.alias_observations.length > 0 || row.omitted_alias_event_count > 0) && <details className="knowledge-subsection"><summary className="knowledge-disclosure-heading"><Chevron/><span><Term id="aliases">Aliases and history · {row.alias_count}</Term></span></summary>{row.alias_count > 0 && <p><Term id="aliases">Aliases ({row.alias_count}):</Term> {row.alias_ids.join(', ')}{row.alias_count > row.alias_ids.length ? ' · additional aliases omitted' : ''}</p>}
                {row.alias_observations.length > 0 && <ul>{row.alias_observations.map((event, index) => <li key={index}>{label(event.kind)} · {event.alias_id || event.text || 'Alias unavailable'} · {event.merge_at ? dateLabel(event.merge_at) : 'Merge time unknown'}</li>)}</ul>}
                {row.omitted_alias_event_count > 0 && <p>{row.omitted_alias_event_count} additional alias events omitted.</p>}
                </details>}
                <details className="knowledge-subsection"><summary className="knowledge-disclosure-heading"><Chevron/><span><Term id="observations">Original observations · {row.original_observations.length}</Term></span></summary>
                {row.original_observations.length ? <ul>{row.original_observations.map((event, index) => <li key={index}>{event.text || 'Original unavailable'}{event.truncated ? ' (excerpt)' : ''} · {dateLabel(event.observed_at)}</li>)}</ul> : <p>No recorded original observation.</p>}
                {row.omitted_original_count > 0 && <p>{row.omitted_original_count} additional observations omitted.</p>}
                </details>
                <details className="knowledge-subsection"><summary className="knowledge-disclosure-heading"><Chevron/><span><Term id="dispositions">Disposition history · {row.disposition_history.length}</Term></span></summary>
                {row.disposition_history.length ? <ul>{row.disposition_history.map((event, index) => <li key={index}>{event.event_type === 'reopened' ? <Term id="reopened">Reopened</Term> : <span {...knowledgeTip('reportedStatus')}>{label(event.status)}</span>} · {dateLabel(event.observed_at)}{event.basis_validation && <> · <span {...basisTip(event.basis_validation)}>{label(event.basis_validation)}</span></>}{event.rationale ? ' · ' + event.rationale : ''}{event.truncated ? ' (excerpt)' : ''}</li>)}</ul> : <p>No recorded dispositions.</p>}
                {row.omitted_disposition_count > 0 && <p>{row.omitted_disposition_count} additional dispositions omitted.</p>}
                </details>
                {row.acquisition_access_status && <p><Term id="sourceAccess">Source access:</Term> {label(row.acquisition_access_status)} (not scientific resolution).</p>}
                <details className="knowledge-subsection"><summary className="knowledge-disclosure-heading"><Chevron/><span><Term id="originalMaterial">Original supporting material · {row.source_refs.length}</Term></span></summary>
                {row.source_refs.length ? <ul>{row.source_refs.map((source, index) => <li key={index}>{source.available && source.project_id === projectId ? <button type="button" className="text-view-link" data-tooltip={getKnowledgeHoverText('inspectOriginal')} onClick={() => onEvidence(source)}>Inspect original in Session {source.session_number}</button> : <span>Original unavailable</span>}</li>)}</ul> : <p>Original pointer unavailable.</p>}
                {row.omitted_source_count > 0 && <p>{row.omitted_source_count} additional source pointers omitted.</p>}
              </details>
                </div>
            </details>
          </li>)}</ul>
          </section>
        </details>
        <details className="knowledge-subsection" data-testid="knowledge-source-disclosure">
          <summary className="knowledge-disclosure-heading"><Chevron/><span><Term id="sourceQuality">Source quality</Term>{sourceAvailable && <span className="knowledge-summary"> · <Term id="sourceInventory">{(current!.source_quality as { rows?: unknown[] }).rows?.length ?? 'Unknown'} recorded sources</Term></span>}</span></summary>
          {SourceQuality && sourceAvailable ? <Suspense fallback={<p role="status">Loading source quality…</p>}><SourceQuality value={current?.source_quality}/></Suspense> : <section aria-label="Source quality"><p>Source quality projection unavailable.</p></section>}
        </details>
      </>}
    </div>}
  </details>;
}
