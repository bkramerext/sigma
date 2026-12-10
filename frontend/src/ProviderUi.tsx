import { useEffect, useId, useRef, useState } from 'react';
import SigmaSelect from './SigmaSelect';
import DialogDismissButton from './DialogDismissButton';
import { canConfirmProject, preselectedProject, providerKinds, providerLabels, effectiveConnection, eligibleModels, compatibleEffort, catalogMatches, isHigherCost, type Inventory, type Connection, type ProjectDiscovery, type Catalog, type Model } from './provider-ui-contract';
import './provider-ui.css';

/** Injection boundary for mock/replay. No OAuth credentials enter this interface. */
export type ProviderUiTransport = {
  inventory: (signal: AbortSignal) => Promise<Inventory>;
  select: (connectionId: string, revision: string, signal: AbortSignal) => Promise<Inventory>;
  beginGemini: (signal: AbortSignal) => Promise<{ attempt_id: string; authorization_url: string }>;
  waitGemini: (attemptId: string, signal: AbortSignal) => Promise<ProjectDiscovery>;
  confirmGemini: (pendingId: string, projectId: string, signal: AbortSignal) => Promise<Inventory>;
  cancelGemini: (attemptId: string) => Promise<void>;
  disconnectGemini: (connectionId: string, revision: string, signal: AbortSignal) => Promise<Inventory>;
  catalog: (connectionId: string, signal: AbortSignal) => Promise<Catalog>;
  saveModel: (connectionId: string, revision: string, modelId: string, thinkingId: string, signal: AbortSignal) => Promise<Catalog>;
};

function safeChooserUrl(value: string): string | null {
  try {
    const url = new URL(value, window.location.origin);
    if (url.username || url.password || url.hash) return null;
    if (url.origin === window.location.origin && url.pathname.startsWith('/api/ai/gemini/')) return url.href;
    if (url.origin === 'https://accounts.google.com' && url.pathname === '/o/oauth2/v2/auth') return url.href;
  } catch { /* reject invalid URL */ }
  return null;
}

