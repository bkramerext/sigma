import { useEffect, useId, useRef, useState } from 'react';
import SigmaSelect from './SigmaSelect';
import DialogDismissButton from './DialogDismissButton';
import type { ProviderUiTransport } from './ProviderUi';

export type GeminiConnectionSummary = {
  connection_id: string; provider: 'gemini'; account_label: string;
  project_id: string; status: 'confirmed' | 'reauthorize';
};
type Pending = { pending_id: string; account_label: string };
type Project = { project_id: string; display_name: string };
type Discovery = { projects: Project[]; manual_allowed: boolean; discovery_status: string };
type Attempt = { id: string; kind: 'attempt' | 'pending' };
const messages: Record<string, string> = {
  busy: 'Google authorization is still being processed.',
  confirmation_pending: 'Finish the pending Gemini authorization in its original SIGMA window.',
  identity_invalid: 'Google account identity could not be verified.',
  authorization_invalid: 'Google authorization did not return the required credentials.',
  reauthorize: 'Google authorization expired or was denied. Reconnect Gemini.',
  access_denied: 'Google Cloud access could not be verified.',
  project_denied: 'The selected project is inactive or the account lacks required project permissions.',
  vertex_disabled: 'Vertex AI is disabled for the selected project.',
  billing_disabled: 'Billing is disabled for the selected project.',
  not_configured: 'Gemini configuration is unavailable. Check SIGMA setup.',
  confirmation_expired: 'The pending project selection expired. Connect again.',
  temporary: 'Google Cloud is temporarily unavailable.',
};
class ConnectionError extends Error {
  constructor(readonly code: string, fallback: string) { super(messages[code] ?? fallback); }
}
const record = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
async function request(path: string, body: object, signal?: AbortSignal): Promise<Record<string, unknown>> {
  const response = await fetch('/api/ai/gemini/' + path, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store', signal,
    headers: {'Content-Type': 'application/json', 'X-Sigma-Error-Handled': 'true'},
    body: JSON.stringify(body),
  });
  const value: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const code = record(value) && record(value.detail) && typeof value.detail.code === 'string' ? value.detail.code : '';
    throw new ConnectionError(code, 'Gemini request failed (HTTP ' + response.status + ').');
  }
  if (!record(value)) throw new Error('Invalid Gemini status response.');
  return value;
}
function delay(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(new DOMException('Aborted', 'AbortError')); return; }
    const abort = () => { window.clearTimeout(timer); reject(new DOMException('Aborted', 'AbortError')); };
    const timer = window.setTimeout(() => { signal.removeEventListener('abort', abort); resolve(); }, 1500);
    signal.addEventListener('abort', abort, {once: true});
  });
}
function pendingValue(value: Record<string, unknown>): Pending | null {
  return typeof value.pending_id === 'string' && typeof value.account_label === 'string'
    ? {pending_id: value.pending_id, account_label: value.account_label} : null;
}
function safeGoogleUrl(value: unknown): string {
  if (typeof value !== 'string') throw new Error('Invalid Google authorization URL.');
  const url = new URL(value);
  if (url.origin !== 'https://accounts.google.com' || url.pathname !== '/o/oauth2/v2/auth' || url.username || url.password || url.hash) throw new Error('Invalid Google authorization URL.');
  return url.href;
}
/** Credential setup is independent of execution selection. No payer mutation or inference. */
export default function GeminiConnectionSetup({transport, onClose}: {
  transport: ProviderUiTransport; onClose: () => void;
}) {
  const title = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const flow = useRef<AbortController | null>(null);
  const attempt = useRef<Attempt | null>(null);
  const popup = useRef<Window | null>(null);
  const committing = useRef(false);
  const mounted = useRef(true);
  const [busy, setBusy] = useState(false);
  const [started, setStarted] = useState(false);
  const [error, setError] = useState('');
  const [handoff, setHandoff] = useState('');
  const [pending, setPending] = useState<Pending | null>(null);
  const [discovery, setDiscovery] = useState<Discovery | null>(null);
  const [manual, setManual] = useState(false);
  const [project, setProject] = useState('');
  const [uncertain, setUncertain] = useState(false);
  function closePopup() { try { popup.current?.close(); } catch { /* cross-origin */ } popup.current = null; }
  async function cancelAttempt() {
    const previous = attempt.current;
    if (!previous) return;
    try { await request('cancel', previous.kind === 'pending' ? {pending_id: previous.id} : {attempt_id: previous.id}); }
    catch (cause) {
      if (!(cause instanceof ConnectionError) || !['state_invalid', 'confirmation_expired'].includes(cause.code)) throw cause;
    }
    if (attempt.current === previous) attempt.current = null;
  }
  useEffect(() => {
    mounted.current = true;
    const element = dialog.current; element?.showModal();
    return () => {
      mounted.current = false; flow.current?.abort(); closePopup();
      if (!committing.current) void cancelAttempt().catch(() => {});
      element?.close();
    };
  }, []);
  async function begin() {
    if (busy || committing.current || uncertain) return;
    // Reserve the popup within the click gesture. No browser sign-in is
    // attempted if the server already has a staged grant or local CLI proof.
    try { popup.current = window.open('about:blank', '_blank'); if (popup.current) popup.current.opener = null; } catch { popup.current = null; }
    const controller = new AbortController(); flow.current = controller;
    setStarted(true); setBusy(true); setError(''); setHandoff(''); setPending(null); setDiscovery(null); setProject('');
    try {
      if (transport.reconcile) await transport.reconcile(controller.signal);
      await cancelAttempt();
      // Do not abort the start response: a returned ID is needed for cancellation.
      const start = await request('start', {});
      let staged = pendingValue(start);
      if (!staged) {
        if (typeof start.attempt_id !== 'string') throw new Error('Invalid Google authorization attempt.');
        attempt.current = {id: start.attempt_id, kind: 'attempt'};
        if (controller.signal.aborted) { await cancelAttempt(); return; }
        const url = safeGoogleUrl(start.authorization_url);
        setHandoff(url);
        if (popup.current && !popup.current.closed) popup.current.location.replace(url);
        const deadline = performance.now() + 660000;
        while (!staged && performance.now() < deadline) {
          let status: Record<string, unknown>;
          try { status = await request('status', {attempt_id: start.attempt_id}, controller.signal); }
          catch (cause) { if (cause instanceof ConnectionError && cause.code === 'busy') { await delay(controller.signal); continue; } throw cause; }
          if (status.status === 'authorizing') { await delay(controller.signal); continue; }
          if (status.status === 'project_selection') { staged = pendingValue(status); break; }
          if (status.status === 'denied') throw new Error('Google authorization was cancelled or denied.');
          if (status.status === 'failed') throw new ConnectionError(typeof status.error_code === 'string' ? status.error_code : '', 'SIGMA could not verify Google authorization.');
          throw new Error('Google authorization expired. Connect again.');
        }
      }
      if (!staged) throw new Error('Google authorization did not finish. Connect again.');
      attempt.current = {id: staged.pending_id, kind: 'pending'};
      closePopup();
      if (controller.signal.aborted) { await cancelAttempt(); return; }
      let result: Record<string, unknown> | undefined;
      for (let read = 0; read < 8; read += 1) {
        try { result = await request('projects', {pending_id: staged.pending_id}, controller.signal); break; }
        catch (cause) {
          if (!(cause instanceof ConnectionError) || cause.code !== 'busy' || read === 7) throw cause;
          await delay(controller.signal);
        }
      }
      if (!result || !Array.isArray(result.projects) || typeof result.manual_allowed !== 'boolean' || result.confirmation_required !== true ||
          !result.projects.every(row => record(row) && typeof row.project_id === 'string' && typeof row.display_name === 'string')) throw new Error('Invalid Google Cloud project list.');
      const projects = result.projects as Project[];
      if (!controller.signal.aborted) {
        setPending(staged); setDiscovery({projects, manual_allowed: result.manual_allowed, discovery_status: String(result.discovery_status)});
        setManual(projects.length === 0); setProject(projects.length === 1 ? projects[0].project_id : ''); setHandoff('');
      }
    } catch (cause) {
      closePopup();
      if (!controller.signal.aborted) { setHandoff(''); setError(cause instanceof Error && cause.message ? cause.message : 'Gemini authorization failed.'); }
    } finally { if (!controller.signal.aborted) setBusy(false); }
  }
  async function confirm() {
    if (committing.current || busy || uncertain || !pending || !discovery || !project) return;
    if (manual ? !discovery.manual_allowed || !/^[a-z][a-z0-9-]{4,28}[a-z0-9]$/.test(project) : !discovery.projects.some(row => row.project_id === project)) return;
    const controller = new AbortController(); flow.current = controller;
    committing.current = true; setBusy(true); setError('');
    try {
      if (!transport.verifyGemini || !await transport.verifyGemini(pending.pending_id, project, controller.signal)) throw new Error('Project access could not be verified.');
      // Use the existing durable receipt path; confirmation persists only
      // the encrypted connection, never changes the selected model provider.
      try { await transport.confirmGemini(pending.pending_id, project, controller.signal); }
      catch { setUncertain(true); attempt.current = null; throw new Error('Connection outcome could not be confirmed. Close and check status before retrying.'); }
      attempt.current = null;
      if (mounted.current) onClose();
    } catch (cause) {
      if (!controller.signal.aborted) setError(cause instanceof Error && cause.message ? cause.message : 'Project confirmation failed.');
    } finally { committing.current = false; if (mounted.current && !controller.signal.aborted) setBusy(false); }
  }
  async function close() {
    if (committing.current) return;
    flow.current?.abort(); closePopup();
    try { await cancelAttempt(); onClose(); }
    catch { setBusy(false); setError('Authorization could not be cancelled. Retry Cancel.'); }
  }
  return <dialog ref={dialog} className="project-settings-dialog model-provider-dialog" aria-labelledby={title}
    onCancel={event => {event.preventDefault(); void close();}}>
    <header className="settings-header model-provider-heading"><h2 id={title}>Connect Gemini</h2>
      <DialogDismissButton label="Close Gemini connection" disabled={committing.current} onClick={() => void close()}/>
    </header>
    <div className="settings-body model-provider-fields">
      <p className="settings-hint">Connect a Google account and confirm its Cloud project. This does not change your current model provider or run inference.</p>
      {!pending && !busy && <button type="button" className="text-view-link" disabled={uncertain} onClick={() => void begin()}>{started ? 'Retry' : 'Choose Google account'}</button>}
      {busy && <p role="status" className="settings-hint">{committing.current ? 'Verifying project…' : 'Waiting for Google account authorization…'}</p>}
      {handoff && <a className="text-view-link" href={handoff} target="_blank" rel="noreferrer">Open Google account chooser</a>}
      {pending && discovery && <>
        <p className="settings-hint">{pending.account_label}</p>
        <div className="model-provider-project">
          <span>Google Cloud project</span>
          {!manual && <SigmaSelect ariaLabel="Google Cloud project" className="sigma-select-compact" value={project}
            options={[{value: '', label: 'Choose a project', disabled: true}, ...discovery.projects.map(row => ({value: row.project_id, label: row.display_name + ' (' + row.project_id + ')'}))]}
            onChange={value => {if (value !== project) {setProject(value); setError('');}}} disabled={busy || uncertain}/>}
          {discovery.manual_allowed && <label><input type="checkbox" checked={manual} disabled={busy || uncertain}
            onChange={event => {setManual(event.target.checked); setProject(''); setError('');}}/> Enter project ID manually</label>}
          {manual && <input aria-label="Google Cloud project ID" value={project} disabled={busy || uncertain || !discovery.manual_allowed} onChange={event => setProject(event.target.value.trim())}/>}
          {discovery.discovery_status !== 'complete' && <p className="settings-hint">Project discovery was incomplete. Enter an authorized project ID manually if available.</p>}
          <button type="button" className="text-view-link" disabled={busy || uncertain || !project} onClick={() => void confirm()}>Confirm project</button>
        </div>
      </>}
      {error && <div className="request-toast model-provider-error-toast" data-kind="error" role="alert">
        <div className="request-toast-content"><strong>Request Failed</strong><p>{error}</p></div>
        <button type="button" className="request-toast-dismiss" aria-label="Dismiss request error" onClick={() => setError('')}>×</button>
      </div>}
      <button type="button" className="text-view-link" disabled={committing.current} onClick={() => void close()}>Cancel</button>
    </div>
  </dialog>;
}
