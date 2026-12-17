/** Browser-only fixture, not a production mount. No endpoint is called,
 * and no fixture performs generation or publication; committed is an exact
 * synthetic server receipt projection used solely for presentation coverage.
 */
import { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { ProviderKeyDraftDialog } from '../src/ProviderKeyDraftDialog';
import { projectKeyDraft, projectDraftCatalog } from '../src/provider-key-draft-projection';
import { openDraft, beginDraftAction, acceptDraftView, failDraftAction, retryDraftAction,
  dismissDraftError, retireDraft, type DraftAction } from '../src/provider-draft-flow';
import '../src/project-settings.css';

const raw = {
  draft_id: 'draft-id', revision: 'r1', slot: 'secondary',
  connection_id: 'fixture-direct-key', operation_id: 'original-operation',
  step: 'model_selection', actions: ['choose_model', 'cancel'],
  credential_configured: true, generation_verified: false, committed: false,
  execution_available: false, recovery: null, commit_policy: 'none', publication_receipt: null, expires_at: 2000000000,
  model: null, effort: null, mode: 'standard', maximum_reviewed_liability_usd: null,
};
const unavailable = {...raw, revision: 'r2', step: 'test_unavailable',
  actions: ['back', 'cancel'], model: 'gpt-6-luna', effort: 'medium',
  maximum_reviewed_liability_usd: '0.001792'};
const recovery = {operation_id: raw.operation_id, phase: 'test', revision: 'r2'};
const unresolved = {...unavailable, revision: 'r3', recovery, actions: ['cancel']};
const expired = {...unresolved, step: 'expired', actions: [], credential_configured: false};
const committed = {...unavailable, revision: 'r5', step: 'committed',
  actions: [], credential_configured: false, generation_verified: true, committed: true,
  publication_receipt: {operation_id: raw.operation_id, status: 'applied', revision: 'settings-r5',
    connection_id: raw.connection_id}};
const ready = {...unavailable, step: 'commit_ready', revision: 'r6', actions: ['commit', 'cancel'],
  generation_verified: true, commit_policy: 'automatic',
  original_status: {operation_id: raw.operation_id, status: 'model_responded', physical_receipt_verified: true}};
const retryOnly = {...ready, commit_policy: 'retry_only',
  publication_receipt: {operation_id: raw.operation_id, status: 'unknown'}};
const catalog = projectDraftCatalog({revision: 'catalog-r1', saved_preference: {model_id: 'gpt-6-luna', thinking_id: 'medium', mode_id: 'standard', compatible: true}, models: [
  {id: 'gpt-6-luna', label: 'Luna', efforts: [{id: 'medium', label: 'Medium'}], availability: 'available'},
  {id: 'other', label: 'Unavailable model', efforts: [{id: 'medium', label: 'Medium'}], availability: 'unavailable'},
]});
const cases = {catalog: raw, blocked: unavailable, recovery: unresolved, expired, committed,
  selection: raw, automatic: ready, retry: retryOnly};
type Scenario = keyof typeof cases;

function Fixture() {
  const [scenario, setScenario] = useState<Scenario>('blocked');
  const [projection, setProjection] = useState(() => projectKeyDraft(unavailable));
  const [flow, setFlow] = useState(() => openDraft(projection.view));
  const [open, setOpen] = useState(false);
  const [actions, setActions] = useState<string[]>([]);
  const [failed, setFailed] = useState(false);
  function start(next: Scenario) {
    const view = projectKeyDraft(cases[next]);
    setScenario(next); setProjection(view); setFlow(openDraft(view.view)); setOpen(true);
    setFailed(false);
  }
  function handle(action: DraftAction, retry = false) {
    const started = retry ? retryDraftAction(flow) : beginDraftAction(flow, action);
    const request = started.pending;
    if (!request) return;
    setActions(old => [...old, [request.action, request.original, request.revision].join(':')]);
    if (action === 'status' && !failed) {
      setFailed(true);
      setFlow(failDraftAction(started, request, 'Original status unavailable.'));
      return;
    }
    const next = action === 'commit' ? committed
      : action === 'choose' ? unavailable
      : action === 'back' ? {...raw, revision: 'r4'}
      : action === 'cancel' ? {...cases[scenario], step: 'cancelled', credential_configured: false, actions: []}
        : cases[scenario];
    const projected = projectKeyDraft(next);
    setProjection(projected); setFlow(acceptDraftView(started, request, projected.view));
  }
  return <>
    {Object.keys(cases).map(key => <button type="button" key={key}
      onClick={() => start(key as Scenario)}>Open {key}</button>)}
    <output aria-label="Fixture actions">{actions.join('|')}</output>
    {open && <ProviderKeyDraftDialog projection={projection} flow={flow}
      catalogRead={scenario === 'selection' && projection.view.step === 'model'
        ? {draftId: projection.view.id, draftRevision: projection.view.revision, slot: projection.view.slot, catalog}
        : undefined}
      onChoosePair={(model, effort, revision) => {
        if (model === 'gpt-6-luna' && effort === 'medium' && revision === catalog.revision) handle('choose');
      }}
      onAction={handle} onRetry={() => handle(flow.error?.retry ?? 'status', true)}
      onDismissError={() => setFlow(dismissDraftError(flow))}
      onClose={() => {setFlow(retireDraft(flow)); setOpen(false);}}/>}
  </>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
