/** Unmounted presentation for the current staged API-key contract (#1586).
 * The parent owns authenticated requests, draft identity, cancellation and
 * receipt recovery. No current production dialog or endpoint calls this.
 */
import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import SigmaSelect from './SigmaSelect';
import DialogDismissButton from './DialogDismissButton';
import { automaticDraftAction, draftActions, type DraftAction, type DraftFlow } from './provider-draft-flow';
import type { KeyDraftProjection, DraftCatalog, DraftPreview } from './provider-key-draft-projection';
import './provider-ui.css';

export type DraftCatalogRead = {draftId: string; draftRevision: string; slot: DraftFlow['view']['slot']; catalog: DraftCatalog};

type Props = {
  projection: KeyDraftProjection;
  flow: DraftFlow;
  catalogRead?: DraftCatalogRead;
  preview?: DraftPreview;
  onChoosePair?: (model: string, effort: string, catalogRevision: string) => void;
  onAction: (action: DraftAction) => void;
  onRetry: () => void;
  onDismissError: () => void;
  onClose: () => void;
};

function ModelStep({catalog, choose}: {catalog: DraftCatalog; choose: NonNullable<Props['onChoosePair']>}) {
  const saved = catalog.saved_preference?.compatible ? catalog.saved_preference : null;
  const [model, setModel] = useState(saved?.model_id ?? '');
  const available = catalog.models.filter(row => row.availability === 'available' && row.efforts.length > 0);
  const selected = available.find(row => row.id === model);
  return <div className="model-provider-project">
    <div className="model-provider-inline"><span>Model</span><SigmaSelect ariaLabel="Model"
      className="sigma-select-compact" value={model}
      options={[{value: '', label: 'Choose model', disabled: true}, ...catalog.models.map(row => ({
        value: row.id, label: row.label, disabled: !available.includes(row),
      }))]} onChange={setModel} disabled={!available.length}/></div>
    {selected && <div className="model-provider-inline"><span>Thinking</span><SigmaSelect ariaLabel="Thinking"
      className="sigma-select-compact" value={saved?.model_id === model ? saved.thinking_id : ""}
      options={[{value: '', label: 'Choose thinking', disabled: true}, ...selected.efforts.map(e => ({value: e.id, label: e.label}))]}
      onChange={effort => {if (selected.efforts.some(e => e.id === effort)) choose(selected.id, effort, catalog.revision);}}/></div>}
    {!available.length && <p className="settings-hint">No available models.</p>}
  </div>;
}

