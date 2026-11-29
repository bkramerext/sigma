import React from 'react';
import { knowledgeTip, type KnowledgeHoverTextId } from './knowledgeHoverText';

type SourceQualityRow = {
  session_id: string;
  source_id: string | null;
  content_sha256: string | null;
  extract_sha256: string | null;
  origin: string;
  retrieval_status: string;
  extraction_state: string;
  extraction_reason: string;
  incomplete_extract: boolean | null;
  document_remainder_status: string;
  publication_date: string | null;
  retrieved_at: string | null;
  current_use_status: string;
  supplied_passage_ids: string[] | null;
  cited_passage_ids: string[] | null;
  claimed_inspected_passage_ids: string[] | null;
  inspection_status: string;
  independently_verified: false;
  audit_coverage: string;
  omitted_passage_count: number;
};

export type SourceQualityView = {
  rows: SourceQualityRow[];
  coverage_status: string;
  unavailable_session_count: number;
  unavailable_audit_count: number;
  omitted_row_count: number;
};

const readable = (value: string | null | undefined) => value ? value.replaceAll('_', ' ') : 'unknown';
const count = (ids: string[] | null) => ids === null ? 'unknown' : String(ids.length);
const wrap: React.CSSProperties = { overflowWrap: 'anywhere', minWidth: 0 };

function PassageList({ label, ids, tip }: { label: string; ids: string[] | null; tip: KnowledgeHoverTextId }) {
  return ids && ids.length > 0 ? <details className="knowledge-subsection"><summary className="knowledge-disclosure-heading"><svg aria-hidden="true" className="disclosure-chevron" viewBox="0 0 12 12"><path d="m4 2 4 4-4 4"/></svg><span><strong><span {...knowledgeTip(tip)}>{label}:</span> {count(ids)}</strong></span></summary><ul>{ids.map(id => <li key={id} style={wrap}>{id}</li>)}</ul></details> : <p><strong><span {...knowledgeTip(tip)}>{label}:</span> <span {...(ids === null ? knowledgeTip('unknownPassages') : {})}>{count(ids)}</span></strong></p>;
}

export default function SourceQuality({ value }: { value?: SourceQualityView | null }) {
  return <section aria-label="Source quality" style={wrap} className="sigma-source-quality">
    <p className="settings-hint">Saved transport and extraction status are not scientific verification. Passage counts describe the recorded supplied and cited IDs, not a percentage of a document.</p>
    {!value ? <p>Source-quality history unavailable.</p> : <>
      <p><span {...knowledgeTip('sourceInventory')}>Recorded inventory: {readable(value.coverage_status)}.</span>
        {value.unavailable_session_count > 0 && <> <span {...knowledgeTip('unavailableHistory')}>Unavailable sessions: {value.unavailable_session_count}.</span></>}
        {value.unavailable_audit_count > 0 && <> <span {...knowledgeTip('unavailableAudits')}>Unavailable or incomplete audits: {value.unavailable_audit_count}.</span></>}
        {value.omitted_row_count > 0 && <> <span {...knowledgeTip('omittedRows')}>Omitted source rows: {value.omitted_row_count}.</span></>}
      </p>
      {value.rows.length === 0 && <p>{value.coverage_status === 'partial' ? 'No source rows available in this partial snapshot.' : 'No saved sources in this snapshot.'}</p>}
      {value.rows.map((row, index) => <details key={JSON.stringify([row.session_id, row.source_id, row.content_sha256, row.extract_sha256, index])} style={wrap}>
        <summary style={wrap} className="knowledge-disclosure-heading"><svg aria-hidden="true" className="disclosure-chevron" viewBox="0 0 12 12"><path d="m4 2 4 4-4 4"/></svg><span>{row.source_id || 'Unknown source'} · <span {...knowledgeTip('retrieval')}>{readable(row.retrieval_status)}</span> · <span {...knowledgeTip(row.extraction_state === 'partial' ? 'partialExtraction' : 'extraction')}>{readable(row.extraction_state)} extract</span> · <span {...knowledgeTip(row.current_use_status === 'retracted' ? 'retractedSource' : row.current_use_status === 'conflicting' ? 'conflictingSource' : 'eligibility')}>{readable(row.current_use_status)}</span></span></summary>
        <dl style={wrap}>
          <dt {...knowledgeTip('savedSession')}>Saved session</dt><dd>{row.session_id}</dd>
          <dt {...knowledgeTip('sourceOrigin')}>Source origin</dt><dd>{readable(row.origin)}</dd>
          <dt {...knowledgeTip('documentVersion')}>Document version</dt><dd>{row.content_sha256 || 'unknown'}</dd>
          <dt {...knowledgeTip('extractVersion')}>Extract version</dt><dd>{row.extract_sha256 || 'unknown'}</dd>
          <dt {...knowledgeTip('publicationDate')}>Publication date</dt><dd>{row.publication_date || 'unknown'}</dd>
          <dt {...knowledgeTip('retrievalDate')}>Retrieval date</dt><dd>{row.retrieved_at || 'unknown'}</dd>
          <dt {...knowledgeTip('extractionReason')}>Extraction reason</dt><dd>{readable(row.extraction_reason)}</dd>
          <dt {...knowledgeTip('remainder')}>Saved extract remainder</dt><dd>{readable(row.document_remainder_status)}</dd>
          <dt {...knowledgeTip('inspection')}>Inspection provenance</dt><dd>{readable(row.inspection_status)} · independent verification not established</dd>
          <dt {...knowledgeTip('auditCoverage')}>Audit coverage</dt><dd>{readable(row.audit_coverage)}</dd>
        </dl>
        <PassageList tip="supplied" label="Distinct supplied passages" ids={row.supplied_passage_ids}/>
        <PassageList tip="cited" label="Cited passages" ids={row.cited_passage_ids}/>
        <PassageList tip="inspected" label="Model-reported inspected passages" ids={row.claimed_inspected_passage_ids}/>
        {row.omitted_passage_count > 0 && <p {...knowledgeTip('omittedPassages')}>Additional passage IDs omitted: {row.omitted_passage_count}.</p>}
        {row.current_use_status !== 'eligible' && <p {...knowledgeTip('eligibility')}>Current passage eligibility not established; original history is not changed.</p>}
      </details>)}
    </>}
  </section>;
}