export function GeminiProjectDialog({ transport, onClose, onConfirmed }: {
  transport: ProviderUiTransport; onClose: () => void; onConfirmed: (inventory: Inventory) => void;
}) {
  const heading = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const operation = useRef<AbortController | null>(null);
  const attempt = useRef<string | null>(null);
  const [discovery, setDiscovery] = useState<ProjectDiscovery | null>(null);
  const [project, setProject] = useState('');
  const [manual, setManual] = useState(false);
  const [handoff, setHandoff] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [started, setStarted] = useState(false);
  async function begin() {
    operation.current?.abort();
    const previous = attempt.current;
    attempt.current = null;
    const controller = new AbortController();
    operation.current = controller;
    setStarted(true); setBusy(true); setError(''); setDiscovery(null); setProject(''); setManual(false); setHandoff('');
    try {
      if (previous) await transport.cancelGemini(previous);
      const result = await transport.beginGemini(controller.signal);
      if (controller.signal.aborted) { await transport.cancelGemini(result.attempt_id); return; }
      attempt.current = result.attempt_id;
      const url = safeChooserUrl(result.authorization_url);
      if (!url) throw new Error('Unsafe Google sign-in handoff.');
      setHandoff(url);
      const next = await transport.waitGemini(result.attempt_id, controller.signal);
      if (controller.signal.aborted) return;
      setDiscovery(next); setProject(preselectedProject(next)); setHandoff('');
    } catch {
      if (!controller.signal.aborted) setError('Gemini account or project discovery could not be completed. Retry or cancel.');
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  function cancel() {
    operation.current?.abort();
    const id = attempt.current; attempt.current = null;
    if (id) void transport.cancelGemini(id).catch(() => undefined);
    onClose();
  }
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => {
      operation.current?.abort();
      const id = attempt.current; attempt.current = null;
      if (id) void transport.cancelGemini(id).catch(() => undefined);
      element?.close();
    };
  }, [transport]);
  async function confirm() {
    if (!discovery || busy || !canConfirmProject(discovery, project, manual)) return;
    const controller = new AbortController();
    operation.current = controller;
    setBusy(true); setError('');
    try {
      const inventory = await transport.confirmGemini(discovery.pending_id, project, controller.signal);
      if (controller.signal.aborted) return;
      attempt.current = null;
      onConfirmed(inventory); onClose();
    } catch {
      if (!controller.signal.aborted) setError('Could not confirm access to this Google Cloud project. Check the project or retry.');
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return <dialog ref={dialog} className="google-account-dialog hosted-personal-chatgpt-dialog gemini-project-dialog" aria-labelledby={heading}
    onCancel={event => { event.preventDefault(); if (!discovery || !busy) cancel(); }}>
    <div className="privacy-notice-heading"><h2 id={heading}>Connect to Gemini</h2>
      <DialogDismissButton label="Close Gemini connection" onClick={() => { if (!discovery || !busy) cancel(); }}/></div>
    <p>Choose the Google account and Cloud project to use for Gemini. Inference charges are associated with the selected Cloud project; your SIGMA sign-in does not change.</p>
    {!discovery && <div className="gemini-project-fields">
      {!started && <button className="chatgpt-sign-in" type="button" onClick={() => void begin()}>Choose Google account</button>}
      {busy && <p role="status">Waiting for Google account authorization…</p>}
      {handoff && <a className="sigma-text-action" href={handoff} target="_blank" rel="noreferrer">Open Google account chooser</a>}
    </div>}
    {discovery && <div className="gemini-project-fields">
      <p>Google account: {discovery.account_label}</p>
      {discovery.discovery_status !== 'ready' && <p role="status">{discovery.discovery_status === 'discovery_denied' ? 'Google Cloud project discovery is not permitted.' : discovery.discovery_status === 'empty' ? 'No accessible projects were listed.' : 'Project discovery could not be completed.'}</p>}
      {!manual && discovery.projects.length > 0 && <SigmaSelect ariaLabel="Google Cloud project" value={project}
        options={[{ value: '', label: 'Choose a project', disabled: true }, ...discovery.projects.map(p => ({ value: p.project_id, label: p.label + ' (' + p.project_id + ')' }))]}
        onChange={setProject} disabled={busy}/>}
      {discovery.manual_allowed && <label><input type="checkbox" checked={manual} disabled={busy}
        onChange={event => { setManual(event.target.checked); setProject(''); }}/> Enter project ID manually</label>}
      {manual && <label>Google Cloud project ID <input value={project} onChange={event => setProject(event.target.value)} disabled={busy}/></label>}
      <p>Confirm the project before connecting. Access checks do not prove model availability.</p>
    </div>}
    {error && <p role="alert">{error}</p>}
    <div className="session-remove-confirm-actions">
      {discovery && <button type="button" className="text-view-link" disabled={busy || !canConfirmProject(discovery, project, manual)} onClick={() => void confirm()}>Connect</button>}
      {started && !busy && <button type="button" className="text-view-link" onClick={() => void begin()}>Retry</button>}
      <button type="button" className="text-view-link" disabled={!!discovery && busy} onClick={cancel}>Cancel</button>
    </div>
  </dialog>;
}

export function ProviderSelector({ inventory, transport, onInventory, onLegacyAction }: {
  inventory: Inventory; transport: ProviderUiTransport;
  onInventory: (inventory: Inventory) => void; onLegacyAction: (kind: 'chatgpt' | 'chatgpt_sponsored') => void;
}) {
  const [gemini, setGemini] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const mutation = useRef<AbortController | null>(null);
  const effective = effectiveConnection(inventory);
  const selected = inventory.mode === 'explicit' ? inventory.connections.find(c => c.connection_id === inventory.requested_connection_id) : effective;
  useEffect(() => () => mutation.current?.abort(), []);
  async function mutate(action: (signal: AbortSignal) => Promise<Inventory>) {
    if (mutation.current) return;
    const controller = new AbortController();
    mutation.current = controller; setBusy(true); setError('');
    try {
      const next = await action(controller.signal);
      if (!controller.signal.aborted) onInventory(next);
    } catch { if (!controller.signal.aborted) setError('Provider choice could not be saved. Retry.'); }
    finally { if (mutation.current === controller) { mutation.current = null; setBusy(false); } }
  }
  function choose(value: string) {
    if (value === 'claude') return;
    const match = inventory.connections.find(c => c.connection_id === value);
    if (match) {
      if (match.availability !== 'available') return;
      void mutate(signal => transport.select(value, inventory.revision, signal)); return;
    }
    if (value === 'connect:gemini') setGemini(true);
    else if (value === 'connect:chatgpt') onLegacyAction('chatgpt');
    else if (value === 'connect:chatgpt_sponsored') onLegacyAction('chatgpt_sponsored');
  }
  const options = providerKinds.flatMap(kind => {
    if (kind === 'claude') return [{ value: 'claude', label: 'Claude · Not yet supported', disabled: true }];
    const matches = inventory.connections.filter(c => c.provider === kind);
    return matches.length ? matches.map(c => ({
      value: c.connection_id, label: [providerLabels[kind], c.project_id ?? c.account_label, c.availability === 'available' ? '' : 'Unavailable'].filter(Boolean).join(' · '),
      disabled: c.availability !== 'available',
    })) : [{ value: 'connect:' + kind, label: providerLabels[kind], disabled: false }];
  });
  return <>
    <SigmaSelect ariaLabel="Provider" value={selected?.connection_id ?? ''} options={[{ value: '', label: 'Provider · Disconnected', disabled: true }, ...options]} onChange={choose} disabled={busy || gemini}/>
    {inventory.mode === 'explicit' && !effective && <p role="status">{inventory.unavailable_reason ?? 'The selected provider is unavailable.'}</p>}
    {effective?.provider === 'gemini' && <div className="gemini-project-actions">
      <button type="button" className="text-view-link" disabled={busy || gemini} onClick={() => setGemini(true)}>Change project</button>
      <button type="button" className="text-view-link" disabled={busy || gemini} onClick={() => void mutate(signal => transport.disconnectGemini(effective.connection_id, inventory.revision, signal))}>Disconnect Gemini</button>
    </div>}
    {error && <p role="alert">{error}</p>}
    {gemini && <GeminiProjectDialog transport={transport} onClose={() => setGemini(false)} onConfirmed={onInventory}/>}
  </>;
}

/** Connection-keyed selector: only current catalog responses can update it. */
export function ConnectionModelSelector({ connection, transport }: { connection: Connection; transport: ProviderUiTransport }) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<Model | null>(null);
  const mutation = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    setCatalog(null); setPending(null); setBusy(false); setError('');
    void transport.catalog(connection.connection_id, controller.signal).then(next => {
      if (!controller.signal.aborted && catalogMatches(next, connection)) setCatalog(next);
    }).catch(() => { if (!controller.signal.aborted) setError('Model catalog unavailable.'); });
    return () => { controller.abort(); mutation.current?.abort(); mutation.current = null; };
  }, [connection.connection_id, transport]);
  const current = catalog && catalogMatches(catalog, connection) ? catalog : null;
  const model = current?.models.find(m => m.id === current.selected_model_id);
  async function save(choice: Model, effort: string | null) {
    if (!current || !effort || !choice.efforts.some(e => e.id === effort) || mutation.current) return;
    const controller = new AbortController();
    mutation.current = controller; setBusy(true); setError(''); setPending(null);
    try {
      const next = await transport.saveModel(connection.connection_id, current.revision, choice.id, effort, controller.signal);
      if (!controller.signal.aborted && catalogMatches(next, connection)) setCatalog(next);
    } catch { if (!controller.signal.aborted) setError('Model preference could not be saved.'); }
    finally { if (mutation.current === controller) { mutation.current = null; setBusy(false); } }
  }
  if (!current) return <span role="status">{error || 'Checking models…'}</span>;
  const choices = eligibleModels(current);
  return <div className="provider-model-options">
    <SigmaSelect ariaLabel="Model" value={model?.id ?? ''} options={current.models.map(m => ({ value: m.id, label: m.label + (m.availability === 'available' ? '' : ' · ' + m.availability.replaceAll('_', ' ')), disabled: !choices.includes(m) }))}
      disabled={busy || !!pending} onChange={id => {
        const choice = choices.find(m => m.id === id);
        if (!choice) return;
        if (isHigherCost(model, choice)) setPending(choice);
        else void save(choice, compatibleEffort(choice, current.selected_thinking_id));
      }}/>
    <SigmaSelect ariaLabel="Thinking" value={current.selected_thinking_id ?? ''} options={model?.efforts.map(e => ({ value: e.id, label: e.label })) ?? []}
      disabled={busy || !!pending || !model || !choices.includes(model)} onChange={id => { if (model) void save(model, id); }}/>
    {pending && <div className="project-model-confirm-popover" role="group" aria-label="Confirm higher model cost"><p>Switch to {pending.label} at the higher API cost tier ({pending.relative_cost})?</p>
      <button type="button" className="text-view-link" onClick={() => void save(pending, compatibleEffort(pending, current.selected_thinking_id))}>Confirm</button>
      <button type="button" className="text-view-link" onClick={() => setPending(null)}>Cancel</button></div>}
    {error && <p role="alert">{error}</p>}
  </div>;
}