export function ProviderKeyDraftDialog({projection, flow, catalogRead, preview, onChoosePair, onAction, onRetry, onDismissError, onClose}: Props) {
  const heading = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const outcome = useRef<HTMLDivElement>(null);
  const autoStarted = useRef<string | null>(null);
  useLayoutEffect(() => {
    const element = dialog.current;
    if (element && !element.open) element.showModal();
    return () => { if (element?.open) element.close(); };
  }, []);
  useLayoutEffect(() => {
    if (flow.error) outcome.current?.scrollIntoView({block: 'nearest'});
  }, [flow.error]);

  const sameView = projection.view.id === flow.view.id
    && projection.view.revision === flow.view.revision
    && projection.view.slot === flow.view.slot
    && projection.view.original === flow.view.original
    && projection.view.published === flow.view.published
    && projection.view.step === flow.view.step
    && projection.view.test === flow.view.test
    && projection.view.commitPolicy === flow.view.commitPolicy;
  const actions = sameView ? draftActions(flow) : [];
  const can = (action: DraftAction) => actions.includes(action);
  const catalog = catalogRead && catalogRead.draftId === flow.view.id
    && catalogRead.draftRevision === flow.view.revision && catalogRead.slot === flow.view.slot
    ? catalogRead.catalog : undefined;
  const currentPreview = preview && preview.revision === flow.view.revision
    && preview.operationId === flow.view.original ? preview : undefined;
  const autoCommit = sameView && projection.step === 'commit_ready'
    && projection.originalStatus === 'model_responded' && projection.publication === 'none'
    && automaticDraftAction(flow) === 'commit'
    && projection.expiresAt * 1000 > Date.now();
  useEffect(() => {
    if (!autoCommit || projection.expiresAt * 1000 <= Date.now()) return;
    const key = JSON.stringify([flow.view.id, flow.view.slot, flow.view.revision, flow.view.original]);
    if (autoStarted.current === key) return;
    autoStarted.current = key;
    onAction('commit');
  }, [autoCommit, flow.view.id, flow.view.slot, flow.view.revision, flow.view.original, projection.expiresAt, onAction]);
  const terminal = projection.view.step === 'retired';
  const published = sameView && flow.view.published && projection.publication === 'applied'
    && flow.view.test === 'verified' && !flow.recover && !flow.needsRefresh;
  return <dialog ref={dialog} className="project-settings-dialog model-provider-dialog"
    aria-labelledby={heading} onCancel={event => { event.preventDefault(); onClose(); }}>
    <div className="settings-header model-provider-heading">
      <div className="model-provider-title"><h2 id={heading}>Model provider</h2></div>
      <div className="settings-hint" aria-label="Billing and connection status">
        <div>ChatGPT</div>
        <div>User-funded API key</div>
        <div role="status">{published ? 'Provider updated' : sameView && flow.view.step === 'commit' ? 'Model verified' : sameView && flow.recover ? 'Result unresolved' : projection.credentialConfigured && sameView ? 'Key staged' : 'Draft inactive'}</div>
      </div>
      <DialogDismissButton label="Close model provider" onClick={onClose}/>
    </div>
    <div className="settings-tabs" role="tablist" aria-label="Model configuration">
      {(['primary', 'secondary'] as const).map(slot => <button key={slot} type="button"
        role="tab" id={heading + '-' + slot} aria-controls={heading + '-slot'} aria-selected={projection.view.slot === slot}
        disabled>{slot === 'primary' ? 'Primary' : 'Secondary'}</button>)}
    </div>
    <div className="settings-body model-provider-fields" role="tabpanel" id={heading + '-slot'} aria-labelledby={heading + '-' + projection.view.slot}>
      <div ref={outcome}>
        {!sameView ? <p className="settings-hint" role="status">Refreshing draft status…</p>
          : flow.error ? <div className="request-toast model-provider-error-toast" data-kind="error" role="alert">
            <div className="request-toast-content"><strong>Request Failed</strong><p>{flow.error.message}</p></div>
            <button className="request-toast-dismiss" type="button" aria-label="Dismiss request error"
              onClick={onDismissError}>×</button>
          </div>
          : flow.pending ? <p className="settings-hint" role="status">Checking original status…</p>
          : flow.needsRefresh ? <p className="settings-hint" role="status">Draft status unavailable.</p>
          : published ? <div className="model-provider-project">
            <div className="model-provider-inline"><span>{projection.model} · {projection.effort}</span></div>
            <p className="settings-hint" role="status">✓ Succeeded. Model provider updated.</p>
          </div>
          : flow.recover ? <p className="settings-hint" role="status">{projection.publication === 'rejected' ? 'Publication rejected. Original status only.' : projection.publication === 'unknown' ? 'Publication status unresolved.' : 'Original model test result is unresolved.'}</p>
          : terminal ? <p className="settings-hint" role="status">Draft {projection.step}.</p>
          : projection.step === 'commit_ready' ? <p className="settings-hint" role="status">
            {autoCommit ? 'Saving verified model…' : 'Publication requires confirmation of current status.'}</p>
          : projection.step === 'model_selection' ? (catalog && onChoosePair && can('choose')
            ? <ModelStep key={JSON.stringify([flow.view.id, flow.view.revision, catalog.revision])}
              catalog={catalog} choose={onChoosePair}/>
            : <p className="settings-hint" role="status">Model catalog unavailable.</p>)
          : <div className="model-provider-project">
            <div className="model-provider-inline"><span>{projection.model} · {projection.effort}</span></div>
            <button type="button" className="text-view-link"
              disabled={!can('test') || !currentPreview || !currentPreview.executionAvailable}
              onClick={() => onAction('test')}>Test model</button>
            <p className="settings-hint" role="status">Model test unavailable. Access unverified.</p>
          </div>}
      </div>
      <div className="model-provider-inline">
        {can('back') && <button type="button" className="text-view-link" onClick={() => onAction('back')}>Back</button>}
        {flow.error?.retry && can(flow.error.retry) && (flow.error.retry !== 'commit' || projection.expiresAt * 1000 > Date.now()) && <button type="button" className="text-view-link" onClick={onRetry}>Retry</button>}
        {!flow.error && can('status') && <button type="button" className="text-view-link" onClick={() => onAction('status')}>Retry</button>}
        {!flow.error && flow.view.commitPolicy === 'retry_only' && can('commit')
          && projection.expiresAt * 1000 > Date.now() && <button type="button" className="text-view-link" onClick={() => onAction('commit')}>Retry</button>}
        {can('cancel') && !autoCommit && <button type="button" className="text-view-link" onClick={() => onAction('cancel')}>Cancel</button>}
      </div>
    </div>
  </dialog>;
}
