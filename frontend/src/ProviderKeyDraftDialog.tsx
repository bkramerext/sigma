/** Unmounted presentation for the current staged API-key contract (#1586).
 * The parent owns authenticated requests, draft identity, cancellation and
 * receipt recovery. No current production dialog or endpoint calls this.
 */
import { useId, useLayoutEffect, useRef } from 'react';
import DialogDismissButton from './DialogDismissButton';
import { draftActions, type DraftAction, type DraftFlow } from './provider-draft-flow';
import type { KeyDraftProjection } from './provider-key-draft-projection';
import './provider-ui.css';

type Props = {
  projection: KeyDraftProjection;
  flow: DraftFlow;
  onAction: (action: DraftAction) => void;
  onRetry: () => void;
  onDismissError: () => void;
  onClose: () => void;
};

export function ProviderKeyDraftDialog({projection, flow, onAction, onRetry, onDismissError, onClose}: Props) {
  const heading = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const outcome = useRef<HTMLDivElement>(null);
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
    && projection.view.published === flow.view.published;
  const actions = sameView ? draftActions(flow) : [];
  const can = (action: DraftAction) => actions.includes(action);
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
        <div role="status">{published ? 'Provider updated' : sameView && flow.recover ? 'Result unresolved' : projection.credentialConfigured && sameView ? 'Key staged' : 'Draft inactive'}</div>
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
          : projection.step === 'model_selection' ? <p className="settings-hint" role="status">
            Model catalog unavailable.</p>
          : <div className="model-provider-project">
            <div className="model-provider-inline"><span>{projection.model} · {projection.effort}</span></div>
            <button type="button" className="text-view-link" disabled>Test model</button>
            <p className="settings-hint" role="status">Model test unavailable. Access unverified.</p>
          </div>}
      </div>
      <div className="model-provider-inline">
        {can('back') && <button type="button" className="text-view-link" onClick={() => onAction('back')}>Back</button>}
        {flow.error?.retry && can(flow.error.retry) && <button type="button" className="text-view-link" onClick={onRetry}>Retry</button>}
        {!flow.error && can('status') && <button type="button" className="text-view-link" onClick={() => onAction('status')}>Retry</button>}
        {can('cancel') && <button type="button" className="text-view-link" onClick={() => onAction('cancel')}>Cancel</button>}
      </div>
    </div>
  </dialog>;
}
