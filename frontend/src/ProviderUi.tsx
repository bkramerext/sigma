import { GeminiRequestError, geminiMessage } from './gemini-connection-errors';
import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import SigmaSelect from './SigmaSelect';
import { RoleModelPill } from './RoleModelPill';
import DialogDismissButton from './DialogDismissButton';
import { windowAuthUrl } from './window-auth';
import { ModelThinkingPillButton } from './GlobalModelPill';
import { GeminiConfirmationUncertain, isDefinitiveProviderRejection, isAppliedReadUnavailable } from './provider-ui-transport';
import { canConfirmProject, preselectedProject, providerKinds, explicitProviderKinds, type ProviderKind, providerLabels, effectiveConnection, secondaryPillVisible, dialogInitialConnection, isUnchangedProviderDraft, eligibleModels, compatibleEffort, catalogMatches, isHigherCost, availableModes, modeCompatible, modeForSave, catalogSelectionUsable, setupConnectionId, checkProviderSetup, modelTestPreviewMatches, modelTestCanExecute, connectionMethod, connectionForMethod, type ConnectionMethod, type ApiKeyStatus, type ModelTestPreview, type ModelTestStatus, type SetupCheck, type ReasoningMode, type Inventory, type Connection, type ProjectDiscovery, type Catalog, type Model, type PMTSlot, type PMTSwap } from './provider-ui-contract';
import './provider-ui.css';
import GeminiConnectionSetup, { type GeminiConnectionSummary, type GeminiSetupActions } from './GeminiConnectionSetup';
import type { createGeminiSetupRequest } from './provider-session-fence';

/** Injection boundary for mock/replay. No OAuth credentials enter this interface. */
export type ProviderUiTransport = {
  setupGeminiRequest?: ReturnType<typeof createGeminiSetupRequest>;
  modelTestPreview?: (slot: PMTSlot, signal: AbortSignal, fresh?: boolean) => Promise<ModelTestPreview>;
  modelTestExecute?: (preview: ModelTestPreview, signal: AbortSignal) => Promise<ModelTestStatus>;
  modelTestStatus?: (slot: PMTSlot, signal: AbortSignal) => Promise<ModelTestStatus | null>;
  inventory: (signal: AbortSignal) => Promise<Inventory>;
  apiKeyStatus?: (signal: AbortSignal) => Promise<ApiKeyStatus>;
  configureApiKey?: (key: string | null, revision: string, keyRevision: string, signal: AbortSignal) => Promise<ApiKeyStatus>;
  reconcile?: (signal: AbortSignal) => Promise<boolean>;
  select: (connectionId: string | null, revision: string, signal: AbortSignal, enabled?: boolean, slot?: PMTSlot) => Promise<Inventory>;
  swap?: (body: PMTSwap, signal: AbortSignal) => Promise<Inventory>;
  beginPersonal?: (signal: AbortSignal) => Promise<{ attempt_id: string; authorization_url: string; resumed?: boolean }>;
  waitPersonal?: (attemptId: string, signal: AbortSignal, onPending: (id: string) => void) => Promise<{ pending_id: string; account_label: string }>;
  cancelPersonal?: (id: string, kind: 'attempt' | 'pending') => Promise<void>;
  commitPersonal?: (pendingId: string, revision: string, signal: AbortSignal, slot?: PMTSlot) => Promise<Inventory>;
  verifyGemini?: (pendingId: string, projectId: string, signal: AbortSignal) => Promise<boolean>;
  catalogGemini?: (pendingId: string, projectId: string, signal: AbortSignal) => Promise<Model[]>;
  commitGemini?: (pendingId: string, projectId: string, revision: string, signal: AbortSignal, slot?: PMTSlot, pair?: {model_id: string; thinking_id: string}) => Promise<Inventory>;
  beginGemini: (signal: AbortSignal) => Promise<{ attempt_id: string; authorization_url: string; resumed?: boolean }>;
  waitGemini: (attemptId: string, signal: AbortSignal, onPending: (id: string) => void, resumed?: boolean) => Promise<ProjectDiscovery>;
  confirmGemini: (pendingId: string, projectId: string, signal: AbortSignal) => Promise<string>;
  cancelGemini: (id: string, kind?: 'attempt' | 'pending') => Promise<void>;
  disconnectGemini: (connectionId: string, revision: string, signal: AbortSignal) => Promise<Inventory>;
  catalog: (connectionId: string, signal: AbortSignal, slot?: PMTSlot) => Promise<Catalog>;
  saveModel: (connectionId: string, revision: string, modelId: string, thinkingId: string, signal: AbortSignal, slot?: PMTSlot, selectionRevision?: string, modeId?: ReasoningMode) => Promise<Catalog>;
};

function safeChooserUrl(value: string): string | null {
  try {
    const url = new URL(value);
    if (url.username || url.password || url.hash) return null;
    if (url.origin === 'https://accounts.google.com' && url.pathname === '/o/oauth2/v2/auth') return url.href;
  } catch { /* reject invalid URL */ }
  return null;
}

export function GeminiProjectDialog({ transport, onClose, commit, onUncertain }: {
  transport: ProviderUiTransport; onClose: () => void;
  commit: (pendingId: string, projectId: string, signal: AbortSignal) => Promise<void>; onUncertain: () => void;
}) {
  const heading = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const operation = useRef<AbortController | null>(null);
  const attempt = useRef<{ id: string; kind: 'attempt' | 'pending' } | null>(null);
  const chooser = useRef<Window | null>(null);
  const confirming = useRef(false);
  const [discovery, setDiscovery] = useState<ProjectDiscovery | null>(null);
  const [project, setProject] = useState('');
  const [manual, setManual] = useState(false);
  const [handoff, setHandoff] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [started, setStarted] = useState(false);
  function closeChooser() { try { chooser.current?.close(); } catch { /* external tab */ } chooser.current = null; }
  async function begin() {
    if (confirming.current || cancelling.current) return;
    operation.current?.abort(); closeChooser();
    // Open during the user gesture to avoid popup blockers; the opener is
    // removed before navigating to Google. A blocked popup gets a safe link.
    try { chooser.current = window.open('about:blank', '_blank'); if (chooser.current) chooser.current.opener = null; }
    catch { chooser.current = null; }
    const previous = attempt.current; attempt.current = null;
    const controller = new AbortController(); operation.current = controller;
    setStarted(true); setBusy(true); setError(''); setDiscovery(null); setProject(''); setManual(false); setHandoff('');
    try {
      if (previous) {
        attempt.current = previous;
        await transport.cancelGemini(previous.id, previous.kind);
        if (attempt.current === previous) attempt.current = null;
      }
      if (controller.signal.aborted) return;
      const result = await transport.beginGemini(controller.signal);
      if (controller.signal.aborted) { await transport.cancelGemini(result.attempt_id, result.resumed ? 'pending' : 'attempt'); return; }
      attempt.current = { id: result.attempt_id, kind: result.resumed ? 'pending' : 'attempt' };
      const url = result.resumed ? null : safeChooserUrl(result.authorization_url);
      if (!url && !result.resumed) throw new Error('Unsafe Google sign-in handoff.');
      if (url && chooser.current && !chooser.current.closed) chooser.current.location.replace(url);
      else if (url) setHandoff(url);
      const next = await transport.waitGemini(result.attempt_id, controller.signal, id => {
        if (!controller.signal.aborted) attempt.current = { id, kind: 'pending' };
      }, result.resumed);
      if (controller.signal.aborted) return;
      attempt.current = { id: next.pending_id, kind: 'pending' };
      closeChooser(); setDiscovery(next); setProject(preselectedProject(next)); setHandoff('');
    } catch (cause) {
      if (!controller.signal.aborted) { closeChooser(); setHandoff(''); setError(geminiMessage(cause, 'Gemini account or project discovery could not be completed. Retry or cancel.')); }
    } finally { if (!controller.signal.aborted) setBusy(false); }
  }
  const cancelling = useRef(false);
  async function cancel() {
    if (confirming.current || cancelling.current) return;
    cancelling.current = true;
    operation.current?.abort(); closeChooser();
    const previous = attempt.current;
    try {
      if (previous) {
        setBusy(true);
        await transport.cancelGemini(previous.id, previous.kind);
        attempt.current = null;
      }
      onClose();
    } catch { setError('Could not cancel the Gemini authorization. Retry Cancel.'); }
    finally { cancelling.current = false; setBusy(false); }
  }
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => {
      operation.current?.abort(); closeChooser();
      const previous = attempt.current; attempt.current = null;
      if (previous && !confirming.current) void transport.cancelGemini(previous.id, previous.kind).catch(() => undefined);
      element?.close();
    };
  }, [transport]);
  async function confirm() {
    if (!discovery || busy || confirming.current || !canConfirmProject(discovery, project, manual)) return;
    const controller = new AbortController(); operation.current = controller;
    confirming.current = true; setBusy(true); setError('');
    try {
      await commit(discovery.pending_id, project, controller.signal);
      attempt.current = null;
      if (controller.signal.aborted) return;
      onClose();
    } catch (cause) {
      if (controller.signal.aborted) return;
      if (cause instanceof GeminiConfirmationUncertain) {
        attempt.current = null; onUncertain(); onClose();
      } else setError('Could not confirm access to this Google Cloud project. Check the project or retry.');
    } finally {
      confirming.current = false;
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return <dialog ref={dialog} className="google-account-dialog hosted-personal-chatgpt-dialog gemini-project-dialog" aria-labelledby={heading}
    onCancel={event => { event.preventDefault(); void cancel(); }}>
    <div className="privacy-notice-heading"><h2 id={heading}>Connect to Gemini</h2>
      <DialogDismissButton label="Close Gemini connection" onClick={() => void cancel()}/></div>
    <p>Choose the Google account and Cloud project to use for Gemini. Inference charges are associated with the selected Cloud project; your SIGMA sign-in does not change.</p>
    {!discovery && <div className="gemini-project-fields">
      {!started && <button className="chatgpt-sign-in" type="button" onClick={() => void begin()}>Choose Google account</button>}
      {busy && <p role="status">Waiting for Google account authorization…</p>}
      {handoff && <a className="sigma-text-action" href={handoff} target="_blank" rel="noreferrer">Open Google account chooser</a>}
    </div>}
    {discovery && <div className="gemini-project-fields">
      <p>Google account: {discovery.account_label}</p>
      {discovery.discovery_status !== 'ready' && <p role="status">{discovery.discovery_status === 'discovery_denied' ? 'Google Cloud project discovery is not permitted.' : discovery.discovery_status === 'empty' ? 'No accessible projects were listed.' : discovery.discovery_status === 'truncated' ? 'Only some accessible projects could be listed.' : 'Project discovery could not be completed.'}</p>}
      {!manual && discovery.projects.length > 0 && <SigmaSelect ariaLabel="Google Cloud project" value={project}
        options={[{ value: '', label: 'Choose a project', disabled: true }, ...discovery.projects.map(p => ({ value: p.project_id, label: p.label + ' (' + p.project_id + ')' }))]}
        onChange={setProject} disabled={busy}/>}
      {discovery.manual_allowed && <label><input type="checkbox" checked={manual} disabled={busy}
        onChange={event => { setManual(event.target.checked); setProject(''); }}/> Enter project ID manually</label>}
      {manual && <label>Google Cloud project ID <input value={project} onChange={event => setProject(event.target.value.trim())} disabled={busy}/></label>}
      <p>Confirm the project before connecting. Access checks do not prove model availability.</p>
    </div>}
    {error && <p role="alert">{error}</p>}
    <div className="session-remove-confirm-actions">
      {discovery && <button type="button" className="text-view-link" disabled={busy || !canConfirmProject(discovery, project, manual)} onClick={() => void confirm()}>Connect</button>}
      {started && !busy && (!discovery || discovery.discovery_status !== 'ready' || !!error) && <button type="button" className="text-view-link" onClick={() => void begin()}>Retry</button>}
      <button type="button" className="text-view-link" disabled={confirming.current || cancelling.current} onClick={() => void cancel()}>Cancel</button>
    </div>
  </dialog>;
}

/** Draft-only selection; no active provider mutation until the header action. */
/** Local connector entry is visible without a registered inventory. This
 * read-only shell never fabricates a connection or offers transactional writes. */
export type LocalSelection = { enabled: boolean; revision: string };
export const localSelectionRefresh = 'sigma-local-selection-refresh';
const providerChoices = (allowGemini: boolean) => [...explicitProviderKinds.filter(value => allowGemini || value !== 'gemini').map(value => ({value, label: providerLabels[value]})), {value: 'none', label: 'None'}];
export function parseLocalSelection(value: unknown): LocalSelection {
  if (!value || typeof value !== 'object' || !('enabled' in value) || typeof value.enabled !== 'boolean'
      || !('revision' in value) || typeof value.revision !== 'string' || !value.revision) throw new Error('Invalid model selection status');
  return {enabled: value.enabled, revision: value.revision};
}

function ProviderErrorToast({ message, dismiss }: { message: string; dismiss: () => void }) {
  return <div className="request-toast model-provider-error-toast" data-kind="error" role="alert">
    <div className="request-toast-content"><strong>Request Failed</strong><p>{message}</p></div>
    <button className="request-toast-dismiss" type="button" aria-label="Dismiss request error" onClick={dismiss}>×</button>
  </div>;
}
export function ProviderSetupDialog({ signedOut, setupMissing, registrationReady, legacyKind, legacyStatus, personalReady, sponsoredReady, legacyConnect, legacyConfirm, localMaster, initialSelection, onSelectionChange, handoff, sponsorAllowance, refresh, onClose, allowGemini = true, geminiTransport }: {
  signedOut: boolean; setupMissing: string[]; registrationReady: boolean; geminiTransport?: ProviderUiTransport;
  legacyKind?: 'chatgpt' | 'chatgpt_sponsored'; legacyStatus: string; personalReady: boolean; sponsoredReady: boolean;
  legacyConnect?: (signal: AbortSignal, reportError: (message: string) => void) => Promise<boolean>; legacyConfirm: (kind: 'chatgpt' | 'chatgpt_sponsored') => Promise<boolean>; allowGemini?: boolean; localMaster: boolean; initialSelection: LocalSelection | null; onSelectionChange: (next: LocalSelection | null) => void; handoff?: string;
  sponsorAllowance?: string; refresh: () => Promise<void>; onClose: () => void;
}) {
  const heading = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const [kind, setKind] = useState<ProviderKind>(legacyKind ?? 'chatgpt');
  const [enabled, setEnabled] = useState(initialSelection?.enabled ?? false);
  const [statusCheck, setStatusCheck] = useState<'idle' | 'checking' | 'unavailable'>(localMaster && !initialSelection ? 'checking' : 'idle');
  const [readAttempt, setReadAttempt] = useState(0);
  const [conflicted, setConflicted] = useState(false);
  const [saved, setSaved] = useState<LocalSelection | null>(initialSelection);
  const savedRef = useRef<LocalSelection | null>(initialSelection);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const active = useRef(false);
  const mounted = useRef(true);
  const [pendingSponsor, setPendingSponsor] = useState(false);
  const geminiSetup = useRef<GeminiSetupActions>(null);
  const [geminiBusy, setGeminiBusy] = useState(false);
  const [geminiCommitting, setGeminiCommitting] = useState(false);
  const [geminiConnections, setGeminiConnections] = useState<GeminiConnectionSummary[]>([]);
  const [geminiStatus, setGeminiStatus] = useState<'idle' | 'checking' | 'ready' | 'unavailable'>('idle');
  const [geminiReadRevision, setGeminiReadRevision] = useState(0);
  const geminiSetupAvailable = !!geminiTransport?.setupGeminiRequest && allowGemini && !signedOut && !registrationReady && setupMissing.length === 0;
  useEffect(() => {
    if (kind !== 'gemini' || !enabled || !geminiSetupAvailable || !geminiTransport?.setupGeminiRequest) return;
    const controller = new AbortController();
    setGeminiStatus('checking');
    void geminiTransport.setupGeminiRequest('connections', undefined, controller.signal).then(response => {
      if (!response.ok) throw new Error('Gemini status unavailable');
      const result = response.value;
      if (!result || typeof result !== 'object' || !('connections' in result) || !Array.isArray(result.connections)) throw new Error('Gemini status unavailable');
      const rows = result.connections.filter((row): row is GeminiConnectionSummary =>
        !!row && typeof row === 'object' && row.provider === 'gemini' &&
        typeof row.connection_id === 'string' && typeof row.account_label === 'string' &&
        typeof row.project_id === 'string' && ['confirmed', 'reauthorize'].includes(row.status));
      if (rows.length !== result.connections.length) throw new Error('Gemini status unavailable');
      if (!controller.signal.aborted) { setGeminiConnections(rows); setGeminiStatus('ready'); }
    }).catch(() => {
      if (!controller.signal.aborted) { setGeminiConnections([]); setGeminiStatus('unavailable'); }
    });
    return () => controller.abort();
  }, [kind, enabled, geminiSetupAvailable, geminiReadRevision, geminiTransport]);
  const authorization = useRef<AbortController | null>(null);
  const writable = !signedOut && !registrationReady && localMaster && !!saved;
  useEffect(() => {
    mounted.current = true;
    const element = dialog.current;
    return () => { mounted.current = false; authorization.current?.abort(); element?.close(); };
  }, []);
  useLayoutEffect(() => {
    const element = dialog.current;
    if (element && !element.open && statusCheck !== 'checking') element.showModal();
  }, [statusCheck]);
  useEffect(() => {
    if (!localMaster || signedOut || registrationReady || (readAttempt === 0 && initialSelection)) return;
    const controller = new AbortController();
    void fetch('/api/ai/local-selection', {credentials: 'same-origin', cache: 'no-store', signal: controller.signal, headers: {'X-Sigma-Error-Handled': 'true'}})
      .then(async response => {
        if (!response.ok) throw new Error('Model selection status unavailable');
        const next = parseLocalSelection(await response.json());
        if (!controller.signal.aborted) { savedRef.current = next; setSaved(next); setKind(legacyKind ?? 'chatgpt'); setEnabled(next.enabled); setStatusCheck('idle'); setError(''); onSelectionChange(next); }
      }).catch(() => { if (!controller.signal.aborted) { onSelectionChange(null); setStatusCheck('unavailable'); setError('Model selection status could not be read. Check status to retry.'); } });
    return () => controller.abort();
  }, [localMaster, signedOut, registrationReady, readAttempt]);
  async function checkStatus() {
    if (statusCheck === 'checking' || active.current) return;
    setStatusCheck('checking'); setError('');
    window.dispatchEvent(new Event('sigma-cloud-auth-refresh'));
    if (localMaster && !conflicted) { setReadAttempt(n => n + 1); return; }
    try { await refresh(); }
    finally { if (mounted.current) setStatusCheck('unavailable'); }
  }
  async function setAdmission(value: boolean) {
    if (!mounted.current) return false;
    if (!localMaster) return false;
    const current = savedRef.current;
    if (!current) return false;
    // Even an apparent no-op must validate the revision at the server.
    try {
      const response = await fetch('/api/ai/local-selection', {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-Sigma-Error-Handled': 'true'}, body: JSON.stringify({enabled: value, expected_revision: current.revision})});
      if (!response.ok) throw new Error('Selection rejected');
      const next = parseLocalSelection(await response.json());
      if (next.enabled !== value) throw new Error('Selection unconfirmed');
      if (mounted.current) onSelectionChange(next);
      window.dispatchEvent(new Event(localSelectionRefresh));
      if (next.enabled) window.dispatchEvent(new Event('sigma-model-provider-confirmed'));
      if (!mounted.current) return false;
      savedRef.current = next; setSaved(next); return true;
    } catch {
      if (mounted.current) onSelectionChange(null);
      window.dispatchEvent(new Event(localSelectionRefresh));
      savedRef.current = null; setSaved(null); setConflicted(true);
      setError('Model selection could not be confirmed. Close and reopen to check saved settings.');
      return false;
    }
  }
  function close() {
    if (geminiCommitting) return;
    if (authorization.current) { authorization.current.abort(); onClose(); }
    else if (!active.current) onClose();
  }
  async function choose(next: ProviderKind, nextEnabled: boolean, completePendingSponsor = false) {
    if (!completePendingSponsor && nextEnabled === enabled && (!enabled || next === kind)) return;
    if (active.current || geminiBusy || !mounted.current || conflicted || (next === 'gemini' && !allowGemini)) return;
    if (!writable) {
      // Configuration intent only; no authorization or payer write without a fresh server revision.
      setKind(next); setEnabled(nextEnabled); return;
    }
    setPendingSponsor(false);
    // Gemini setup is separate from choosing an execution payer. Merely
    // viewing or connecting Gemini must not disable a working ChatGPT route.
    if (nextEnabled && next === 'gemini') {
      setKind(next); setEnabled(true); setError(''); return;
    }
    active.current = true; setBusy(true); setError('');
    try {
      if (!nextEnabled) {
        if (await setAdmission(false)) setEnabled(false);
        return;
      }
      const verified = next === 'chatgpt' ? personalReady : next === 'chatgpt_sponsored' && sponsoredReady;
      // Selecting an unverified draft must not disable the previous payer.
      // Only explicit None disables admission; commit verified changes.
      if (verified && next !== 'gemini') {
        if (!await legacyConfirm(next)) { setError('The selected connection could not be confirmed.'); return; }
        if (!mounted.current || !await setAdmission(true)) return;
      }
      if (!mounted.current) return;
      if (next === 'chatgpt_sponsored' && !verified) setPendingSponsor(true);
      setKind(next); setEnabled(true);
    } catch { setError('Provider selection could not be confirmed.'); }
    finally { active.current = false; setBusy(false); }
  }
  // Complete only an explicit pending sponsor choice once its health is verified.
  // Closing the dialog or choosing a different provider abandons this intent.
  useEffect(() => {
    if (pendingSponsor && sponsoredReady && enabled && kind === 'chatgpt_sponsored' && writable && !busy && !active.current) {
      void choose('chatgpt_sponsored', true, true);
    }
  }, [pendingSponsor, sponsoredReady, enabled, kind, writable, busy]);
  async function connect() {
    if (!legacyConnect || active.current || !writable || !enabled || kind !== 'chatgpt') return;
    const controller = new AbortController();
    authorization.current = controller;
    active.current = true; setBusy(true); setError('');
    try {
      if (controller.signal.aborted) return;
      let reported = false;
      if (!await legacyConnect(controller.signal, detail => {
        reported = true;
        if (mounted.current && !controller.signal.aborted) setError(detail);
      })) {
        if (!controller.signal.aborted && !reported) setError('ChatGPT authorization was not completed.');
        return;
      }
      if (mounted.current && !controller.signal.aborted) await setAdmission(true);
    } catch { if (!controller.signal.aborted) setError('ChatGPT connection could not be confirmed.'); }
    finally { authorization.current = null; active.current = false; if (!controller.signal.aborted) setBusy(false); }
  }
  return <dialog ref={dialog} className="project-settings-dialog model-provider-dialog" aria-labelledby={heading}
    onCancel={event => { event.preventDefault(); close(); }}>
    <header className="settings-header model-provider-heading">
      <div className="model-provider-title"><h2 id={heading}>Model provider</h2></div>
      <DialogDismissButton label="Close model provider" disabled={geminiCommitting || (busy && !authorization.current)} onClick={close}/>
    </header>
    <div className="settings-body model-provider-fields">
      <div className="model-provider-inline"><span>Provider</span><SigmaSelect ariaLabel="Provider" className="sigma-select-compact"
        value={enabled ? kind : 'none'} options={providerChoices(allowGemini)}
        disabled={busy || geminiBusy || conflicted || statusCheck === 'checking'} onChange={value => void choose(value === 'none' ? kind : value as ProviderKind, value !== 'none')}/>
        {!registrationReady && !signedOut && enabled && kind === 'chatgpt' && <button className="text-view-link" type="button" disabled={!legacyConnect || !writable || busy} onClick={() => void connect()}>{personalReady ? 'Change account' : 'Connect'}</button>}
        {!registrationReady && !signedOut && enabled && allowGemini && kind === 'gemini' && <button type="button" className="text-view-link" disabled={!geminiSetupAvailable || busy || geminiBusy || geminiStatus === 'checking'} onClick={() => geminiSetup.current?.begin()}>{geminiConnections.some(row => row.status === 'confirmed') ? 'Change account' : 'Connect'}</button>}
      </div>
      {!enabled && <p className="settings-hint model-provider-caption">Browse projects without a model provider.</p>}
      {signedOut && <p className="settings-hint">Sign in to SIGMA to select a provider. <a className="text-view-link" href="/api/cloud-auth/login">Sign in with Google</a></p>}
      {!writable && !conflicted && <p className="settings-hint" role="status">{statusCheck === 'checking' ? 'Checking provider status…' : statusCheck === 'unavailable' ? signedOut ? 'A verified SIGMA session is still required. Sign in with Google.' : 'Provider status is still unavailable. Retry or check your SIGMA configuration.' : signedOut ? 'Provider configuration requires a verified SIGMA session.' : 'Provider status could not be confirmed.'} <button className="text-view-link" type="button" disabled={statusCheck === 'checking'} onClick={() => void checkStatus()}>Check status</button></p>}
      {!registrationReady && !signedOut && enabled && kind === 'chatgpt' && <>
        <p className="settings-hint">{legacyStatus}</p>
        {busy && authorization.current && <p className="settings-hint" role="status">Waiting for ChatGPT authorization…</p>}
        {handoff && <a className="text-view-link" href={handoff} target="_blank" rel="noreferrer">Open ChatGPT account chooser</a>}
      </>}
      {!registrationReady && !signedOut && enabled && kind === 'chatgpt_sponsored' && <p className="settings-hint">SIGMA-sponsored inference. {sponsorAllowance ?? 'Allowance unavailable'}.{!sponsoredReady ? ' Not currently verified.' : ''}</p>}
      {!registrationReady && !signedOut && enabled && allowGemini && kind === 'gemini' && <>
        {geminiStatus === 'checking' ? <p className="settings-hint" role="status">Checking Gemini connection…</p>
          : geminiStatus === 'unavailable' ? <p className="settings-hint">Gemini connection status could not be read. <button type="button" className="text-view-link" onClick={() => setGeminiReadRevision(n => n + 1)}>Check status</button></p>
          : geminiConnections.length ? geminiConnections.map(row => <p className="settings-hint" key={row.connection_id}>{row.status === 'confirmed' ? row.account_label + ' · ' + row.project_id : row.account_label + ' · Reconnect required'}</p>)
          : <p className="settings-hint">Not connected</p>}
        {setupMissing.length > 0 ? <p className="settings-hint">Gemini requires administrator setup. Run <code>./sigma setup</code> for details.</p>
          : <p className="settings-hint">Google account and project setup only. The current inference provider is unchanged; Gemini execution is not enabled.</p>}
        {geminiSetupAvailable && geminiTransport && <GeminiConnectionSetup ref={geminiSetup} transport={geminiTransport}
          onBusyChange={setGeminiBusy} onCommittingChange={setGeminiCommitting}
          onConfirmed={() => setGeminiReadRevision(n => n + 1)}/>} 
      </>}
      {enabled && kind !== 'gemini' && (!saved || saved.enabled === false) && !signedOut && <p className="settings-hint">Model access is paused until a verified provider is selected.</p>}
      {!writable && !conflicted && enabled && kind !== 'gemini' && <p className="settings-hint">This choice is not saved until provider status is confirmed.</p>}
      {error && <ProviderErrorToast message={error} dismiss={() => setError('')}/>}
    </div>
  </dialog>;
}

function ProviderSetupCheckPanel({ inventory, slot, catalog, transport, disabled }: {
  inventory: Inventory; slot: PMTSlot; catalog: Catalog | undefined; transport: ProviderUiTransport; disabled: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<SetupCheck | null>(null);
  const [error, setError] = useState('');
  const request = useRef<AbortController | null>(null);
  useLayoutEffect(() => {
    setOpen(false); setBusy(false); setResult(null); setError('');
    return () => { request.current?.abort(); request.current = null; };
  }, [transport, disabled]);
  async function check() {
    if (disabled || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true); setResult(null); setError('');
    try {
      const next = await checkProviderSetup({ catalog: transport.catalog }, inventory, slot, catalog, controller.signal);
      if (!controller.signal.aborted) setResult(next);
    } catch {
      if (!controller.signal.aborted) setError('Setup check unavailable or saved settings changed. Close and reopen the dialog to check current status.');
    } finally {
      if (request.current === controller) {
        request.current = null; setBusy(false);
      }
    }
  }
  return <div>
    <button type="button" className="text-view-link" disabled={disabled} aria-expanded={open}
      onClick={() => { if (open) { request.current?.abort(); request.current = null; setBusy(false); setResult(null); setError(''); } setOpen(!open); }}>Check setup</button>
    {open && !disabled && <div role="group" aria-label="Connection setup check">
      <p className="settings-hint">Catalog snapshot / setup check only. The current configured slot is not independently live-verified. No generation request is sent; generation access is not verified by this check. This check is separate from Test model.</p>
      <button type="button" className="text-view-link" disabled={busy} onClick={() => void check()}>Check setup (no generation request)</button>
      {busy && <p className="settings-hint" role="status">Checking catalog for this snapshot…</p>}
      {result && <div role="status">
        <p className="settings-hint">{slot === 'primary' ? 'Primary' : 'Secondary'}: {result.provider} · {result.model} · {result.effort} · Mode: {result.mode}. Funding: {result.payer}.</p>
        <p className="settings-hint">{result.available ? 'Snapshot configuration is available in the catalog.' : 'Snapshot configuration unavailable or incomplete; check model settings or reconnect.'} {result.generationPreviouslyVerified ? 'Catalog reports prior generation verification; no current generation request was made.' : 'Model generation access not verified.'}</p>
        {result.cutoffWarning && <p className="settings-hint">Google restricted Gemini 3.6 Flash for new and inactive Cloud projects on November 19, 2026. Previously active projects retain access until January 28, 2027.</p>}
      </div>}
      {error && <ProviderErrorToast message={error} dismiss={() => setError('')}/>}
    </div>}
  </div>;
}

function ProviderModelTestPanel({ inventory, slot, catalog, transport, disabled }: {
  inventory: Inventory; slot: PMTSlot; catalog: Catalog | undefined; transport: ProviderUiTransport; disabled: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<ModelTestPreview | null>(null);
  const [status, setStatus] = useState<ModelTestStatus | null>(null);
  const [error, setError] = useState('');
  const [confirm, setConfirm] = useState(false);
  const request = useRef<AbortController | null>(null);
  useLayoutEffect(() => {
    setOpen(false); setBusy(false); setPreview(null); setStatus(null); setError(''); setConfirm(false);
    return () => { request.current?.abort(); request.current = null; };
  }, [transport, disabled]);
  async function read(kind: 'preview' | 'status', fresh = false) {
    if (disabled || request.current || !transport.modelTestPreview || !transport.modelTestStatus) return;
    const controller = new AbortController();
    request.current = controller; setBusy(true); setError(''); setConfirm(false);
    if (kind === 'preview') { setPreview(null); setStatus(null); }
    else setStatus(null);
    try {
      if (kind === 'preview') {
        const next = await transport.modelTestPreview(slot, controller.signal, fresh);
        if (!modelTestPreviewMatches(next, inventory, slot, catalog)) throw new Error('Saved selection changed.');
        if (!controller.signal.aborted) setPreview(next);
      } else {
        const next = await transport.modelTestStatus(slot, controller.signal);
        if (!next) throw new Error('No original test.');
        if (!controller.signal.aborted) setStatus(next);
      }
    } catch {
      if (!controller.signal.aborted) setError(kind === 'preview'
        ? 'Model test preview unavailable for this saved provider or settings changed. No generation request was sent.'
        : 'No verified original model test status is available. No generation request was sent.');
    } finally {
      if (request.current === controller) { request.current = null; setBusy(false); }
    }
  }
  const canRun = !!preview && !!transport.modelTestExecute && modelTestCanExecute(preview)
    && modelTestPreviewMatches(preview, inventory, slot, catalog) && !disabled;
  async function execute() {
    if (!confirm || !canRun || !preview || !transport.modelTestExecute || request.current) return;
    const controller = new AbortController();
    request.current = controller; setBusy(true); setConfirm(false); setStatus(null); setError('');
    const original = preview;
    setPreview({ ...preview, client_execution_attempted: true });
    try {
      const next = await transport.modelTestExecute(original, controller.signal);
      if (!controller.signal.aborted) setStatus(next);
    } catch {
      if (!controller.signal.aborted) setError('Original model test outcome unavailable. Check original test status; do not retry.');
    } finally {
      if (request.current === controller) { request.current = null; setBusy(false); }
    }
  }
  const labels: Record<string, string> = {
    dispatch_disabled: 'Execution disabled', receipt_conflict: 'Original receipt conflict',
    response_not_verified: 'Original response not verified', model_responded: 'Original model response verified',
    response_not_accepted: 'Original response not accepted', incomplete: 'Original response incomplete',
    unknown_held: 'Original outcome unknown; hold retained',
  };
  return <div>
    <button type="button" className="text-view-link" disabled={disabled || !transport.modelTestPreview || !transport.modelTestStatus}
      aria-expanded={open} onClick={() => {
        if (open) {
          request.current?.abort(); request.current = null; setBusy(false); setPreview(null); setStatus(null); setError('');
          setConfirm(false); setOpen(false);
        } else { setOpen(true); void read('preview'); }
      }}>Test model</button>
    {open && !disabled && <div role="group" aria-label="Model test">
      <p className="settings-hint">Preview the saved {slot === 'primary' ? 'Primary' : 'Secondary'} model test. No generation request is sent by preview or status checks.</p>
      {busy && <p className="settings-hint" role="status">Checking model test…</p>}
      {preview && <div role="status">
        <p className="settings-hint">Gemini · {preview.model} · {preview.effort} · Mode: {preview.mode}. Funding: Google Cloud project.</p>
        <p className="settings-hint">Maximum reviewed liability: ${preview.maximum_reviewed_liability_usd}. Execution ceiling: ${preview.maximum_test_liability_usd}.</p>
        <p className="settings-hint">{preview.status === 'cost_bound_unavailable'
          ? 'Blocked: reviewed maximum exceeds the execution ceiling.'
          : preview.client_execution_attempted ? 'An original test was attempted; check original status.'
            : canRun ? 'Server reports execution available; explicit confirmation is required.'
              : 'Physical model test execution is disabled.'} No model call was made by this preview.</p>
      </div>}
      <button type="button" className="text-view-link" disabled={busy || !canRun} onClick={() => setConfirm(true)}>Run model test</button>
      {confirm && canRun && preview && <div role="group" aria-label="Confirm model test">
        <p className="settings-hint">Send one model test using this exact saved slot and payer, with maximum reviewed liability ${preview.maximum_reviewed_liability_usd}?</p>
        <button type="button" className="text-view-link" disabled={busy} onClick={() => void execute()}>Confirm model test</button>
        <button type="button" className="text-view-link" onClick={() => setConfirm(false)}>Cancel</button>
      </div>}
      <button type="button" className="text-view-link" disabled={busy} onClick={() => void read('preview')}>Refresh preview</button>
      <button type="button" className="text-view-link" disabled={busy || !!preview?.client_execution_attempted} onClick={() => void read('preview', true)}>Start new preview</button>
      <button type="button" className="text-view-link" disabled={busy} onClick={() => void read('status')}>Check original test status</button>
      {status && <p className="settings-hint" role="status">{labels[status.status]}{status.http_status !== null ? ' · HTTP ' + status.http_status : ''}. {status.physical_receipt_verified ? 'Original physical receipt verified.' : 'No verified physical receipt.'}</p>}
      {error && <ProviderErrorToast message={error} dismiss={() => setError('')}/>}
    </div>}
  </div>;
}

/** Write-only input: never keep a key in a React state, receipt or cache. */
function DirectApiKeyFields({ transport, disabled, revision, configure }: {
  transport: ProviderUiTransport; disabled: boolean; revision: string | null | undefined;
  configure: (key: string | null, keyRevision: string) => Promise<boolean>;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [status, setStatus] = useState<ApiKeyStatus | null>(null);
  const [failed, setFailed] = useState(false);
  const [remove, setRemove] = useState(false);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setStatus(null); setFailed(false); setRemove(false);
    if (input.current) input.current.value = '';
    void transport.apiKeyStatus?.(controller.signal).then(value => {
      if (!controller.signal.aborted) setStatus(value);
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [transport, revision, reload]);
  async function save(removing = false) {
    if (disabled || !status) return;
    const key = removing ? null : input.current?.value.trim() ?? '';
    if (key === '') return;
    if (input.current) input.current.value = '';
    setRemove(false);
    setStatus(null);
    await configure(key, status.revision);
    setReload(n => n + 1);
  }
  return <div className="model-provider-project">
    <p className="settings-hint">OpenAI API charges are billed separately to your API account. A saved key is shared by both slots; replacing or removing it affects both.</p>
    <p className="settings-hint" role="status">{status ? status.configured ? 'API key configured. Model access is not yet verified.' : 'No API key configured.' : failed ? 'Key status unavailable.' : 'Checking key configuration…'}</p>
    {failed && <button type="button" className="text-view-link" disabled={disabled} onClick={() => setReload(n => n + 1)}>Retry</button>}
    <div className="model-provider-inline">
      <label>API key <input ref={input} type="password" aria-label="API key" autoComplete="off" spellCheck={false} maxLength={1024} disabled={disabled || !status}/></label>
      <button type="button" className="text-view-link" disabled={disabled || !status} onClick={() => void save()}>{status?.configured ? 'Replace key' : 'Save key'}</button>
      {status?.configured && <button type="button" className="text-view-link" disabled={disabled} onClick={() => setRemove(true)}>Remove key</button>}
    </div>
    {remove && <div role="group" aria-label="Confirm API key removal">
      <p>Remove this key? Any Primary or Secondary using it will be unavailable until you restore a key or choose another connection.</p>
      <div className="project-model-confirm-actions"><button type="button" disabled={disabled} onClick={() => void save(true)}>Confirm</button><button type="button" onClick={() => setRemove(false)}>Cancel</button></div>
    </div>}
  </div>;
}

export function ModelProviderDialog({ inventory: currentInventory, transport, runMutation, onClose, sponsorAllowance, signedIn = true, stale = false, allowGemini = true, initialSlot = 'primary' }: {
  inventory: Inventory; transport: ProviderUiTransport; runMutation: (action: (signal: AbortSignal) => Promise<unknown>) => Promise<void>;
  onClose: () => void; sponsorAllowance?: string; signedIn?: boolean; stale?: boolean; allowGemini?: boolean; initialSlot?: PMTSlot;
}) {
  const heading = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  // Freeze the revision and committed snapshot at open. A background read
  // must not authorize an old draft against a newer competing selection.
  const [inventory, setInventory] = useState(currentInventory);
  const inventoryRef = useRef(currentInventory);
  const mounted = useRef(true);
  const automaticAttempt = useRef('');
  const [slot, setSlot] = useState<PMTSlot>(initialSlot);
  const dual = !!inventory.secondary && !!transport.swap;
  const master = inventory.model_selection_enabled !== false && inventory.mode !== 'browse';
  const initial = dialogInitialConnection(inventory, slot);
  const requested = slot === 'secondary' ? inventory.secondary?.requested_connection_id : inventory.requested_connection_id;
  const [catalogs, setCatalogs] = useState<Partial<Record<PMTSlot, {catalog: Catalog; keyRevision?: string | null}>>>({});
  const [catalogError, setCatalogError] = useState('');
  const [catalogReload, setCatalogReload] = useState(0);
  const [costPending, setCostPending] = useState<{ model: Model; thinking: string } | null>(null);
  const [enabled, setEnabled] = useState(signedIn && inventory.model_selection_enabled !== false && inventory.mode !== 'browse' && !!initial);
  const [kind, setKind] = useState<ProviderKind>(initial?.provider ?? 'chatgpt');
  const [method, setMethod] = useState<ConnectionMethod>(connectionMethod(initial));
  const [discovery, setDiscovery] = useState<ProjectDiscovery | null>(null);
  const [personal, setPersonal] = useState<{ pending_id: string; account_label: string } | null>(null);
  const [manual, setManual] = useState(false);
  const [project, setProject] = useState('');
  const [verified, setVerified] = useState('');
  const [stagedModels, setStagedModels] = useState<Model[]>([]);
  const [stagedModel, setStagedModel] = useState('');
  const [stagedThinking, setStagedThinking] = useState('');
  const [checking, setChecking] = useState(false);
  const [authorizing, setAuthorizing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [unresolved, setUnresolved] = useState(false);
  const [error, setError] = useState('');
  const [handoff, setHandoff] = useState('');
  const [changing, setChanging] = useState(false);
  const [reconnectAvailable, setReconnectAvailable] = useState(false);
  type StagedAttempt = { id: string; kind: 'attempt' | 'pending'; provider: 'gemini' | 'chatgpt' };
  const attempt = useRef<StagedAttempt | null>(null);
  const personalSupported = inventory.personal_staging_available === true && currentInventory.personal_staging_available === true
    && !!transport.beginPersonal && !!transport.waitPersonal && !!transport.cancelPersonal && !!transport.commitPersonal;
  function cancelAttempt(pending: StagedAttempt) {
    return pending.provider === 'chatgpt' && transport.cancelPersonal
      ? transport.cancelPersonal(pending.id, pending.kind)
      : transport.cancelGemini(pending.id, pending.kind);
  }
  const flow = useRef<AbortController | null>(null);
  const verification = useRef<AbortController | null>(null);
  const chooser = useRef<Window | null>(null);
  const committing = useRef(false);
  const cancelling = useRef(false);
  const completed = useRef(false);
  const directKeySupported = inventory.api_key_configuration_available === true && currentInventory.api_key_configuration_available === true
    && !!transport.apiKeyStatus && !!transport.configureApiKey;
  const existing = connectionForMethod(inventory, kind, method, slot);
  const currentRevision = inventory.revision === currentInventory.revision
    && inventory.api_key_revision === currentInventory.api_key_revision;
  const writable = signedIn && currentRevision && !stale && !unresolved && (slot === 'primary' || master);
  const primaryId = inventory.effective_connection_id;
  const secondaryId = inventory.secondary?.effective_connection_id ?? null;
  const keyRevisionFor = (identifier: string | null) => inventory.connections.some(
    c => c.connection_id === identifier && c.connection_method === 'api_key'
  ) ? inventory.api_key_revision : undefined;
  const primaryKeyRevision = keyRevisionFor(primaryId);
  const secondaryKeyRevision = keyRevisionFor(secondaryId);
  // A background catalog response belongs only to this inventory revision,
  // connection and slot. Never reuse a Primary preference for Secondary.
  useEffect(() => {
    // Keep existing dropdowns mounted while the SAME connection refreshes.
    // Clear only slots whose effective connection identity actually changed.
    setCatalogs(old => {
      const primary = old.primary?.catalog.connection_id === primaryId && old.primary?.keyRevision === primaryKeyRevision ? old.primary : undefined;
      const secondary = old.secondary?.catalog.connection_id === secondaryId && old.secondary?.keyRevision === secondaryKeyRevision ? old.secondary : undefined;
      if (primary === old.primary && secondary === old.secondary) return old;
      return { ...(primary ? { primary } : {}), ...(secondary ? { secondary } : {}) };
    });
    setCatalogError(''); setCostPending(null);
    if (!signedIn || !master || stale || !currentRevision) return;
    const controller = new AbortController();
    for (const [target, identifier, keyRevision] of [['primary', primaryId, primaryKeyRevision], ['secondary', secondaryId, secondaryKeyRevision]] as const) {
      if (!identifier || (target === 'secondary' && !dual)) continue;
      void transport.catalog(identifier, controller.signal, target).then(next => {
        if (!controller.signal.aborted && next.connection_id === identifier) setCatalogs(old => ({ ...old, [target]: {catalog: next, keyRevision} }));
      }).catch(() => { if (!controller.signal.aborted) setCatalogError('Model catalog unavailable.'); });
    }
    return () => controller.abort();
  }, [dual, signedIn, master, stale, currentRevision, primaryId, secondaryId, inventory.revision, primaryKeyRevision, secondaryKeyRevision, transport, catalogReload]);
  const catalog = catalogs[slot];
  const savedConnectionId = slot === 'primary' ? primaryId : secondaryId;
  const committedDraft = !!savedConnectionId && existing?.connection_id === savedConnectionId;
  const selectedKeyRevision = slot === 'primary' ? primaryKeyRevision : secondaryKeyRevision;
  const activeCatalog = currentRevision && committedDraft && catalog?.catalog.connection_id === savedConnectionId
    && catalog.keyRevision === selectedKeyRevision ? catalog.catalog : undefined;
  const currentModel = activeCatalog?.models.find(model => model.id === activeCatalog.selected_model_id);
  const savedMode = activeCatalog?.selected_mode_id;
  const modeChoices = availableModes(currentModel);
  const showMode = modeChoices.some(mode => mode.id === 'pro') && modeChoices.some(mode => mode.id === 'standard');
  const modelChoices = activeCatalog ? eligibleModels(activeCatalog).filter(model => modeCompatible(model, savedMode)) : [];
  function closeChooser() { try { chooser.current?.close(); } catch { /* external tab */ } chooser.current = null; }
  async function discard() {
    flow.current?.abort(); verification.current?.abort(); closeChooser();
    const pending = attempt.current;
    if (pending) {
      await cancelAttempt(pending);
      if (attempt.current === pending) attempt.current = null;
    }
  }
  function dismiss() {
    // Closing does not undo a confirmed mutation or interrupt its receipt
    // reconciliation. Cleanup only abandons an uncommitted OAuth attempt.
    onClose();
  }
  useEffect(() => {
    mounted.current = true;
    const element = dialog.current;
    element?.showModal();
    return () => {
      mounted.current = false;
      flow.current?.abort(); verification.current?.abort(); closeChooser();
      const pending = attempt.current;
      if (pending && !committing.current && !completed.current) void cancelAttempt(pending).catch(() => undefined);
      element?.close();
    };
  }, [transport]);
  async function applySelection(action: (revision: string, signal: AbortSignal) => Promise<Inventory>) {
    if (!mounted.current || committing.current || !writable) return false;
    committing.current = true; setBusy(true); setError('');
    try {
      await runMutation(async signal => {
        const next = await action(inventoryRef.current.revision, signal);
        inventoryRef.current = next;
        setInventory(next);
      });
      return true;
    } catch (cause) {
      if (isDefinitiveProviderRejection(cause)) {
        setUnresolved(true);
        setError('Selection was rejected. Close and reopen to refresh saved settings.');
      } else {
        // Never retry an ambiguous write, or cancel a grant which may have
        // committed. The transport reconciles the durable operation receipt.
        completed.current = true; attempt.current = null;
        setUnresolved(true);
        setError(isAppliedReadUnavailable(cause) ? 'Selection saved; current status could not be read. Close and refresh.' : 'Selection outcome is unresolved. Close and check provider status before retrying.');
      }
      return false;
    } finally { committing.current = false; setBusy(false); }
  }
  async function resetDraft(next: ProviderKind, active: boolean) {
    if (slot === 'primary' ? isUnchangedProviderDraft(inventoryRef.current, enabled, kind, next, active)
      : active === enabled && (active ? next === kind : !inventoryRef.current.secondary?.configured)) return;
    if (committing.current || cancelling.current || !writable) return;
    if (active && next === 'gemini' && !allowGemini) {
      // A previously saved unsupported choice is not consent to switch payer.
      // Enter browse mode and allow the user to choose a supported provider.
      cancelling.current = true; setBusy(true);
      try {
        if (slot === 'primary' && await applySelection((rev, signal) => transport.select(null, rev, signal, false))) setEnabled(true);
      }
      finally { cancelling.current = false; setBusy(false); }
      return;
    }
    // Reflect the chosen Provider synchronously before the transient lock
    // disables its dropdown. This is a draft only: no payer/PMT mutation
    // is implied until the server confirms the selection.
    const previousKind = kind;
    const previousEnabled = enabled;
    const previousMethod = method;
    const restoreDraft = () => {
      if (mounted.current) { setKind(previousKind); setEnabled(previousEnabled); setMethod(previousMethod); }
    };
    setKind(next); setEnabled(active);
    if (next !== kind) setMethod('account');
    cancelling.current = true; setBusy(true);
    try {
      await discard();
      if (!mounted.current) return;
      const saved = inventoryRef.current;
      // When both methods exist, entering ChatGPT is only a draft. The
      // explicit method action below chooses the exact connection/payer.
      const chosen = next === 'chatgpt' && directKeySupported ? undefined
        : connectionForMethod(saved, next, 'account', slot);
      // An unverified draft is not a committed selection. Preserve the
      // previous effective connection until a verified replacement succeeds.
      // Only an explicit None choice disables model access.
      if (!active) {
        if (!await applySelection((rev, signal) => transport.select(null, rev, signal, slot === 'secondary', slot))) {
          restoreDraft();
          return;
        }
      } else if (chosen?.availability === 'available') {
        if (!await applySelection((rev, signal) => transport.select(chosen.connection_id, rev, signal, true, slot))) {
          restoreDraft();
          return;
        }
      }
      if (!mounted.current) return;
      automaticAttempt.current = '';
      completed.current = false;
      setDiscovery(null); setPersonal(null); setChanging(false);
      setManual(false); setProject(''); setVerified(''); setChecking(false);
      setAuthorizing(false); setHandoff(''); setError('');
    } catch { restoreDraft(); setError('Provider selection could not be updated.'); }
    finally { cancelling.current = false; setBusy(false); }
  }
  async function beginAccount() {
    const isPersonal = kind === 'chatgpt';
    if (isPersonal && method !== 'account') return;
    if ((isPersonal && !personalSupported) || (!isPersonal && !allowGemini)) return;
    if (committing.current || cancelling.current || authorizing || busy || !writable) return;
    flow.current?.abort(); verification.current?.abort(); closeChooser();
    try { chooser.current = window.open('about:blank', '_blank'); if (chooser.current) chooser.current.opener = null; }
    catch { chooser.current = null; }
    const controller = new AbortController(); flow.current = controller;
    setChanging(true); setAuthorizing(true); setDiscovery(null); setPersonal(null); setProject(''); setVerified(''); setChecking(false); setError(''); setHandoff('');
    try {
      // Authorization is staged. Do not change the effective payer until
      // the verified account/project commit succeeds.
      if (controller.signal.aborted) return;
      completed.current = false; automaticAttempt.current = '';
      const previous = attempt.current;
      if (previous) { await cancelAttempt(previous); if (attempt.current === previous) attempt.current = null; }
      if (controller.signal.aborted) return;
      const provider = isPersonal ? 'chatgpt' : 'gemini';
      const result = isPersonal ? await transport.beginPersonal!(controller.signal) : await transport.beginGemini(controller.signal);
      const started: StagedAttempt = { id: result.attempt_id, kind: result.resumed ? 'pending' : 'attempt', provider };
      if (controller.signal.aborted) { await cancelAttempt(started); return; }
      attempt.current = started;
      let url: string | null = null;
      if (isPersonal) {
        const candidate = new URL(result.authorization_url, window.location.origin);
        if (candidate.origin === window.location.origin && !candidate.username && !candidate.password && !candidate.search && !candidate.hash
          && candidate.pathname === '/api/ai/personal/stage/open/' + encodeURIComponent(result.attempt_id)) {
          url = windowAuthUrl(candidate.pathname);
        }
      } else url = result.resumed ? null : safeChooserUrl(result.authorization_url);
      if (!url && !result.resumed) throw new Error('Unsafe authorization URL');
      if (url && chooser.current && !chooser.current.closed) chooser.current.location.replace(url);
      else if (url) setHandoff(url);
      const onPending = (id: string) => {
        if (!controller.signal.aborted) attempt.current = { id, kind: 'pending', provider };
      };
      if (isPersonal) {
        const next = await transport.waitPersonal!(result.attempt_id, controller.signal, onPending);
        if (controller.signal.aborted) return;
        attempt.current = { id: next.pending_id, kind: 'pending', provider };
        setPersonal(next);
      } else {
        const next = await transport.waitGemini(result.attempt_id, controller.signal, onPending, result.resumed);
        if (controller.signal.aborted) return;
        attempt.current = { id: next.pending_id, kind: 'pending', provider };
        setDiscovery(next); setManual(next.projects.length === 0);
        setProject(preselectedProject(next));
      }
      closeChooser(); setHandoff('');
    } catch (cause) {
      if (!controller.signal.aborted) { closeChooser(); setHandoff(''); setError(isPersonal ? 'ChatGPT account authorization failed. Retry.' : geminiMessage(cause, 'Google authorization or project discovery failed. Select Connect to retry.')); }
    } finally { if (!controller.signal.aborted) setAuthorizing(false); }
  }
  useEffect(() => {
    verification.current?.abort();
    setVerified(''); setChecking(false); setStagedModels([]); setStagedModel(''); setStagedThinking('');
    if (!enabled || kind !== 'gemini' || !discovery || !canConfirmProject(discovery, project, manual) || !transport.verifyGemini) return;
    const controller = new AbortController(); verification.current = controller;
    setChecking(true); setError('');
    const timer = window.setTimeout(() => {
      void transport.verifyGemini!(discovery.pending_id, project, controller.signal).then(async ok => {
        if (ok && transport.catalogGemini) {
          const models = await transport.catalogGemini(discovery.pending_id, project, controller.signal);
          if (controller.signal.aborted) return;
          if (!models.length) throw new GeminiRequestError(undefined, {code: 'catalog_unavailable'}, 'Gemini model discovery');
          setStagedModels(models);
        }
        if (!controller.signal.aborted) { if (ok) setVerified(project); else setError('Project access could not be verified.'); }
      }).catch((cause) => {
        if (!controller.signal.aborted) setError(geminiMessage(cause, 'Project access could not be verified. Check the project or choose another account.'));
      }).finally(() => { if (!controller.signal.aborted) setChecking(false); });
    }, 250);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [enabled, kind, discovery, project, manual, transport]);
  function updateProject(value: string) {
    if (value === project) return;
    verification.current?.abort(); setVerified(''); setChecking(false); setProject(value);
  }
  // A validated staged account/project is the live selection. Each pending
  // identity/project pair gets at most one automatic write; uncertain outcomes
  // remain locked until the transport's receipt reconciliation.
  useEffect(() => {
    if (!writable || !enabled || busy || authorizing || checking || cancelling.current || committing.current || (kind === 'chatgpt' && method !== 'account')) return;
    const pending = kind === 'chatgpt' && changing && personal && personalSupported
      ? personal.pending_id : kind === 'gemini' && changing && discovery && verified === project && project && transport.commitGemini
        ? discovery.pending_id : null;
    if (!pending) return;
    if (kind === 'gemini' && transport.catalogGemini && !stagedModels.some(m => m.id === stagedModel && m.efforts.some(e => e.id === stagedThinking))) return;
    const key = kind + ':' + pending + ':' + (kind === 'gemini' ? project : '');
    if (automaticAttempt.current === key) return;
    automaticAttempt.current = key;
    void (async () => {
      const ok = await applySelection((rev, signal) => kind === 'chatgpt'
        ? transport.commitPersonal!(pending, rev, signal, slot)
        : transport.commitGemini!(pending, project, rev, signal, slot, transport.catalogGemini ? {model_id: stagedModel, thinking_id: stagedThinking} : undefined));
      if (ok) {
        completed.current = true; attempt.current = null;
        setChanging(false); setPersonal(null); setDiscovery(null); setVerified(''); setChecking(false);
        setReconnectAvailable(false); setCatalogReload(value => value + 1);
      }
    })();
  }, [writable, enabled, busy, authorizing, checking, kind, method, changing, personal, personalSupported, discovery, verified, project, transport, slot, stagedModels, stagedModel, stagedThinking]);
  const locked = busy || unresolved || !currentRevision || stale;
  const switchBlocked = locked || authorizing || checking || changing || !!attempt.current || !!costPending;
  function showSlot(next: PMTSlot, saved = inventoryRef.current) {
    const connection = dialogInitialConnection(saved, next);
    setSlot(next); setKind(connection?.provider ?? 'chatgpt'); setMethod(connectionMethod(connection)); setEnabled(!!connection);
    setDiscovery(null); setPersonal(null); setManual(false); setProject(''); setVerified('');
    setChanging(false); setHandoff(''); setError(''); automaticAttempt.current = '';
  }
  function switchSlot(next: PMTSlot) {
    if (switchBlocked || next === slot || (next === 'secondary' && !master)) return;
    showSlot(next);
  }
  const swapReady = !!primaryId && !!secondaryId
    && inventory.connections.some(connection => connection.connection_id === primaryId && connection.availability === 'available')
    && inventory.connections.some(connection => connection.connection_id === secondaryId && connection.availability === 'available');
  async function configureKey(key: string | null, keyRevision: string) {
    if (!directKeySupported || !transport.configureApiKey || !writable || switchBlocked) return false;
    // One global credential CAS uses the inventory (Primary) revision, not
    // a slot preference revision. Do not send or journal another write on error.
    setCatalogs({});
    const ok = await applySelection(async (revision, signal) => {
      await transport.configureApiKey!(key, revision, keyRevision, signal);
      return transport.inventory(signal);
    });
    if (ok) setCatalogReload(value => value + 1);
    return ok;
  }
  async function useMethodConnection() {
    if (!directKeySupported || !existing || existing.availability !== 'available' || !writable || switchBlocked) return;
    if (existing.connection_id === savedConnectionId) return;
    if (await applySelection((rev, signal) => transport.select(existing.connection_id, rev, signal, true, slot))) {
      setCatalogReload(value => value + 1);
    }
  }
  async function swapSlots() {
    if (!writable || switchBlocked || !transport.swap || !primaryId || !secondaryId || !swapReady) return;
    const changed = await applySelection(async (revision, signal) => {
      // Fetch current slot-specific preference revisions. A slow catalog read
      // must never leave an otherwise valid Swap control permanently disabled.
      const [first, second] = await Promise.all([
        transport.catalog(primaryId, signal, 'primary'),
        transport.catalog(secondaryId, signal, 'secondary'),
      ]);
      if (!catalogSelectionUsable(first) || !catalogSelectionUsable(second)) throw new Error('Both slots need an available Model, Thinking and compatible Mode.');
      return transport.swap!({
        expected_revision: revision, primary_connection_id: primaryId, secondary_connection_id: secondaryId,
        primary_preference_revision: first.revision, secondary_preference_revision: second.revision,
      }, signal);
    });
    if (changed) { setCatalogReload(value => value + 1); showSlot(slot); }
  }
  async function savePair(model: Model, thinking: string, mode: ReasoningMode | undefined = savedMode) {
    if (!writable || locked || changing || authorizing || !!catalogError || !committedDraft || !activeCatalog || !savedConnectionId
      || !eligibleModels(activeCatalog).includes(model) || !model.efforts.some(e => e.id === thinking)
      || !modeCompatible(model, mode)) return;
    if (activeCatalog.selected_model_id === model.id && activeCatalog.selected_thinking_id === thinking && savedMode === mode) return;
    setCostPending(null);
    let committedCatalog: Catalog | null = null;
    const saved = await applySelection(async (revision, signal) => {
      const next = await transport.saveModel(savedConnectionId, activeCatalog.revision, model.id, thinking, signal, slot, revision, modeForSave(model, mode));
      if (next.connection_id !== savedConnectionId) throw new Error('Unexpected catalog connection');
      committedCatalog = next;
      return transport.inventory(signal);
    });
    if (saved && committedCatalog) {
      // Patch the existing controls in place, then revalidate in the background.
      const next = committedCatalog as Catalog;
      setCatalogs(old => ({ ...old, [slot]: {catalog: next, keyRevision: selectedKeyRevision} }));
      setCatalogReload(value => value + 1);
    }
  }
  function chooseModel(id: string) {
    const next = modelChoices.find(model => model.id === id);
    if (!next) return;
    const thinking = compatibleEffort(next, activeCatalog?.selected_thinking_id ?? null);
    if (!thinking) return;
    if (isHigherCost(currentModel, next)) setCostPending({model: next, thinking});
    else void savePair(next, thinking);
  }
  async function disconnectGemini(connection: Connection) {
    if (locked || changing || authorizing || checking) return;
    if (await applySelection((rev, signal) => transport.disconnectGemini(connection.connection_id, rev, signal))) {
      setReconnectAvailable(true); setDiscovery(null); setCatalogs({}); setCatalogReload(value => value + 1);
      setKind('gemini'); setEnabled(true);
    }
  }
  return <dialog ref={dialog} className="project-settings-dialog model-provider-dialog" aria-labelledby={heading}
    onCancel={event => { event.preventDefault(); void dismiss(); }}>
    <div className="settings-header model-provider-heading">
      <div className="model-provider-title"><h2 id={heading}>Model provider</h2></div><DialogDismissButton label="Close model provider" onClick={() => void dismiss()}/>
    </div>
    {dual && <div className="settings-tabs" role="tablist" aria-label="Model configuration">
      <button type="button" role="tab" id={heading + '-primary'} aria-controls={heading + '-slot'} aria-selected={slot === 'primary'} disabled={switchBlocked}
        onClick={() => switchSlot('primary')} onKeyDown={event => { if (event.key === 'ArrowRight' && master && !switchBlocked) { event.preventDefault(); switchSlot('secondary'); document.getElementById(heading + '-secondary')?.focus(); } }}>Primary</button>
      <button type="button" role="tab" id={heading + '-secondary'} aria-controls={heading + '-slot'} aria-selected={slot === 'secondary'} disabled={!master || switchBlocked}
        onClick={() => switchSlot('secondary')} onKeyDown={event => { if (event.key === 'ArrowLeft' && !switchBlocked) { event.preventDefault(); switchSlot('primary'); document.getElementById(heading + '-primary')?.focus(); } }}>Secondary</button>
    </div>}
    <div className="settings-body model-provider-fields" {...(dual ? {role: 'tabpanel', id: heading + '-slot', 'aria-labelledby': heading + '-' + slot} : {})}>
      {dual && slot === 'secondary' && <p className="settings-hint">Used for Skeptic, Supervisor and the second co-investigator in Brainstorm. If no Secondary is configured, Primary is used.</p>}
      <div className="model-provider-inline"><span>Provider</span><SigmaSelect ariaLabel="Provider" className="sigma-select-compact"
        value={enabled ? kind : 'none'} options={providerChoices(allowGemini)}
        disabled={signedIn && locked} onChange={value => { const next = value === 'none' ? kind : value as ProviderKind; if (signedIn) void resetDraft(next, value !== 'none'); else { setKind(next); setEnabled(value !== 'none'); } }}/>
        {signedIn && enabled && kind === 'chatgpt' && method === 'account' && <button className="text-view-link" type="button" disabled={!personalSupported || locked || authorizing} onClick={() => void beginAccount()}>{personal || existing ? 'Change account' : 'Connect'}</button>}
        {signedIn && enabled && allowGemini && kind === 'gemini' && <button className="text-view-link" type="button" disabled={locked || authorizing} onClick={() => void beginAccount()}>{discovery || existing?.availability === 'available' ? 'Change account' : existing || reconnectAvailable ? 'Reconnect' : 'Connect'}</button>}
      </div>
      {!enabled && <p className="settings-hint model-provider-caption">{slot === 'secondary' ? inventory.secondary?.configured ? 'The saved Secondary connection is unavailable.' : 'Secondary is unconfigured; these roles use Primary.' : inventory.mode === 'browse' ? 'Browse projects without a model provider.' : 'Choose a provider, or select None to browse without a model provider.'}</p>}
      {!signedIn && <p className="settings-hint">Sign in to SIGMA to select a provider. <a className="text-view-link" href="/api/cloud-auth/login">Sign in with Google</a></p>}
      {signedIn && enabled && kind === 'chatgpt_sponsored' && <p className="settings-hint">SIGMA-sponsored inference. {sponsorAllowance ?? 'Allowance unavailable'}.{existing?.availability !== 'available' && ' Not currently available.'}</p>}
      {signedIn && enabled && kind === 'chatgpt' && directKeySupported && <div className="model-provider-inline">
        <span>Connection method</span><SigmaSelect ariaLabel="Connection method" className="sigma-select-compact" value={method}
          options={[{value: 'account', label: 'Account sign-in'}, {value: 'api_key', label: 'API key'}]}
          disabled={!writable || switchBlocked} onChange={value => { setMethod(value as ConnectionMethod); setCostPending(null); setError(''); }}/>
        {existing?.availability === 'available' && existing.connection_id !== savedConnectionId && <button type="button" className="text-view-link"
          disabled={!writable || switchBlocked} onClick={() => void useMethodConnection()}>Use selected connection</button>}
      </div>}
      {signedIn && enabled && kind === 'chatgpt' && method === 'api_key' && (directKeySupported
        ? <DirectApiKeyFields transport={transport} disabled={!writable || switchBlocked} revision={inventory.api_key_revision} configure={configureKey}/>
        : <p className="settings-hint">API-key configuration is unavailable in this installation.</p>)}
      {signedIn && enabled && kind === 'chatgpt' && method === 'account' && <>
        <p className="settings-hint">{personal?.account_label ?? (!changing ? existing?.account_label ?? (existing ? 'Connected' : 'Not connected') : 'Not connected')}</p>
        {!personalSupported && <p className="settings-hint">Connecting or changing a ChatGPT account is not available in this installation.</p>}
        {authorizing && <p className="settings-hint" role="status">Waiting for ChatGPT account authorization…</p>}
        {handoff && <a className="text-view-link" href={handoff} target="_blank" rel="noreferrer">Open ChatGPT account chooser</a>}
      </>}
      {signedIn && enabled && !allowGemini && kind === 'gemini' && <p className="settings-hint">The saved provider is unavailable. Choose a supported provider.</p>}
      {signedIn && enabled && allowGemini && kind === 'gemini' && <>
        <p className="settings-hint">{discovery?.account_label ?? (!changing && existing ? existing.account_label ?? 'Connected' : 'Not connected')}</p>
        {authorizing && <p className="settings-hint" role="status">Waiting for Google account authorization…</p>}
        {handoff && <p className="settings-hint" role="alert">Google sign-in was blocked. <a className="text-view-link" href={handoff} target="_blank" rel="noreferrer">Open Google sign-in manually</a></p>}
        {discovery ? <div className="model-provider-project">
          <span>Google Cloud project</span>
          <div className="model-provider-inline">
            <label><input type="radio" name={heading + '-project'} checked={!manual} disabled={locked || !discovery.projects.length} onChange={() => { setManual(false); updateProject(''); }}/> Select project</label>
            <SigmaSelect ariaLabel="Google Cloud project" className="sigma-select-compact" value={manual ? '' : project}
              options={[{ value: '', label: 'Choose a project', disabled: true }, ...discovery.projects.map(p => ({ value: p.project_id, label: p.label + ' (' + p.project_id + ')' }))]}
              disabled={locked || manual || !discovery.projects.length} onChange={updateProject}/>
          </div>
          <div className="model-provider-inline">
            <label><input type="radio" name={heading + '-project'} checked={manual} disabled={locked || !discovery.manual_allowed} onChange={() => { setManual(true); updateProject(''); }}/> Manually enter</label>
            <input aria-label="Google Cloud project ID" value={manual ? project : ''} disabled={locked || !manual} onChange={event => updateProject(event.target.value.trim())}/>
          </div>
          {discovery.discovery_status !== 'ready' && <p className="settings-hint" role="status">Project discovery {discovery.projects.length ? 'returned a partial list' : 'returned no accessible projects'}. Enter an authorized project ID manually.</p>}
          {checking && <p className="settings-hint" role="status">Verifying project access…</p>}
          <p className="settings-hint">Inference charges apply to the selected project.</p>
        </div> : !changing && existing && <p className="settings-hint">Google Cloud project: {existing.project_id}. Inference charges apply to the selected project.{existing.availability !== 'available' && ' Connection unavailable.'}{' '}
          <button className="text-view-link" type="button" disabled={locked || authorizing || checking} onClick={() => void disconnectGemini(existing)}>Disconnect Gemini</button></p>}
      </>}
      {dual && requested && !savedConnectionId && master && <p className="settings-hint" role="status">The saved {slot === 'primary' ? 'Primary' : 'Secondary'} connection is unavailable.</p>}
      {changing && kind === 'gemini' && verified === project && stagedModels.length > 0 && <div className="model-provider-pair-row">
        <label className="model-provider-pair-field"><span>Model</span><SigmaSelect ariaLabel="Gemini Model" className="sigma-select-compact" value={stagedModel} options={[{value: '', label: 'Choose a model', disabled: true}, ...stagedModels.map(m => ({value: m.id, label: m.label}))]} disabled={busy || checking || authorizing} onChange={value => {setStagedModel(value); setStagedThinking('');}}/></label>
        <label className="model-provider-pair-field"><span>Thinking</span><SigmaSelect ariaLabel="Gemini Thinking" className="sigma-select-compact" value={stagedThinking} options={[{value: '', label: 'Choose Thinking', disabled: true}, ...(stagedModels.find(m => m.id === stagedModel)?.efforts.map(e => ({value: e.id, label: e.label})) ?? [])]} disabled={busy || checking || authorizing || !stagedModel} onChange={setStagedThinking}/></label>
      </div>}
      {enabled && master && activeCatalog && existing?.connection_id === savedConnectionId && <div className="model-provider-project">
        <div className="model-provider-pair-row">
          <label className="model-provider-pair-field"><span>Model</span><SigmaSelect ariaLabel="Model" className="sigma-select-compact"
            value={activeCatalog.selected_model_id ?? ''} options={[{value: '', label: 'Choose a model', disabled: true}, ...[...activeCatalog.models].sort((a, b) => priceTier(a) - priceTier(b) || a.label.localeCompare(b.label)).map(model => ({value: model.id, label: modelLabel(model) + (model.availability === 'available' ? '' : ' · Unavailable'), disabled: !modelChoices.includes(model)}))]}
            disabled={!writable || locked || changing || authorizing || checking || !!catalogError || !!costPending} onChange={chooseModel}/></label>
          <label className="model-provider-pair-field"><span>Thinking</span><SigmaSelect ariaLabel="Thinking" className="sigma-select-compact model-provider-thinking-select"
            value={activeCatalog.selected_thinking_id ?? ''} options={[{value: '', label: 'Select', disabled: true}, ...(currentModel?.efforts.map(effort => ({value: effort.id, label: effort.label})) ?? [])]}
            disabled={!writable || locked || changing || authorizing || checking || !!catalogError || !!costPending || !currentModel || !modelChoices.includes(currentModel)} onChange={value => { if (currentModel) void savePair(currentModel, value); }}/></label>
          {showMode && <label className="model-provider-pair-field"><span>Mode</span><SigmaSelect ariaLabel="Mode" className="sigma-select-compact"
            value={savedMode ?? ''} options={[{value: '', label: 'Choose Mode', disabled: true}, ...modeChoices.map(mode => ({value: mode.id, label: mode.label}))]}
            disabled={!writable || locked || changing || authorizing || checking || !!catalogError || !!costPending || !currentModel || !activeCatalog.selected_thinking_id}
            onChange={value => { if (currentModel && activeCatalog.selected_thinking_id && modeChoices.some(mode => mode.id === value)) void savePair(currentModel, activeCatalog.selected_thinking_id, value as ReasoningMode); }}/></label>}
        </div>
        {savedMode === 'pro' && <p className="settings-hint">{showMode ? 'Pro stays selected when changing Model or Thinking. Select Standard explicitly before choosing a model that does not support Pro.' : 'The saved Pro mode is no longer verified for this model. Restore a verified connection before changing the selection.'}</p>}
        {costPending && <div role="group" aria-label="Confirm higher model cost">
          <p>Switch to {costPending.model.label} at the higher API cost tier ({costPending.model.relative_cost} vs. {currentModel?.relative_cost ?? 'unknown'})?</p>
          <div className="project-model-confirm-actions"><button type="button" disabled={!writable || locked} onClick={() => void savePair(costPending.model, costPending.thinking)}>Confirm</button><button type="button" onClick={() => setCostPending(null)}>Cancel</button></div>
        </div>}
      </div>}
      {enabled && master && !changing && committedDraft && !activeCatalog && !catalogError && <p className="settings-hint" role="status">Checking available models and Thinking for this connection…</p>}
      {enabled && master && !changing && !!savedConnectionId && !committedDraft && <p className="settings-hint">Choose and use the desired connection before editing its model settings.</p>}
      {enabled && master && !changing && !savedConnectionId && <p className="settings-hint" role="alert">No usable model connection. Connect an account and select a verified model to continue.</p>}
      {enabled && master && activeCatalog && !catalogSelectionUsable(activeCatalog) && <p className="settings-hint" role="alert">Connection incomplete: choose an available Model and Thinking. Account or key configuration alone is not a usable model connection.</p>}
      <ProviderModelTestPanel
        key={JSON.stringify(['model-test', slot, inventory.revision, currentInventory.revision, selectedKeyRevision, currentInventory.api_key_revision, setupConnectionId(inventory, slot), setupConnectionId(currentInventory, slot), activeCatalog?.connection_id, activeCatalog?.revision, activeCatalog?.selected_model_id, activeCatalog?.selected_thinking_id, activeCatalog?.selected_mode_id])}
        inventory={inventory} slot={slot} catalog={activeCatalog} transport={transport}
        disabled={!writable || switchBlocked || !enabled || !master || !setupConnectionId(inventory, slot)
          || existing?.connection_id !== setupConnectionId(inventory, slot)
          || (!!savedConnectionId && (!activeCatalog || !!catalogError)) || (kind === 'gemini' && !allowGemini)}/>
      <ProviderSetupCheckPanel
        key={JSON.stringify([slot, inventory.revision, currentInventory.revision, selectedKeyRevision, currentInventory.api_key_revision, setupConnectionId(inventory, slot), setupConnectionId(currentInventory, slot), activeCatalog?.connection_id, activeCatalog?.revision, activeCatalog?.selected_model_id, activeCatalog?.selected_thinking_id, activeCatalog?.selected_mode_id])}
        inventory={inventory} slot={slot} catalog={activeCatalog} transport={transport}
        disabled={!writable || switchBlocked || !enabled || !master || !setupConnectionId(inventory, slot)
          || existing?.connection_id !== setupConnectionId(inventory, slot)
          || (!!savedConnectionId && (!activeCatalog || !!catalogError)) || (kind === 'gemini' && !allowGemini)}/>
      {catalogError && <p className="settings-hint" role="alert">{catalogError} <button type="button" className="text-view-link" disabled={switchBlocked} onClick={() => setCatalogReload(value => value + 1)}>Retry</button></p>}
      {!error && !busy && !currentRevision && <p className="settings-hint" role="alert">Saved provider settings changed. Close and reopen to continue.</p>}
      {enabled && inventory.model_selection_enabled === false && !busy && <p className="settings-hint">Model access is paused until a verified provider is selected.</p>}
      {error && <ProviderErrorToast message={error} dismiss={() => setError('')}/>}
    </div>
    {dual && <div className={`model-provider-swap-footer model-provider-swap-footer-${slot}`}>
      <button type="button" className="text-view-link" disabled={!master || !writable || switchBlocked || !swapReady}
        onClick={() => void swapSlots()}>{slot === 'primary' ? 'Swap with Secondary' : 'Swap with Primary'}</button>
    </div>}
  </dialog>;
}

type Pill = { className?: string; content: ReactNode; tooltip?: string; accessibleLabel: string; triggerRef?: (element: HTMLElement | null) => void };
export function ProviderSelector({ inventory, transport, runMutation, onLegacyAction, refresh, stale, uncertain, pill, className, disabled = false, sponsorAllowance, allowGemini = true, openRequested = false, onRequestedClose }: {
  inventory: Inventory; transport: ProviderUiTransport; runMutation: (action: (signal: AbortSignal) => Promise<unknown>) => Promise<void>;
  onLegacyAction: (kind: 'chatgpt' | 'chatgpt_sponsored', action: 'connect' | 'disconnect') => Promise<void>;
  refresh: () => Promise<void>; stale: boolean; uncertain: boolean; pill: Pill; className: string; disabled?: boolean; sponsorAllowance?: string; allowGemini?: boolean; openRequested?: boolean; onRequestedClose?: () => void;
}) {
  const [providerDialog, setProviderDialog] = useState(openRequested);
  const [dialogSlot, setDialogSlot] = useState<PMTSlot>('primary');
  const [gemini, setGemini] = useState(false);
  const anchor = useRef<HTMLElement | null>(null);
  const closeGemini = () => { setGemini(false); requestAnimationFrame(() => anchor.current?.focus()); };
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const mutation = useRef<AbortController | null>(null);
  const effective = effectiveConnection(inventory);
  const selected = inventory.mode === 'explicit' ? inventory.connections.find(c => c.connection_id === inventory.requested_connection_id) : effective;
  useEffect(() => () => mutation.current?.abort(), []);
  async function mutate(action: (signal: AbortSignal) => Promise<Inventory>) {
    if (mutation.current || stale) return;
    const controller = new AbortController();
    mutation.current = controller; setBusy(true); setError('');
    try {
      await runMutation(signal => action(signal));
    } catch { if (!controller.signal.aborted) setError('Provider choice could not be confirmed. Refresh and retry.'); }
    finally { if (mutation.current === controller) { mutation.current = null; setBusy(false); } }
  }
  async function legacy(kind: 'chatgpt' | 'chatgpt_sponsored', action: 'connect' | 'disconnect') {
    if (busy || stale) return;
    setBusy(true); setError('');
    try { await runMutation(() => onLegacyAction(kind, action)); } catch { setError('Provider connection could not be changed.'); }
    finally { setBusy(false); }
  }
  function choose(value: string) {
    if (value === 'claude' || stale || (!allowGemini && (value.includes(':gemini') || value === 'automatic'))) return;
    const match = inventory.connections.find(c => 'connection:' + c.connection_id === value);
    if (match) {
      if (inventory.mode === 'explicit' && match.connection_id === inventory.requested_connection_id) return;
      if (match.availability !== 'available' || (!allowGemini && match.provider === 'gemini')) return;
      void mutate(signal => transport.select(match.connection_id, inventory.revision, signal)); return;
    }
    if (value === 'automatic' && inventory.mode !== 'auto') void mutate(signal => transport.select(null, inventory.revision, signal));
    else if (value === 'connect:gemini') setGemini(true);
    else if (value.startsWith('disconnect:gemini:')) {
      const target = inventory.connections.find(c => c.provider === 'gemini' && 'disconnect:gemini:' + c.connection_id === value);
      if (target) void mutate(signal => transport.disconnectGemini(target.connection_id, inventory.revision, signal));
    }
    else if (value === 'connect:chatgpt') void legacy('chatgpt', 'connect');
    else if (value === 'connect:chatgpt_sponsored') void legacy('chatgpt_sponsored', 'connect');
    else if (value === 'disconnect:chatgpt') void legacy('chatgpt', 'disconnect');
  }
  const options: { value: string; label: string; disabled?: boolean; icon?: ReactNode }[] = providerKinds.filter(kind => allowGemini || kind !== 'gemini').flatMap<{ value: string; label: string; disabled?: boolean; icon?: ReactNode }>(kind => {
    if (kind === 'claude') return [{ value: 'claude', label: 'Claude · Not yet supported', disabled: true, icon: <svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true"><path stroke="#d97757" strokeWidth="2.6" strokeLinecap="round" d="M12 2v20M2 12h20M5 5l14 14M5 19L19 5"/></svg> }];
    const matches = inventory.connections.filter(c => c.provider === kind);
    return matches.length ? matches.map(c => ({
      value: 'connection:' + c.connection_id, label: [providerLabels[kind], c.project_id ?? c.account_label, c.availability === 'available' ? '' : 'Unavailable'].filter(Boolean).join(' · '),
      disabled: c.availability !== 'available',
    })) : [{ value: 'connect:' + kind, label: providerLabels[kind], disabled: false }];
  });
  if (allowGemini && inventory.connections.some(c => c.provider === 'gemini')) options.push({ value: 'connect:gemini', label: 'Change Gemini account / project' });
  const geminiConnections = inventory.connections.filter(c => allowGemini && c.provider === 'gemini');
  for (const connection of geminiConnections) options.push({ value: 'disconnect:gemini:' + connection.connection_id, label: 'Disconnect Gemini' + (geminiConnections.length > 1 ? ' · ' + [connection.account_label, connection.project_id].filter(Boolean).join(' · ') : '') });
  if (effective?.provider === 'chatgpt' && connectionMethod(effective) === 'account') options.push({ value: 'disconnect:chatgpt', label: 'Disconnect ChatGPT' });
  for (const kind of ['chatgpt', 'chatgpt_sponsored'] as const) {
    if (inventory.connections.some(c => c.provider === kind) && !inventory.connections.some(c => c.provider === kind && c.availability === 'available')) options.push({ value: 'connect:' + kind, label: 'Connect ' + providerLabels[kind] });
  }
  if (allowGemini && inventory.mode === 'explicit') options.push({ value: 'automatic', label: 'Use automatic selection' });
  const showSecondary = secondaryPillVisible(inventory);
  if (inventory.explicit_selection) return <>
    <div className={`provider-role-pill-group ${className}`} aria-label="Model roles">
      <RoleModelPill slot="primary" rightmost={!showSecondary} inventory={inventory} transport={transport}
        runMutation={runMutation} disabled={disabled} stale={stale} sponsorAllowance={sponsorAllowance}
        onOpen={selected => { setDialogSlot(selected); setProviderDialog(true); }}
        onTrigger={element => { anchor.current = element; pill.triggerRef?.(element); }}/>
      {showSecondary && <RoleModelPill slot="secondary" rightmost inventory={inventory} transport={transport}
        runMutation={runMutation} disabled={disabled} stale={stale} sponsorAllowance={sponsorAllowance}
        onOpen={selected => { setDialogSlot(selected); setProviderDialog(true); }}
        onTrigger={element => { if (element) anchor.current = element; }}/>}
    </div>
    {providerDialog && <ModelProviderDialog allowGemini={allowGemini} initialSlot={dialogSlot} inventory={inventory}
      transport={transport} runMutation={runMutation} stale={stale} sponsorAllowance={sponsorAllowance}
      onClose={() => { setProviderDialog(false); onRequestedClose?.(); requestAnimationFrame(() => anchor.current?.focus()); }}/>}
    {stale && <button type="button" className="text-view-link" onClick={() => void refresh()}>Check provider status</button>}
  </>;
  return <>
    <SigmaSelect ariaLabel="Provider" value={selected ? 'connection:' + selected.connection_id : ''} options={options} onChange={choose}
      disabled={disabled || busy || gemini || stale} pill={{ ...pill, triggerRef: element => { anchor.current = element; pill.triggerRef?.(element); } }} className={className}/>
    {(error || stale || (inventory.mode === 'explicit' && !effective)) && <span className="provider-ui-error" role="alert">{uncertain ? 'Provider change outcome is unresolved. Check status before changing providers.' : error || (stale ? 'Provider status could not be confirmed. Refresh to retry.' : 'The selected provider is unavailable.')}{stale && <button type="button" className="text-view-link" onClick={() => void refresh()}>Retry</button>}</span>}
    {allowGemini && gemini && <GeminiProjectDialog transport={transport} onClose={closeGemini} commit={async (pendingId, projectId, dialogSignal) => {
      let confirmed = false;
      let failure: unknown;
      try {
        await runMutation(async signal => {
          if (dialogSignal.aborted || signal.aborted) return;
          try {
            const id = await transport.confirmGemini(pendingId, projectId, signal);
            confirmed = true;
            if (dialogSignal.aborted || signal.aborted) return;
            const next = await transport.inventory(signal);
            if (dialogSignal.aborted || signal.aborted) return;
            if (next.requested_connection_id !== id || next.mode !== 'explicit') await transport.select(id, next.revision, signal);
          } catch (cause) { failure = cause; throw cause; }
        });
      } catch {
        if (confirmed || !isDefinitiveProviderRejection(failure)) throw new GeminiConfirmationUncertain();
        throw failure;
      }
    }} onUncertain={() => { setError('Gemini confirmation may have completed. Check provider status before trying again.'); }}/>}
  </>;
}

const priceTier = (model: Model) => model.relative_cost && /^[$]{1,3}$/.test(model.relative_cost) ? model.relative_cost.length : Infinity;
const modelLabel = (model: Model) => model.relative_cost && /^[$]{1,3}$/.test(model.relative_cost) ? model.label + ' · ' + model.relative_cost : model.label;
/** Connection-keyed selector: only current catalog responses can update it. */
export function ConnectionModelSelector({ connection, transport, runMutation, blocked = false, selectionRevision }: { connection: Connection; transport: ProviderUiTransport; runMutation: (action: (signal: AbortSignal) => Promise<unknown>) => Promise<void>; blocked?: boolean; selectionRevision?: string }) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [reload, setReload] = useState(0);
  const [uncertain, setUncertain] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<Model | null>(null);
  const [revision, setRevision] = useState({ model: 0, thinking: 0 });
  const [position, setPosition] = useState({ left: 8, top: 8 });
  const mutation = useRef<AbortController | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const confirmButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    setCatalog(null); setPending(null); setBusy(false); setError('');
    void transport.catalog(connection.connection_id, controller.signal).then(next => {
      if (!controller.signal.aborted) {
        if (catalogMatches(next, connection)) setCatalog(next); else setError('Model catalog unavailable.');
      }
    }).catch(() => { if (!controller.signal.aborted) setError('Model catalog unavailable.'); });
    return () => { controller.abort(); mutation.current?.abort(); mutation.current = null; };
  }, [connection.connection_id, transport, reload]);
  const current = catalog && catalogMatches(catalog, connection) ? catalog : null;
  const model = current?.models.find(m => m.id === current.selected_model_id);
  const choices = current ? eligibleModels(current).filter(choice => modeCompatible(choice, current.selected_mode_id)).sort((a, b) => priceTier(a) - priceTier(b) || a.label.localeCompare(b.label)) : [];
  const index = choices.findIndex(m => m.id === model?.id);
  const next = index < 0 ? (current?.selected_mode_id === 'pro' ? undefined : choices[0]) : choices.length > 1 ? choices[(index - 1 + choices.length) % choices.length] : undefined;
  const effortIndex = model?.efforts.findIndex(e => e.id === current?.selected_thinking_id) ?? -1;
  const nextEffort = model && choices.includes(model) && model.efforts.length > 1 ? model.efforts[(effortIndex + 1) % model.efforts.length] : null;
  const dismiss = () => { setPending(null); trigger.current?.focus(); };
  useEffect(() => {
    if (!pending) return;
    const place = () => {
      const rect = trigger.current?.getBoundingClientRect();
      if (!rect) return;
      setPosition({ left: Math.max(8, Math.min(rect.left, window.innerWidth - Math.min(320, window.innerWidth - 16) - 8)),
        top: rect.bottom + 160 < window.innerHeight ? rect.bottom + 8 : Math.max(8, rect.top - 160) });
    };
    const key = (event: KeyboardEvent) => { if (event.key === 'Escape') { event.preventDefault(); dismiss(); } };
    place(); confirmButton.current?.focus();
    window.addEventListener('resize', place); window.addEventListener('scroll', place, true);
    document.addEventListener('keydown', key, true);
    return () => { window.removeEventListener('resize', place); window.removeEventListener('scroll', place, true); document.removeEventListener('keydown', key, true); };
  }, [pending]);
  async function save(choice: Model, effort: string | null, cycle: 'model' | 'thinking') {
    if (current?.selected_model_id === choice.id && current.selected_thinking_id === effort) return;
    if (blocked || uncertain || !current || !effort || !choices.includes(choice) || !choice.efforts.some(e => e.id === effort) || mutation.current) return;
    const controller = new AbortController(); mutation.current = controller;
    setBusy(true); setError(''); dismiss();
    let applied = false;
    try {
      await runMutation(async signal => {
        if (controller.signal.aborted || signal.aborted) return;
        const nextCatalog = await transport.saveModel(connection.connection_id, current.revision, choice.id, effort, signal, 'primary', selectionRevision, modeForSave(choice, current.selected_mode_id));
        applied = true;
        if (!controller.signal.aborted && !signal.aborted) {
          if (!catalogMatches(nextCatalog, connection)) throw new Error('Unexpected catalog connection');
          setCatalog(nextCatalog); setRevision(r => ({ ...r, [cycle]: r[cycle] + 1 }));
        }
      });
    } catch (cause) {
      if (!controller.signal.aborted) {
        setCatalog(null);
        if (applied || isAppliedReadUnavailable(cause)) {
          // The matching applied receipt is terminal. Recovery is a read,
          // not another preference write, even if inventory is unchanged.
          setUncertain(false);
          setError('Model preference saved; catalog unavailable. Retry to read the saved selection.');
        } else if (!isDefinitiveProviderRejection(cause)) {
          setUncertain(true);
          setError('Model preference outcome is unresolved. Model changes are disabled until server reconciliation.');
        } else {
          try {
            const actual = await transport.catalog(connection.connection_id, controller.signal);
            if (!controller.signal.aborted && catalogMatches(actual, connection)) setCatalog(actual);
          } catch { /* rejected write, read unavailable: permit explicit read retry */ }
          if (!controller.signal.aborted) setError('Model preference could not be confirmed. Check the saved selection.');
        }
      }
    }
    finally { if (mutation.current === controller) { mutation.current = null; setBusy(false); } }
  }
  const effort = model?.efforts.find(e => e.id === current?.selected_thinking_id);
  const label = model ? modelLabel(model) : current ? 'Unavailable' : error ? 'Unavailable' : 'Checking models…';
  const nextThinking = next && compatibleEffort(next, current?.selected_thinking_id ?? null);
  const thinkingNotice = nextThinking && nextThinking !== current?.selected_thinking_id
    ? ' Switching models also changes Thinking to ' + (next?.efforts.find(e => e.id === nextThinking)?.label ?? nextThinking) + '.' : '';
  return <span className="global-model-pill-position provider-model-position" style={{visibility: current || error ? 'visible' : 'hidden'}}>
    <ModelThinkingPillButton buttonRef={trigger} label={label} thinkingLabel={effort ? 'Thinking · ' + effort.label + (model && modeCompatible(model, current?.selected_mode_id) && current?.selected_mode_id === 'pro' ? ' · Pro' : '') : null}
      tooltip={error || 'Applies to the next admitted request; in-flight calls are unchanged. Click the upper half to cycle models; lower half to cycle thinking.' + thinkingNotice}
      disabled={blocked || uncertain || !current || busy || !!pending || (!next && !nextEffort)}
      modelCycleRevision={revision.model} thinkingCycleRevision={revision.thinking}
      onCycleModel={() => { if (!next) return; if (isHigherCost(model, next)) setPending(next); else void save(next, compatibleEffort(next, current?.selected_thinking_id ?? null), 'model'); }}
      onCycleThinking={() => { if (model && nextEffort) void save(model, nextEffort.id, 'thinking'); }}/>
    {error && <span className="global-model-error" role="alert">{error}{!current && !uncertain && <button type="button" className="text-view-link" onClick={() => setReload(r => r + 1)}>Retry</button>}</span>}
    {pending && createPortal(<div className="project-model-confirm-popover global-model-confirm-popover" role="group" aria-label="Confirm higher model cost" style={position}>
      <p>Switch to {pending.label} at the higher API cost tier ({pending.relative_cost} vs. {model?.relative_cost ?? 'unknown'})?</p>
      <div className="project-model-confirm-actions">
        <button ref={confirmButton} type="button" disabled={blocked || busy} onClick={() => void save(pending, compatibleEffort(pending, current?.selected_thinking_id ?? null), 'model')}>Confirm</button>
        <button type="button" onClick={dismiss}>Cancel</button>
      </div></div>, document.body)}
  </span>;
}
