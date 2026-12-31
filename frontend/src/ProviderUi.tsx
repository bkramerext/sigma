import { GeminiRequestError, geminiMessage } from './gemini-connection-errors';
import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import SigmaSelect from './SigmaSelect';
import { RoleModelPill } from './RoleModelPill';
import DialogDismissButton from './DialogDismissButton';
import ProviderErrorToast, { revealProviderOutcome } from './ProviderErrorToast';
import { windowAuthUrl } from './window-auth';
import { accountAdapterFor, cancelStagedAttempt, safeGoogleChooserUrl, type StagedAttempt } from './provider-account-adapters';
import { ModelThinkingPillButton } from './GlobalModelPill';
import { GeminiConfirmationUncertain, isDefinitiveProviderRejection, isAppliedReadUnavailable, modelTestRequestFailure, personalAuthorizationFailure } from './provider-ui-transport';
import { canConfirmProject, preselectedProject, projectDiscoveryIssue, providerKinds, explicitProviderKinds, type ProviderKind, providerLabels, effectiveConnection, secondaryPillVisible, dialogInitialConnection, isUnchangedProviderDraft, eligibleModels, compatibleEffort, missingModelDefaults, catalogMatches, availableModes, modeCompatible, modeForSave, preferredMode, catalogSelectionUsable, setupConnectionId, modelTestPreviewMatches, geminiConnectionCheckMatches, geminiConnectionCheckOutcome, type GeminiConnectionCheck, modelTestFunding, type ModelTestFunding, modelTestCanExecute, modelTestOutcome, modelTestRejected, discoverGeminiModel, modelTestBlockedMessage, connectionMethod, connectionForMethod, type ConnectionMethod, type ApiKeyStatus, type ModelTestPreview, type ModelTestStatus, type ReasoningMode, type Inventory, type Connection, type ProjectDiscovery, type Catalog, type Model, type PMTSlot, type PMTSwap } from './provider-ui-contract';
import { modelDisplayLabel } from './model-pill-label';
import './provider-ui.css';
import GeminiConnectionSetup, { type GeminiConnectionSummary, type GeminiSetupActions } from './GeminiConnectionSetup';
import type { createGeminiSetupRequest } from './provider-session-fence';

/** Injection boundary for mock/replay. No OAuth credentials enter this interface. */
export type ProviderUiTransport = {
  setupGeminiRequest?: ReturnType<typeof createGeminiSetupRequest>;
  geminiConnectionCheck?: (slot: PMTSlot, signal: AbortSignal) => Promise<GeminiConnectionCheck>;
  modelTestPreview?: (slot: PMTSlot, signal: AbortSignal, selectionRevision: string, preferenceRevision: string, diagnosticScope: string, routine?: boolean) => Promise<ModelTestPreview>;
  modelTestExecute?: (preview: ModelTestPreview, signal: AbortSignal, diagnosticScope: string) => Promise<ModelTestStatus>;
  modelTestStatus?: (slot: PMTSlot, signal: AbortSignal, selectionRevision: string, preferenceRevision: string, funding: ModelTestFunding | null, diagnosticScope: string, automatic?: boolean, freshRejected?: boolean) => Promise<ModelTestStatus | null>;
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
  saveModel: (connectionId: string, revision: string, modelId: string, thinkingId: string, signal: AbortSignal, slot?: PMTSlot, selectionRevision?: string, modeId?: ReasoningMode, preferPro?: boolean) => Promise<Catalog>;
};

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
      const url = result.resumed ? null : safeGoogleChooserUrl(result.authorization_url);
      if (!url && !result.resumed) throw new Error('Unsafe Google sign-in handoff.');
      if (url && chooser.current && !chooser.current.closed) chooser.current.location.replace(url);
      else if (url) setHandoff(url);
      const next = await transport.waitGemini(result.attempt_id, controller.signal, id => {
        if (!controller.signal.aborted) attempt.current = { id, kind: 'pending' };
      }, result.resumed);
      if (controller.signal.aborted) return;
      attempt.current = { id: next.pending_id, kind: 'pending' };
      closeChooser(); setDiscovery(next); setProject(preselectedProject(next)); setError(projectDiscoveryIssue(next) ?? ''); setHandoff('');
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
      // End native modality before the parent restores focus to its pill.
      dialog.current?.close();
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
    <p>Choose the Google account and Cloud project to use for Gemini. Your SIGMA sign-in does not change.</p>
    {!discovery && <div className="gemini-project-fields">
      {!started && <button className="chatgpt-sign-in" type="button" onClick={() => void begin()}>Choose Google account</button>}
      {busy && <p role="status">Waiting for Google account authorization…</p>}
      {handoff && <a className="sigma-text-action" href={handoff} target="_blank" rel="noreferrer">Open Google account chooser</a>}
    </div>}
    {discovery && <div className="gemini-project-fields">
      <p>Google account: {discovery.account_label}</p>
      {discovery.projects.length > 0 && discovery.discovery_status !== 'ready' && <p role="status">{discovery.discovery_status === 'discovery_denied' ? 'Google Cloud project discovery is not permitted.' : discovery.discovery_status === 'empty' ? 'No accessible projects were listed.' : discovery.discovery_status === 'truncated' ? 'Only some accessible projects could be listed.' : 'Project discovery could not be completed.'}</p>}
      {!manual && discovery.projects.length > 0 && <SigmaSelect ariaLabel="Google Cloud project" value={project}
        options={[{ value: '', label: 'Choose a project', disabled: true }, ...discovery.projects.map(p => ({ value: p.project_id, label: p.label + ' (' + p.project_id + ')' }))]}
        onChange={setProject} disabled={busy}/>}
      {discovery.manual_allowed && <label><input type="checkbox" checked={manual} disabled={busy}
        onChange={event => { setManual(event.target.checked); setProject(''); setError(''); }}/> Enter project ID manually</label>}
      {manual && <label>Google Cloud project ID <input value={project} onChange={event => setProject(event.target.value.trim())} disabled={busy}/></label>}
      {(discovery.projects.length > 0 || manual) && <p>Confirm the project before connecting. Access checks do not prove model availability.</p>}
    </div>}
    {error && <ProviderErrorToast message={error} dismiss={() => setError('')}/>}
    <div className="session-remove-confirm-actions">
      {discovery && (discovery.projects.length > 0 || manual) && <button type="button" className="text-view-link" disabled={busy || !canConfirmProject(discovery, project, manual)} onClick={() => void confirm()}>Connect</button>}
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
const providerChoices = (allowGemini: boolean) => [{value: 'none', label: 'None'}, ...explicitProviderKinds.filter(value => allowGemini || value !== 'gemini').map(value => ({value, label: providerLabels[value]}))];
export function parseLocalSelection(value: unknown): LocalSelection {
  if (!value || typeof value !== 'object' || !('enabled' in value) || typeof value.enabled !== 'boolean'
      || !('revision' in value) || typeof value.revision !== 'string' || !value.revision) throw new Error('Invalid model selection status');
  return {enabled: value.enabled, revision: value.revision};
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
      {!writable && !conflicted && enabled && kind !== 'gemini' && <p className="settings-hint">This choice is not saved until provider status is confirmed.</p>}
      {error && <ProviderErrorToast message={error} dismiss={() => setError('')}/>}
    </div>
  </dialog>;
}

async function diagnosticScopeFor(inventory: Inventory, slot: PMTSlot, catalog: Catalog, routine: boolean) {
  const funding = modelTestFunding(inventory, slot);
  const scopeBytes = new TextEncoder().encode(JSON.stringify([
    setupConnectionId(inventory, slot), funding, catalog.selected_model_id,
    catalog.selected_thinking_id, catalog.selected_mode_id ?? 'standard',
    funding === null ? inventory.api_key_revision : null,
    ...(routine ? ['routine-v1'] : []),
  ]));
  const digest = await crypto.subtle.digest('SHA-256', scopeBytes);
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
}

function ProviderModelTestPanel({ inventory, slot, catalog, transport, disabled, automatic, automaticDiscovery, claimAutomatic, onTesting, onRecoverGemini, recoveredOutcome, clearRecoveredOutcome }: {
  inventory: Inventory; slot: PMTSlot; catalog: Catalog | undefined; transport: ProviderUiTransport; disabled: boolean;
  automatic: boolean; automaticDiscovery: boolean; claimAutomatic: () => boolean; onTesting: (testing: boolean) => void;
  onRecoverGemini: () => Promise<void>;
  recoveredOutcome?: {succeeded: boolean; message: string};
  clearRecoveredOutcome: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [success, setSuccess] = useState('');
  const [error, setError] = useState('');
  const request = useRef<AbortController | null>(null);
  const outcome = useRef<HTMLDivElement | null>(null);
  const actionRow = useRef<HTMLDivElement | null>(null);
  useEffect(() => () => onTesting(false), [onTesting]);
  useLayoutEffect(() => {
    setBusy(false); setSuccess(''); setError('');
    return () => { request.current?.abort(); request.current = null; };
  }, [transport]);
  useLayoutEffect(() => {
    if (disabled && request.current) {
      request.current.abort(); request.current = null; setBusy(false); onTesting(false);
    }
  }, [disabled, onTesting]);
  useLayoutEffect(() => {
    if (!error && !success) return;
    const frame = requestAnimationFrame(() => revealProviderOutcome(error ? outcome.current : actionRow.current));
    return () => cancelAnimationFrame(frame);
  }, [error, success]);
  async function test(automaticTest = false) {
    if (disabled || request.current || !catalog || !transport.modelTestPreview
      || !transport.modelTestExecute || !transport.modelTestStatus) return;
    if (automaticTest && !claimAutomatic()) return;
    if (!automaticTest) claimAutomatic();
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(45000)]);
    request.current = controller; setBusy(true); onTesting(true); setSuccess(''); setError(''); clearRecoveredOutcome();
    let phase: 'status' | 'preview' | 'execute' | 'check' = 'status';
    async function checkConnection() {
      const check = await transport.geminiConnectionCheck!(slot, signal);
      if (controller.signal.aborted) return;
      if (!geminiConnectionCheckMatches(check, inventory, slot, catalog!)) {
        setError('Saved connection changed. Test the current configuration.');
        return;
      }
      const next = geminiConnectionCheckOutcome(check);
      if (next.succeeded) setSuccess(next.message);
      else setError(next.message);
    }
    try {
      // A diagnostic belongs to the exact payer and PMT, not just its role.
      // Hash the noncredential configuration before using it as a journal key.
      const funding = modelTestFunding(inventory, slot);
      const routine = funding === 'google_project' && (!automaticTest || automaticDiscovery);
      const diagnosticScope = await diagnosticScopeFor(inventory, slot, catalog, routine);
      signal.throwIfAborted();
      // A prior possible physical send for this configuration is reconciled, never repeated.
      let result;
      try {
        result = await transport.modelTestStatus(slot, signal, inventory.revision, catalog.revision, funding, diagnosticScope, automaticTest && !routine, !automaticTest);
      } catch (cause) {
        if (!automaticTest || routine || funding !== 'google_project' || !transport.geminiConnectionCheck || signal.aborted) throw cause;
        phase = 'check';
        await checkConnection();
        return;
      }
      const recovered = result !== null;
      if (!result) {
        phase = 'preview';
        let preview;
        try {
          preview = await transport.modelTestPreview(slot, signal, inventory.revision, catalog.revision, diagnosticScope, routine);
        } catch (cause) {
          if (!automaticTest || routine || funding !== 'google_project' || !transport.geminiConnectionCheck || signal.aborted) throw cause;
          phase = 'check';
          await checkConnection();
          return;
        }
        if (!modelTestPreviewMatches(preview, inventory, slot, catalog)) {
          if (!controller.signal.aborted) setError('Saved model settings changed. Reopen the dialog and test the current model.');
          return;
        }
        if (preview.transport === 'gemini' && preview.routine !== true && (!modelTestCanExecute(preview) || preview.one_shot === true)
          && transport.geminiConnectionCheck) {
          phase = 'check';
          await checkConnection();
          return;
        }
        if (!modelTestCanExecute(preview) || preview.one_shot === true || (automaticTest && !routine && preview.transport === 'gemini' && preview.routine === true)) {
          if ((!automaticTest || routine) && !controller.signal.aborted) setError(modelTestBlockedMessage(preview));
          return;
        }
        signal.throwIfAborted();
        phase = 'execute';
        // Explicit selection authorizes only an ordinary bounded diagnostic.
        try {
          result = await transport.modelTestExecute(preview, signal, diagnosticScope);
        } catch (cause) {
          if (preview.transport !== 'gemini' || !preview.routine || signal.aborted) throw cause;
          // A lost POST response is not a reason to send another generation.
          // Recover the original receipt in this same interaction when possible.
          result = await transport.modelTestStatus(slot, signal, inventory.revision,
            catalog.revision, funding, diagnosticScope, false);
          if (!result) throw cause;
        }
      }
      if (!controller.signal.aborted) {
        if (routine && modelTestRejected(result)) {
          await onRecoverGemini();
          return;
        }
        const next = modelTestOutcome(result);
        if (next.succeeded) setSuccess(recovered ? 'Succeeded (original test)' : 'Succeeded');
        else setError(next.message);
      }
    } catch (cause) {
      if (!controller.signal.aborted && (!automaticTest || automaticDiscovery || phase === 'execute')) {
        setError(modelTestRequestFailure(cause) ?? (phase === 'check'
          ? 'Google project access could not be verified.' : phase === 'preview'
          ? 'Model test unavailable for this saved provider. No model request was sent.'
          : phase === 'execute'
            ? 'The model test timed out or its outcome is unknown. Click Test model to check the original result; no request will be resent.'
            : 'The original model test outcome is unknown or unavailable. No new test was sent.'));
      }
    } finally {
      if (request.current === controller) { request.current = null; setBusy(false); onTesting(false); }
    }
  }
  // Wait for the final committed pair, not intermediate dropdown changes.
  useEffect(() => {
    if (!automatic || disabled) return;
    const timer = window.setTimeout(() => void test(true), 750);
    return () => window.clearTimeout(timer);
  }, [automatic, disabled, catalog]);
  const gemini = inventory.connections.some(connection => connection.connection_id === setupConnectionId(inventory, slot)
    && connection.provider === 'gemini');
  const testHelp = gemini
    ? 'Checks generation through SIGMA’s inference pipeline. If the selected model is unavailable, SIGMA tries compatible alternatives in the same project using ordinary billing and budget controls.'
    : modelTestFunding(inventory, slot) === 'sponsored'
      ? 'Checks the original test result first. For Sponsored ChatGPT plan access, one short request uses the designated Sponsored account’s ordinary subscription allowance. No API key or billing fallback is used.'
      : modelTestFunding(inventory, slot) === 'personal'
      ? 'Checks the original test result first. If authorized, sends one short real request using the saved Personal account’s ordinary subscription allowance. No verified hard output or dollar limit is established. An attempted request is never automatically retried.'
      : 'Checks the original test result first. If authorized, sends a short real request to the saved model to verify it responds. Provider usage charges may apply; ordinary tests are limited to $0.01. An attempted request is never automatically retried.';
  return <div className="model-provider-verification">
    <div className="model-provider-verification-action" ref={actionRow}>
      <button type="button" className="text-view-link" data-tooltip={testHelp} aria-busy={busy}
        disabled={disabled || busy || !catalog
          || !transport.modelTestPreview || !transport.modelTestExecute || !transport.modelTestStatus}
        onClick={() => void test()}>Test model</button>
      {(success || recoveredOutcome?.succeeded) && <p className="settings-hint" role="status">{success || recoveredOutcome?.message}</p>}
    </div>
    <div ref={outcome}>
      {(error || (recoveredOutcome && !recoveredOutcome.succeeded)) && <ProviderErrorToast message={error || recoveredOutcome!.message} dismiss={() => {setError(''); clearRecoveredOutcome();}}/>}
    </div>
  </div>;
}

/** Write-only input: never keep a key in a React state, receipt or cache. */
function DirectApiKeyFields({ disabled, status, failed, retry, configure }: {
  disabled: boolean; status: ApiKeyStatus | null; failed: boolean; retry: () => void;
  configure: (key: string | null, keyRevision: string) => Promise<boolean>;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [remove, setRemove] = useState(false);
  useEffect(() => {
    setRemove(false);
    if (input.current) input.current.value = '';
  }, [status]);
  async function save(removing = false) {
    if (disabled || !status) return;
    const key = removing ? null : input.current?.value.trim() ?? '';
    if (key === '') return;
    if (input.current) input.current.value = '';
    setRemove(false);
    await configure(key, status.revision);
  }
  return <div className="model-provider-key-fields">
    {!status && <p className="settings-hint" role="status">{failed ? 'Key status unavailable.' : 'Checking key configuration…'}</p>}
    {failed && <button type="button" className="text-view-link" disabled={disabled} onClick={retry}>Retry</button>}
    <div className="model-provider-inline">
      <input ref={input} type="password" placeholder={status?.configured ? "•".repeat(status.key_length ?? 0) : ""} aria-label="API key" data-tooltip="OpenAI API charges are billed separately to your API account. A saved key is shared by both slots; replacing or removing it affects both." autoComplete="off" spellCheck={false} maxLength={1024} disabled={disabled || !status}/>
      <button type="button" className="text-view-link" disabled={disabled || !status} onClick={() => void save()}>Save</button>
      {status?.configured && <button type="button" className="text-view-link" disabled={disabled} onClick={() => setRemove(true)}>Remove key</button>}
    </div>
    {remove && <div role="group" aria-label="Confirm API key removal">
      <p>Remove this key? Any Primary or Secondary using it will be unavailable until you restore a key or choose another connection.</p>
      <div className="project-model-confirm-actions"><button type="button" disabled={disabled} onClick={() => void save(true)}>Confirm</button><button type="button" onClick={() => setRemove(false)}>Cancel</button></div>
    </div>}
  </div>;
}

/** One visible hierarchy step, with native accessible radio navigation. */
function ProviderStep({label, children}: {label: string; children: ReactNode}) {
  return <div className="model-provider-step" data-provider-step={label}>
    <span className="model-provider-step-label">{label}</span>
    <div className="model-provider-step-controls">{children}</div>
  </div>;
}
function ProviderRadios({name, label, value, options, disabled, onChange}: {
  name: string; label: string; value: string; options: {value: string; label: string}[];
  disabled: boolean; onChange: (value: string) => void;
}) {
  return <div className="model-provider-radios" role="radiogroup" aria-label={label}>
    {options.map(option => {
      const id = name + '-' + option.value;
      return <label key={option.value} htmlFor={id}><input type="radio" id={id} name={name} value={option.value}
        checked={value === option.value} disabled={disabled} onChange={() => onChange(option.value)}/><span>{option.label}</span></label>;
    })}
  </div>;
}

export function ModelProviderDialog({ inventory: currentInventory, transport, runMutation, onClose, refresh, sponsorAllowance, signedIn = true, stale = false, allowGemini = true, initialSlot = 'primary' }: {
  inventory: Inventory; transport: ProviderUiTransport; runMutation: (action: (signal: AbortSignal) => Promise<unknown>) => Promise<void>;
  onClose: () => void; refresh?: () => Promise<void>; sponsorAllowance?: string; signedIn?: boolean; stale?: boolean; allowGemini?: boolean; initialSlot?: PMTSlot;
}) {
  const heading = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  // Freeze the revision and committed snapshot at open. A background read
  // must not authorize an old draft against a newer competing selection.
  const [inventory, setInventory] = useState(currentInventory);
  const inventoryRef = useRef(currentInventory);
  const mounted = useRef(true);
  const automaticAttempt = useRef('');
  const defaultAttempts = useRef(new Set<string>());
  const pendingModelTest = useRef<{ slot: PMTSlot; revision: string; discover?: boolean } | null>(null);
  const [slot, setSlot] = useState<PMTSlot>(initialSlot);
  const dual = !!inventory.secondary && !!transport.swap;
  const master = inventory.model_selection_enabled !== false && inventory.mode !== 'browse';
  const initial = dialogInitialConnection(inventory, slot);
  const requested = slot === 'secondary' ? inventory.secondary?.requested_connection_id : inventory.requested_connection_id;
  const [catalogs, setCatalogs] = useState<Partial<Record<PMTSlot, {catalog: Catalog; keyRevision?: string | null; selectionRevision?: string}>>>({});
  const [catalogErrors, setCatalogErrors] = useState<Partial<Record<PMTSlot, string>>>({});
  const catalogError = catalogErrors[slot] ?? '';
  const [statusReady, setStatusReady] = useState(false);
  const [opened, setOpened] = useState(false);
  const [catalogErrorDismissed, setCatalogErrorDismissed] = useState(false);
  const [catalogReload, setCatalogReload] = useState(0);
  const [enabled, setEnabled] = useState(signedIn && inventory.model_selection_enabled !== false && inventory.mode !== 'browse' && !!initial);
  const [kind, setKind] = useState<ProviderKind>(initial?.provider ?? 'chatgpt');
  const [method, setMethod] = useState<ConnectionMethod>(connectionMethod(initial));
  const [methodChosen, setMethodChosen] = useState(!!initial);
  const [methodSwitching, setMethodSwitching] = useState(false);
  const [testing, setTesting] = useState(false);
  const [recoveringGemini, setRecoveringGemini] = useState(false);
  const [recoveryOutcome, setRecoveryOutcome] = useState<{slot: PMTSlot; connectionId: string; revision: string; succeeded: boolean; message: string} | null>(null);

  const [pendingPro, setPendingPro] = useState<boolean | undefined>();
  const methodSwitch = useRef(false);
  const rememberedEfforts = useRef(new Map<string, string>());
  const catalogFence = useRef(0);
  function invalidateHierarchyCatalog() {
    catalogFence.current += 1;
    setCatalogs({}); setCatalogErrors({}); setCatalogErrorDismissed(false);
    setCatalogReload(value => value + 1);
  }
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
  const [statusRefreshing, setStatusRefreshing] = useState(false);
  const [handoff, setHandoff] = useState('');
  const [changing, setChanging] = useState(false);
  const [reconnectAvailable, setReconnectAvailable] = useState(false);
  const attempt = useRef<StagedAttempt | null>(null);
  const personalSupported = inventory.personal_staging_available === true && currentInventory.personal_staging_available === true
    && !!transport.beginPersonal && !!transport.waitPersonal && !!transport.cancelPersonal && !!transport.commitPersonal;
  function cancelAttempt(pending: StagedAttempt) {
    return cancelStagedAttempt(transport, pending);
  }
  const flow = useRef<AbortController | null>(null);
  const verification = useRef<AbortController | null>(null);
  const chooser = useRef<Window | null>(null);
  const committing = useRef(false);
  const cancelling = useRef(false);
  const completed = useRef(false);
  const directKeySupported = inventory.api_key_configuration_available === true && currentInventory.api_key_configuration_available === true
    && !!transport.apiKeyStatus && !!transport.configureApiKey;
  const methodReady = kind !== 'chatgpt' || !directKeySupported || methodChosen;
  const keyStatusNeeded = signedIn && enabled && kind === 'chatgpt' && methodReady && method === 'api_key' && directKeySupported;
  const [keyStatusResult, setKeyStatusResult] = useState<{ revision: string | null | undefined; status: ApiKeyStatus | null } | null>(null);
  const [keyStatusReload, setKeyStatusReload] = useState(0);
  const prefetchedKeyStatus = useRef<typeof keyStatusResult>(null);
  const keyStatusCurrent = keyStatusNeeded && keyStatusResult?.revision === inventory.api_key_revision && keyStatusResult !== null;
  useEffect(() => {
    // A radio change already read the key status before revealing the row.
    // Do not erase that snapshot and initiate a second visual transition.
    if (keyStatusNeeded && prefetchedKeyStatus.current?.revision === inventory.api_key_revision
      && prefetchedKeyStatus.current !== null) {
      prefetchedKeyStatus.current = null;
      return;
    }
    prefetchedKeyStatus.current = null;
    if (!keyStatusNeeded || !transport.apiKeyStatus) return;
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
    void transport.apiKeyStatus(signal).then(status => {
      if (!controller.signal.aborted) setKeyStatusResult({revision: inventory.api_key_revision, status});
    }).catch(() => {
      if (!controller.signal.aborted) setKeyStatusResult({revision: inventory.api_key_revision, status: null});
    });
    return () => controller.abort();
  }, [keyStatusNeeded, inventory.api_key_revision, keyStatusReload, transport]);
  const existing = methodReady ? connectionForMethod(inventory, kind, method, slot) : undefined;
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
    setCatalogErrors({}); setCatalogErrorDismissed(false);
    if (!signedIn || !master || stale || !currentRevision) return;
    const controller = new AbortController();
    const generation = catalogFence.current;
    for (const [target, identifier, keyRevision] of [['primary', primaryId, primaryKeyRevision], ['secondary', secondaryId, secondaryKeyRevision]] as const) {
      if (!identifier || (target === 'secondary' && !dual)) continue;
      const cached = catalogs[target];
      // A destination read completed by the write belongs to this exact
      // snapshot. Do not immediately restart the same read and transition.
      if (cached?.catalog.connection_id === identifier && cached.keyRevision === keyRevision
        && cached.selectionRevision === inventory.revision && !catalogErrors[target]) continue;
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
      void transport.catalog(identifier, signal, target).then(next => {
        if (next.connection_id !== identifier) throw new Error('Unexpected catalog connection');
        if (!controller.signal.aborted && generation === catalogFence.current) setCatalogs(old => ({ ...old, [target]: {catalog: next, keyRevision, selectionRevision: inventory.revision} }));
      }).catch(() => {
        if (!controller.signal.aborted && generation === catalogFence.current) {
          setCatalogErrors(old => ({ ...old, [target]: 'Model catalog unavailable.' }));
          setCatalogErrorDismissed(false);
        }
      });
    }
    return () => controller.abort();
  }, [dual, signedIn, master, stale, currentRevision, primaryId, secondaryId, inventory.revision, primaryKeyRevision, secondaryKeyRevision, transport, catalogReload]);
  const catalog = catalogs[slot];
  const savedConnectionId = slot === 'primary' ? primaryId : secondaryId;
  const committedDraft = !!savedConnectionId && existing?.connection_id === savedConnectionId;
  const accountConnected = kind === 'chatgpt' && method === 'account' && committedDraft && existing?.availability === 'available' && master;
  const selectedKeyRevision = slot === 'primary' ? primaryKeyRevision : secondaryKeyRevision;
  const activeCatalog = enabled && methodReady && !changing && !catalogError && (currentRevision || busy || methodSwitching) && committedDraft && catalog?.catalog.connection_id === savedConnectionId
    && catalog.keyRevision === selectedKeyRevision ? catalog.catalog : undefined;
  const currentModel = activeCatalog?.models.find(model => model.id === activeCatalog.selected_model_id);
  const savedMode = activeCatalog?.selected_mode_id;
  const modeChoices = availableModes(currentModel);
  const displayMode = savedMode ?? (modeChoices.some(mode => mode.id === 'standard') ? 'standard' : undefined);
  const proControl = kind === 'chatgpt' || kind === 'chatgpt_sponsored';
  const proPreference = activeCatalog?.prefer_pro ?? (savedMode === 'pro' ? true : undefined);
  const modelChoices = activeCatalog ? eligibleModels(activeCatalog).filter(model => activeCatalog.prefer_pro !== undefined || (proControl && proPreference === true) || modeCompatible(model, savedMode)) : [];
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
  async function applySelection(action: (revision: string, signal: AbortSignal) => Promise<Inventory>, verify = false, publish?: (next: Inventory) => void, afterRead?: () => void, discover = false) {
    if (!mounted.current || committing.current || !writable) return false;
    committing.current = true; setBusy(true); setError('');
    let deferred: Inventory | undefined;
    let destination: typeof catalog;
    try {
      await runMutation(async signal => {
        const next = await action(inventoryRef.current.revision, signal);
        pendingModelTest.current = verify ? {slot, revision: next.revision, discover} : null;
        inventoryRef.current = next;
        deferred = next;
        // Keep the previous complete snapshot visible until the destination
        // catalog is ready. A committed write is not undone by a read failure.
        if (!publish) {
          const id = slot === 'primary' ? next.effective_connection_id : next.secondary?.effective_connection_id;
          if (id) {
            try {
              const loaded = await transport.catalog(id, AbortSignal.any([signal, AbortSignal.timeout(15000)]), slot);
              if (loaded.connection_id === id) {
                const keyRevision = next.connections.some(c => c.connection_id === id && c.connection_method === 'api_key') ? next.api_key_revision : undefined;
                destination = {catalog: loaded, keyRevision, selectionRevision: next.revision};
              }
            } catch { /* background catalog retry remains available */ }
          }
        }
      });
      if (deferred && mounted.current) {
        catalogFence.current += 1;
        setInventory(deferred);
        if (destination) setCatalogs(old => ({ ...old, [slot]: destination }));
        publish?.(deferred);
        afterRead?.();
      }
      return true;
    } catch (cause) {
      if (deferred && mounted.current) setInventory(deferred);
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
    pendingModelTest.current = null;
    // Publish the new provider draft only after cancellation or the confirmed
    // selection readback, while retaining the previous complete view.
    const reveal = () => {
      automaticAttempt.current = '';
      completed.current = false;
      setKind(next); setEnabled(active);
      if (next !== kind || !active) {setMethod('account'); setMethodChosen(false);}
      setStagedModels([]); setStagedModel(''); setStagedThinking('');
      setDiscovery(null); setPersonal(null); setChanging(false);
      setManual(false); setProject(''); setVerified(''); setChecking(false);
      setAuthorizing(false); setHandoff(''); setError('');
    };
    flow.current?.abort(); verification.current?.abort();
    cancelling.current = true; setBusy(true);
    try {
      await discard();
      if (!mounted.current) return;
      const saved = inventoryRef.current;
      // When both methods exist, entering ChatGPT is only a draft. The
      // explicit method action below chooses the exact connection/payer.
      const chosen = next === 'chatgpt' && directKeySupported ? undefined
        : connectionForMethod(saved, next, 'account', slot);
      if (!active) {
        await applySelection((rev, signal) => transport.select(null, rev, signal, slot === 'secondary', slot), false, undefined, reveal);
      } else if (chosen?.availability === 'available') {
        await applySelection((rev, signal) => transport.select(chosen.connection_id, rev, signal, true, slot), true, undefined, reveal);
      } else reveal();
    } catch { setChanging(!!attempt.current); setError('Provider selection could not be updated. Retry the provider choice.'); }
    finally { cancelling.current = false; setBusy(false); }
  }
  async function beginAccount() {
    const adapter = accountAdapterFor(kind, transport);
    if (!adapter?.available({personalSupported, allowGemini, method, methodReady})) return;
    if (committing.current || cancelling.current || authorizing || busy || !writable) return;
    pendingModelTest.current = null;
    flow.current?.abort(); verification.current?.abort(); closeChooser();
    try { chooser.current = window.open('about:blank', '_blank'); if (chooser.current) chooser.current.opener = null; }
    catch { chooser.current = null; }
    const controller = new AbortController(); flow.current = controller;
    invalidateHierarchyCatalog();
    setStagedModels([]); setStagedModel(''); setStagedThinking('');
    setChanging(true); setAuthorizing(true); setDiscovery(null); setPersonal(null); setProject(''); setVerified(''); setChecking(false); setError(''); setHandoff('');
    try {
      // Authorization is staged. Do not change the effective payer until
      // the verified account/project commit succeeds.
      if (controller.signal.aborted) return;
      completed.current = false; automaticAttempt.current = '';
      const previous = attempt.current;
      if (previous) { await cancelAttempt(previous); if (attempt.current === previous) attempt.current = null; }
      if (controller.signal.aborted) return;
      const provider = kind;
      const result = await adapter.begin(controller.signal);
      const started: StagedAttempt = { id: result.attempt_id, kind: result.resumed ? 'pending' : 'attempt', provider };
      if (controller.signal.aborted) { await cancelAttempt(started); return; }
      attempt.current = started;
      const url = adapter.handoff(result, window.location.origin, windowAuthUrl);
      if (!url && !result.resumed) throw new Error('Unsafe authorization URL');
      if (url && chooser.current && !chooser.current.closed) chooser.current.location.replace(url);
      else if (url) setHandoff(url);
      const onPending = (id: string) => {
        if (!controller.signal.aborted) attempt.current = { id, kind: 'pending', provider };
      };
      const next = await adapter.wait(result, controller.signal, onPending);
      if (controller.signal.aborted) return;
      attempt.current = { id: next.value.pending_id, kind: 'pending', provider };
      if (next.stage === 'account') setPersonal(next.value);
      else {
        setDiscovery(next.value); setManual(false);
        setProject(preselectedProject(next.value)); setError(projectDiscoveryIssue(next.value) ?? '');
      }
      closeChooser(); setHandoff('');
    } catch (cause) {
      if (!controller.signal.aborted) { closeChooser(); setHandoff(''); setError(adapter.failure(cause, {personal: personalAuthorizationFailure, project: error => geminiMessage(error, 'Google authorization or project discovery failed. Select Connect to retry.')})); }
    } finally { if (!controller.signal.aborted) setAuthorizing(false); }
  }
  useEffect(() => {
    verification.current?.abort();
    setVerified(''); setChecking(false); setStagedModels([]); setStagedModel(''); setStagedThinking('');
    const verificationAdapter = accountAdapterFor(kind, transport)?.projectVerification;
    if (!enabled || !verificationAdapter || !discovery || !canConfirmProject(discovery, project, manual)) return;
    const controller = new AbortController(); verification.current = controller;
    setChecking(true); setError('');
    const timer = window.setTimeout(() => {
      void verificationAdapter.verify(discovery.pending_id, project, controller.signal).then(async ok => {
        if (ok && verificationAdapter.catalog) {
          const models = await verificationAdapter.catalog(discovery.pending_id, project, controller.signal);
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
    verification.current?.abort(); setVerified(''); setChecking(false); setStagedModels([]); setStagedModel(''); setStagedThinking(''); setProject(value);
  }
  // A validated staged account/project is the live selection. Each pending
  // identity/project pair gets at most one automatic write; uncertain outcomes
  // remain locked until the transport's receipt reconciliation.
  useEffect(() => {
    if (!writable || !enabled || busy || authorizing || checking || cancelling.current || committing.current) return;
    const adapter = accountAdapterFor(kind, transport);
    if (!adapter?.available({personalSupported, allowGemini, method, methodReady})) return;
    const prepared = adapter.prepare({changing, personal, discovery, verified, project, stagedModels, stagedModel, stagedThinking});
    if (!prepared || automaticAttempt.current === prepared.key) return;
    automaticAttempt.current = prepared.key;
    void (async () => {
      await applySelection((rev, signal) => prepared.apply(rev, signal, slot), true, undefined, () => {
        completed.current = true; attempt.current = null;
        setChanging(false); setPersonal(null); setDiscovery(null); setVerified(''); setChecking(false);
        setReconnectAvailable(false);
      }, kind === 'gemini');
    })();
  }, [writable, enabled, busy, authorizing, checking, kind, method, methodReady, changing, personal, personalSupported, allowGemini, discovery, verified, project, transport, slot, stagedModels, stagedModel, stagedThinking]);
  const locked = busy || methodSwitching || unresolved || !currentRevision || stale;
  const switchBlocked = locked || authorizing || checking || changing || !!attempt.current;
  // An empty, settled discovery is not an active authorization transition.
  // A tab change may explicitly cancel that unused grant before proceeding.
  const emptyDiscovery = kind === 'gemini' && !!discovery && !discovery.projects.length && !manual;
  const slotSwitchBlocked = switchBlocked && !(emptyDiscovery && !locked && !authorizing && !checking);
  const swapAllowed = enabled && methodReady && committedDraft && !switchBlocked && !catalogError;
  async function abandonAuthorization() {
    if (committing.current || cancelling.current || !writable) return false;
    cancelling.current = true; setBusy(true);
    flow.current?.abort(); verification.current?.abort(); closeChooser();
    invalidateHierarchyCatalog(); automaticAttempt.current = '';
    setPersonal(null); setDiscovery(null); setProject(''); setVerified('');
    setStagedModels([]); setStagedModel(''); setStagedThinking('');
    setHandoff(''); setAuthorizing(false); setChecking(false); setError('');
    try { await discard(); if (mounted.current) setChanging(false); return mounted.current; }
    catch { if (mounted.current) setError('Authorization could not be cancelled. Retry the connection choice.'); return false; }
    finally { cancelling.current = false; if (mounted.current) setBusy(false); }
  }
  function showSlot(next: PMTSlot, saved = inventoryRef.current) {
    const connection = dialogInitialConnection(saved, next);
    setStatusReady(!!catalogs[next] || !connection);
    setSlot(next); setKind(connection?.provider ?? 'chatgpt'); setMethod(connectionMethod(connection)); setMethodChosen(!!connection); setEnabled(!!connection);
    setStagedModels([]); setStagedModel(''); setStagedThinking('');
    setDiscovery(null); setPersonal(null); setManual(false); setProject(''); setVerified('');
    setChanging(false); setHandoff(''); setError(''); automaticAttempt.current = '';
  }
  function switchSlot(next: PMTSlot) {
    if (slotSwitchBlocked || next === slot || (next === 'secondary' && !master)) return;
    pendingModelTest.current = null;
    if (emptyDiscovery) {
      void (async () => { if (await abandonAuthorization()) showSlot(next); })();
    } else showSlot(next);
  }
  const swapReady = !!primaryId && !!secondaryId
    && inventory.connections.some(connection => connection.connection_id === primaryId && connection.availability === 'available')
    && inventory.connections.some(connection => connection.connection_id === secondaryId && connection.availability === 'available');
  async function chooseMethod(next: ConnectionMethod) {
    if (!writable || locked || methodSwitch.current || committing.current || cancelling.current || next === method && methodChosen) return;
    pendingModelTest.current = null;
    // Abandon the previous pending grant before exposing a different method.
    if (changing || attempt.current) {
      if (!await abandonAuthorization()) return;
    }
    flow.current?.abort(); verification.current?.abort();
    function reveal() {
      invalidateHierarchyCatalog();
      setPersonal(null); setDiscovery(null); setVerified(''); setProject('');
      setStagedModels([]); setStagedModel(''); setStagedThinking('');
      setError(''); setHandoff('');
      setMethodChosen(true); setMethod(next);
      setAuthorizing(false); setChecking(false);
    }
    // Keep the outgoing snapshot mounted but locked until the destination
    // method has its initial readback. Publish the radio, action and catalog
    // together; never show a transient Connect button for a verified account.
    methodSwitch.current = true;
    setMethodSwitching(true);
    try {
      const saved = inventoryRef.current;
      if (next === 'api_key' && directKeySupported && transport.apiKeyStatus) {
        const controller = new AbortController(); flow.current = controller;
        let status: ApiKeyStatus | null = null;
        try { status = await transport.apiKeyStatus(AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])); }
        catch { /* publish a retryable key-status error, not a fabricated status */ }
        if (!mounted.current || controller.signal.aborted) return;
        if (saved.revision !== inventoryRef.current.revision) return;
        const snapshot = {revision: saved.api_key_revision, status};
        prefetchedKeyStatus.current = snapshot;
        setKeyStatusResult(snapshot);
        reveal();
      } else if (next === 'account') {
        const chosen = connectionForMethod(saved, 'chatgpt', next, slot);
        const effective = slot === 'primary' ? saved.effective_connection_id : saved.secondary?.effective_connection_id;
        if (chosen?.availability === 'available' && (chosen.connection_id !== effective || saved.model_selection_enabled === false || saved.mode === 'browse')) {
          let destination: Catalog | undefined;
          await applySelection(async (rev, signal) => {
            const confirmed = await transport.select(chosen.connection_id, rev, signal, true, slot);
            const id = slot === 'primary' ? confirmed.effective_connection_id : confirmed.secondary?.effective_connection_id;
            if (id === chosen.connection_id) {
              try {
                const result = await transport.catalog(id, AbortSignal.any([signal, AbortSignal.timeout(15000)]), slot);
                if (result.connection_id === id) destination = result;
              } catch { /* the selection is committed; its catalog read is retryable */ }
            }
            return confirmed;
          }, true, confirmed => {
            reveal();
            if (destination) setCatalogs({[slot]: {catalog: destination, selectionRevision: confirmed.revision}});
          });
        } else if (chosen?.availability === 'available' && chosen.connection_id === effective) {
          // Returning from an uncommitted API-key draft still needs the
          // current account catalog, even though no selection write is needed.
          const cached = catalogs[slot];
          let destination = cached?.selectionRevision === saved.revision && cached.catalog.connection_id === effective
            ? cached.catalog : undefined;
          if (!destination) {
            const controller = new AbortController(); flow.current = controller;
            try {
              const loaded = await transport.catalog(chosen.connection_id, AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]), slot);
              if (loaded.connection_id === chosen.connection_id) destination = loaded;
            } catch { /* normal catalog error/retry path */ }
            if (!mounted.current || controller.signal.aborted || saved.revision !== inventoryRef.current.revision) return;
          }
          reveal();
          if (destination) setCatalogs({[slot]: {catalog: destination, selectionRevision: saved.revision}});
        } else reveal();
      } else reveal();
    } finally {
      methodSwitch.current = false;
      if (mounted.current) setMethodSwitching(false);
    }
  }
  async function configureKey(key: string | null, keyRevision: string) {
    if (!directKeySupported || !transport.configureApiKey || !writable || switchBlocked) return false;
    // One global credential CAS uses the inventory (Primary) revision, not
    // a slot preference revision. Do not send or journal another write on error.
    let status: ApiKeyStatus | undefined;
    const ok = await applySelection(async (revision, signal) => {
      status = await transport.configureApiKey!(key, revision, keyRevision, signal);
      return transport.inventory(signal);
    }, false, undefined, () => {
      if (status) {
        const snapshot = {revision: inventoryRef.current.api_key_revision, status};
        prefetchedKeyStatus.current = snapshot;
        setKeyStatusResult(snapshot);
      }
    });
    return ok;
  }
  async function useMethodConnection() {
    // API-key activation remains explicit and separate from shared key storage.
    if (method !== 'api_key' || !directKeySupported || !existing || existing.availability !== 'available' || !writable || switchBlocked) return;
    if (existing.connection_id === savedConnectionId) return;
    if (await applySelection((rev, signal) => transport.select(existing.connection_id, rev, signal, true, slot), true)) {
      setCatalogReload(value => value + 1);
    }
  }
  async function swapSlots() {
    if (!writable || !swapAllowed || !transport.swap || !primaryId || !secondaryId || !swapReady) return;
    await applySelection(async (revision, signal) => {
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
    }, false, undefined, () => { showSlot(slot); setStatusReady(true); });
  }
  async function savePair(model: Model, thinking: string, preferPro: boolean | undefined = proControl ? proPreference : undefined) {
    const mode = preferPro === undefined ? savedMode : undefined;
    if (!writable || locked || changing || authorizing || !!catalogError || !committedDraft || !activeCatalog || !savedConnectionId
      || !eligibleModels(activeCatalog).includes(model) || !model.efforts.some(e => e.id === thinking)
      || !modeCompatible(model, mode)) return;
    const pairChanged = activeCatalog.selected_model_id !== model.id || activeCatalog.selected_thinking_id !== thinking;
    if (!pairChanged && activeCatalog.prefer_pro === preferPro) return;
    const effectiveModeChanged = preferPro !== undefined && preferredMode(model, preferPro) !== (savedMode ?? 'standard');

    let committedCatalog: Catalog | null = null;
    await applySelection(async (revision, signal) => {
      const next = await transport.saveModel(savedConnectionId, activeCatalog.revision, model.id, thinking, signal, slot, revision,
        preferPro === undefined ? modeForSave(model, mode) : undefined, preferPro);
      if (next.connection_id !== savedConnectionId) throw new Error('Unexpected catalog connection');
      committedCatalog = next;
      return transport.inventory(signal);
    }, pairChanged || effectiveModeChanged, confirmed => {
      if (committedCatalog) setCatalogs(old => ({ ...old, [slot]: {catalog: committedCatalog!, keyRevision: selectedKeyRevision, selectionRevision: confirmed.revision} }));
    });
  }
  // Recovery is a single UI mutation while each candidate gets its own
  // server-authorized diagnostic and receipt. Do not expose intermediate catalogs.
  async function recoverGemini() {
    if (!activeCatalog || !savedConnectionId || kind !== 'gemini' || !transport.modelTestPreview
      || !transport.modelTestExecute || !transport.modelTestStatus) return;
    const original = activeCatalog;
    const connectionId = savedConnectionId;
    let current = original;
    let snapshot = inventory;
    let outcome: {succeeded: boolean; message: string} = {succeeded: false, message: 'No compatible Gemini model could generate a response in this project.'};
    setRecoveringGemini(true);
    const applied = await applySelection(async (revision, signal) => {
      if (revision !== snapshot.revision) throw new Error('Selection changed');
      // Every write is fenced to the current saved selection and preference.
      async function selectCandidate(model: string, thinking: string) {
        signal.throwIfAborted();
        const next = await transport.saveModel(connectionId, current.revision, model, thinking, signal, slot, snapshot.revision,
          modeForSave(current.models.find(m => m.id === model)!, current.selected_mode_id));
        const observed = await transport.inventory(signal);
        if (setupConnectionId(observed, slot) !== connectionId || modelTestFunding(observed, slot) !== 'google_project'
          || next.connection_id !== connectionId || next.selected_model_id !== model || next.selected_thinking_id !== thinking) throw new Error('Selection changed');
        current = next; snapshot = observed;
      }
      const result = await discoverGeminiModel(original, async (model, thinking) => {
        await selectCandidate(model.id, thinking);
        const scope = await diagnosticScopeFor(snapshot, slot, current, true);
        let result = await transport.modelTestStatus!(slot, signal, snapshot.revision, current.revision, 'google_project', scope);
        if (result) return result;
        const preview = await transport.modelTestPreview!(slot, signal, snapshot.revision, current.revision, scope, true);
        if (!modelTestPreviewMatches(preview, snapshot, slot, current) || preview.transport !== 'gemini' || !preview.routine || !modelTestCanExecute(preview) || preview.one_shot) {
          // A blocked preview did not dispatch. Stop rather than bypass admission.
          return {slot, status: 'not_dispatched', http_status: null, physical_receipt_verified: false, execution_available: false};
        }
        try { result = await transport.modelTestExecute!(preview, signal, scope); }
        catch (cause) {
          signal.throwIfAborted();
          result = await transport.modelTestStatus!(slot, signal, snapshot.revision, current.revision, 'google_project', scope);
          if (!result) throw cause;
        }
        return result;
      });
      if (result) {
        outcome = modelTestOutcome(result);
        if (outcome.succeeded) outcome.message = 'Succeeded — ' + (current.models.find(m => m.id === current.selected_model_id)?.label ?? current.selected_model_id) + ' verified.';
      }
      // Restore the original preference if all attempts were conclusively
      // rejected, or admission never sent a candidate request. Unknown
      // outcomes keep the exact candidate selected for receipt reconciliation.
      if ((!result || result.status === 'not_dispatched') && current.selected_model_id !== original.selected_model_id
        && original.selected_model_id && original.selected_thinking_id) {
        await selectCandidate(original.selected_model_id, original.selected_thinking_id);
      }
      return snapshot;
    }, false, confirmed => {
      setCatalogs(old => ({...old, [slot]: {catalog: current, keyRevision: selectedKeyRevision, selectionRevision: confirmed.revision}}));
      setRecoveryOutcome({slot, connectionId, revision: current.revision, ...outcome});
    });
    if (mounted.current) {
      setRecoveringGemini(false);
      if (!applied) setRecoveryOutcome(null);
    }
  }
  // Only the selected, available payer's freshly read catalog can initialize
  // missing preferences. The same CAS/receipt path as an explicit edit applies.
  const defaultPair = activeCatalog ? missingModelDefaults(activeCatalog) : null;
  useEffect(() => {
    if (!defaultPair || !activeCatalog || !savedConnectionId || !writable || switchBlocked
      || !enabled || !master || !committedDraft || existing?.availability !== 'available'
      || error || catalogError || catalog?.selectionRevision !== inventory.revision
      || committing.current || cancelling.current) return;
    const key = JSON.stringify([slot, savedConnectionId, selectedKeyRevision,
      activeCatalog.selected_model_id, activeCatalog.selected_thinking_id, savedMode]);
    if (defaultAttempts.current.has(key)) return;
    defaultAttempts.current.add(key);
    void savePair(defaultPair.model, defaultPair.thinking);
  }, [defaultPair, activeCatalog, savedConnectionId, writable, switchBlocked, enabled, master,
    committedDraft, existing, error, catalogError, catalog, inventory.revision, slot, selectedKeyRevision, savedMode]);
  // Initial opening and explicit slot changes reveal one complete snapshot.
  // Keep the mounted controls during edits, OAuth progress and background refreshes.
  const waitingForCatalog = signedIn && enabled && master && methodReady && committedDraft
    && currentRevision && !stale && !catalogError
    && (!activeCatalog || catalog?.selectionRevision !== inventory.revision);
  const waitingForDefaults = !!defaultPair && writable && !error && !catalogError
    && existing?.availability === 'available' && catalog?.selectionRevision === inventory.revision
    && (busy || !!activeCatalog && !defaultAttempts.current.has(JSON.stringify([slot, savedConnectionId, selectedKeyRevision,
      activeCatalog.selected_model_id, activeCatalog.selected_thinking_id, savedMode])));
  useEffect(() => {
    if (statusReady || waitingForCatalog || waitingForDefaults || busy || (keyStatusNeeded && !keyStatusCurrent)) return;
    setStatusReady(true);
    setOpened(true);
  }, [statusReady, waitingForCatalog, waitingForDefaults, busy, keyStatusNeeded, keyStatusCurrent]);
  const effortMemoryKey = (id: string) => JSON.stringify([slot, kind, method, savedConnectionId, selectedKeyRevision, id, savedMode]);
  function chooseModel(id: string) {
    const next = modelChoices.find(model => model.id === id);
    if (!next) return;
    if (currentModel && activeCatalog?.selected_thinking_id) rememberedEfforts.current.set(effortMemoryKey(currentModel.id), activeCatalog.selected_thinking_id);
    const remembered = rememberedEfforts.current.get(effortMemoryKey(next.id));
    const thinking = compatibleEffort(next, remembered ?? activeCatalog?.selected_thinking_id ?? null);
    if (!thinking) return;
    void savePair(next, thinking);
  }
  async function disconnectGemini(connection: Connection) {
    if (locked || changing || authorizing || checking) return;
    if (await applySelection((rev, signal) => transport.disconnectGemini(connection.connection_id, rev, signal))) {
      setReconnectAvailable(true); setDiscovery(null); setCatalogs({}); setCatalogReload(value => value + 1);
      setKind('gemini'); setEnabled(true);
    }
  }
  const automaticTestReady = pendingModelTest.current?.slot === slot
    && pendingModelTest.current.revision === inventory.revision
    && catalog?.selectionRevision === inventory.revision;
  function claimAutomaticTest() {
    if (pendingModelTest.current?.slot !== slot
      || pendingModelTest.current.revision !== inventory.revision) return false;
    pendingModelTest.current = null;
    return true;
  }
  const slotLabel = slot === 'primary' ? 'Primary' : 'Secondary';
  const fundingLabel = kind === 'chatgpt_sponsored' ? ''
    : kind === 'gemini' ? [existing?.account_label, existing?.project_id && 'Google Cloud project ' + existing.project_id].filter(Boolean).join(', ')
    : method === 'api_key' ? ' via API key' : existing?.account_label ? ' as ' + existing.account_label : ' via account sign-in';
  const thinkingLabel = currentModel?.efforts.find(effort => effort.id === activeCatalog?.selected_thinking_id)?.label;
  const allowanceSummary = kind === 'chatgpt_sponsored' && sponsorAllowance
    ? '; sponsored allowance: ' + sponsorAllowance.replace(/\.$/, '') : '';
  const completeSummary = slotLabel + ' uses ' + providerLabels[kind]
    + (kind === 'gemini' && fundingLabel ? ' (' + fundingLabel + ')' : fundingLabel)
    + ' with ' + (currentModel?.label ?? '') + ' at ' + (thinkingLabel ?? '') + ' thinking'
    + (displayMode ? ' in ' + (modeChoices.find(mode => mode.id === displayMode)?.label ?? (displayMode === 'standard' ? 'Standard' : 'Pro')) + ' mode' : '') + allowanceSummary + '.';
  const completeConnection = !!activeCatalog && catalogSelectionUsable(activeCatalog);
  const providerDescription = providerLabels[kind] + (kind === 'gemini' && fundingLabel ? ' (' + fundingLabel + ')' : fundingLabel);
  const connectionSummary = !signedIn ? 'Sign in to SIGMA to select a model provider.'
    : !enabled ? slot === 'secondary' ? inventory.secondary?.configured ? 'The saved Secondary connection is unavailable.' : 'Secondary is unconfigured; these roles use Primary.'
      : inventory.mode === 'browse' ? 'Model access is disabled.' : 'Choose a provider.'
    : authorizing ? kind === 'chatgpt' ? 'Authorizing account sign-in…' : 'Authorizing ' + providerLabels[kind] + ' account…'
    : recoveringGemini ? 'Finding a working Gemini model…'
    : busy || methodSwitching ? 'Updating model configuration…'
    : changing ? checking ? 'Verifying project access…'
      : busy ? 'Completing ' + providerLabels[kind] + ' connection…'
      : error || !discovery?.projects.length && !manual ? providerLabels[kind] + ' connection not completed.'
      : verified && stagedModels.length ? 'Choose a model and thinking level.'
      : 'Choose a project to continue.'
    : requested && !savedConnectionId ? 'The saved ' + slotLabel + ' connection is unavailable.'
    : !committedDraft || !methodReady ? slotLabel + ' is not connected to ' + providerLabels[kind] + '.'
    : (!currentRevision && !methodSwitching) || unresolved ? 'The saved connection needs to be refreshed.'
    : catalogError ? slotLabel + ' is connected to ' + providerDescription + ', but its model catalog is unavailable.'
    : testing ? 'Testing model…'
    : completeConnection ? completeSummary
    : error ? slotLabel + ' model selection could not be updated.'
    : busy || defaultPair ? 'Selecting the lowest available model and thinking for ' + providerDescription + '.'
    : !activeCatalog ? 'Checking available models for ' + providerDescription + '.'
    : slotLabel + ' is connected to ' + providerDescription + ', but no usable model selection is available.';
  return <dialog ref={dialog} className="project-settings-dialog model-provider-dialog" data-updating={busy || methodSwitching || checking || authorizing || testing} aria-labelledby={heading}
    onCancel={event => { event.preventDefault(); void dismiss(); }}>
    <div className="settings-header model-provider-heading">
      <div className="model-provider-title"><h2 id={heading}>Model provider</h2></div>
      <DialogDismissButton label="Close model provider" onClick={() => void dismiss()}/>
    </div>
    {opened && dual && <div className="settings-tabs" role="tablist" aria-label="Model configuration">
      <button type="button" role="tab" id={heading + '-primary'} aria-controls={heading + '-slot'} aria-selected={slot === 'primary'} disabled={slotSwitchBlocked}
        onClick={() => switchSlot('primary')} onKeyDown={event => { if (event.key === 'ArrowRight' && master && !slotSwitchBlocked) { event.preventDefault(); switchSlot('secondary'); document.getElementById(heading + '-secondary')?.focus(); } }}>Primary</button>
      <button type="button" role="tab" data-tooltip="Used for Skeptic, Supervisor and the second co-investigator in Brainstorm. If unconfigured, Primary is used." id={heading + '-secondary'} aria-controls={heading + '-slot'} aria-selected={slot === 'secondary'} disabled={!master || slotSwitchBlocked}
        onClick={() => switchSlot('secondary')} onKeyDown={event => { if (event.key === 'ArrowLeft' && !slotSwitchBlocked) { event.preventDefault(); switchSlot('primary'); document.getElementById(heading + '-primary')?.focus(); } }}>Secondary</button>
    </div>}
    <div className="settings-body model-provider-fields" aria-busy={busy || methodSwitching}  {...(dual ? {role: 'tabpanel', id: heading + '-slot', 'aria-labelledby': heading + '-' + slot} : {})}>
      {signedIn && stale && <p className="settings-hint" role="alert">
        Provider status could not be confirmed, so connection choices are temporarily disabled.{' '}
        {refresh && <button type="button" className="text-view-link" disabled={statusRefreshing}
          onClick={() => { setStatusRefreshing(true); void refresh().catch(() => undefined).finally(() => setStatusRefreshing(false)); }}>
          {statusRefreshing ? 'Checking provider status…' : 'Check provider status'}
        </button>}
        {' '}If the saved selection has changed, close and reopen this dialog.
      </p>}
      {!statusReady ? <p className="settings-hint" role="status">Getting connection status...</p> : <>
      <ProviderStep label="Provider"><SigmaSelect ariaLabel="Provider" className="sigma-select-compact"
        value={enabled ? kind : 'none'} options={providerChoices(allowGemini)}
        disabled={signedIn && locked} onChange={value => { const next = value === 'none' ? kind : value as ProviderKind; if (signedIn) void resetDraft(next, value !== 'none'); else { setKind(next); setEnabled(value !== 'none'); } }}/></ProviderStep>
      {!signedIn && <p className="settings-hint"><a className="text-view-link" href="/api/cloud-auth/login">Sign in with Google</a></p>}
      {signedIn && enabled && kind === 'chatgpt' && <ProviderStep label="Connection">
        <div className="model-provider-connection-stack">
          {directKeySupported && <ProviderRadios name={heading + '-method'} label="Connection method" value={methodChosen ? method : ''}
            options={[{value:'account', label:'Account sign-in'}, {value:'api_key', label:'API key'}]}
            disabled={!writable || locked || authorizing} onChange={value => void chooseMethod(value as ConnectionMethod)}/>}
          {methodReady && method === 'account' && <div className="model-provider-account-stack">
            {!personalSupported && !stale && <span className="settings-hint" role="status">ChatGPT account sign-in is unavailable in this SIGMA session. Check your SIGMA sign-in and provider configuration.</span>}
            {!authorizing && <button className="text-view-link" type="button" disabled={!personalSupported || locked} onClick={() => void beginAccount()}>{accountConnected ? 'Change account...' : 'Connect...'}</button>}
            {(authorizing || changing && !personal || handoff) && <div className="model-provider-inline model-provider-branch">
              {changing && !personal && <button className="text-view-link" type="button" disabled={!writable || locked} onClick={() => void abandonAuthorization()}>Cancel sign-in</button>}
              {handoff && <a className="text-view-link" href={handoff} target="_blank" rel="noreferrer">Open account chooser</a>}
            </div>}
          </div>}
          {methodReady && method === 'api_key' && (directKeySupported
            ? <DirectApiKeyFields disabled={!writable || switchBlocked}
                status={keyStatusCurrent ? keyStatusResult?.status ?? null : null} failed={keyStatusCurrent && !keyStatusResult?.status}
                retry={() => setKeyStatusReload(value => value + 1)} configure={configureKey}/>
            : <span className="settings-hint">API-key configuration unavailable.</span>)}
          {directKeySupported && method === 'api_key' && !authorizing && methodReady && existing?.availability === 'available' && existing.connection_id !== savedConnectionId &&
            <button type="button" className="text-view-link" disabled={!writable || switchBlocked} onClick={() => void useMethodConnection()}>Use API key</button>}
        </div>
      </ProviderStep>}
      {signedIn && enabled && !allowGemini && kind === 'gemini' && <p className="settings-hint">The saved provider is unavailable. Choose a supported provider.</p>}
      {signedIn && enabled && allowGemini && kind === 'gemini' && <>
        <ProviderStep label="Account">
          {(discovery?.account_label || (!changing && existing?.account_label)) && <span className="settings-hint">{discovery?.account_label ?? existing?.account_label}</span>}
          <button className="text-view-link" type="button" disabled={locked || authorizing} onClick={() => void beginAccount()}>{discovery || existing?.availability === 'available' ? 'Change account' : existing || reconnectAvailable ? 'Reconnect' : 'Connect'}</button>
          {handoff && <a className="text-view-link" href={handoff} target="_blank" rel="noreferrer">Open Google sign-in</a>}
        </ProviderStep>
        {discovery && (discovery.projects.length > 0 || discovery.manual_allowed) ? <ProviderStep label="Project"><div className="model-provider-project-stack">
          {!!discovery.projects.length && discovery.manual_allowed && <ProviderRadios name={heading + '-project'} label="Project method" value={manual ? 'manual' : 'select'}
            options={[{value:'select', label:'Select project'}, {value:'manual', label:'Enter manually'}]} disabled={locked}
            onChange={value => {setManual(value === 'manual'); updateProject('');}}/>}
          {!manual && discovery.projects.length > 0 && <SigmaSelect ariaLabel="Google Cloud project" className="sigma-select-compact" value={project}
            options={[{ value: '', label: 'Choose a project', disabled: true }, ...discovery.projects.map(p => ({ value: p.project_id, label: p.label + ' (' + p.project_id + ')' }))]}
            disabled={locked} onChange={updateProject}/>}
          {!manual && !discovery.projects.length && discovery.manual_allowed && <button type="button" className="text-view-link" disabled={locked}
            onClick={() => {setManual(true); setError('');}}>Enter project ID manually</button>}
          {manual && discovery.manual_allowed && <input aria-label="Google Cloud project ID" value={project} disabled={locked} onChange={event => updateProject(event.target.value.trim())}/>}
          {discovery.projects.length > 0 && discovery.discovery_status !== 'ready' && <span className="settings-hint" data-tooltip="Project discovery may be incomplete. Enter an authorized project ID manually if available.">Partial project list</span>}
        </div></ProviderStep> : !changing && existing && <ProviderStep label="Project"><span className="settings-hint">Google Cloud project: {existing.project_id}.{existing.availability !== 'available' && ' Connection unavailable.'}</span>
          <button className="text-view-link" type="button" disabled={locked || authorizing || checking} onClick={() => void disconnectGemini(existing)}>Disconnect Gemini</button></ProviderStep>}
      </>}
      {changing && kind === 'gemini' && verified === project && stagedModels.length > 0 && <>
        <ProviderStep label="Model"><SigmaSelect ariaLabel="Gemini Model" className="sigma-select-compact" value={stagedModel} options={[{value: '', label: 'Choose a model', disabled: true}, ...stagedModels.map(m => ({value: m.id, label: modelDisplayLabel(m)}))]} disabled={busy || checking || authorizing} onChange={value => {setStagedModel(value); setStagedThinking('');}}/></ProviderStep>
        {stagedModel && <ProviderStep label="Thinking"><SigmaSelect ariaLabel="Gemini Thinking" className="sigma-select-compact" value={stagedThinking} options={[{value: '', label: 'Choose Thinking', disabled: true}, ...(stagedModels.find(m => m.id === stagedModel)?.efforts.map(e => ({value: e.id, label: e.label})) ?? [])]} disabled={busy || checking || authorizing || !stagedModel} onChange={setStagedThinking}/></ProviderStep>}
      </>}
      {enabled && master && activeCatalog && existing?.connection_id === savedConnectionId && <>
          <ProviderStep label="Model"><SigmaSelect ariaLabel="Model" className="sigma-select-compact"
            value={activeCatalog.selected_model_id ?? ''} options={[{value: '', label: 'Choose a model', disabled: true}, ...[...activeCatalog.models].sort((a, b) => priceTier(a) - priceTier(b) || a.label.localeCompare(b.label)).map(model => ({value: model.id, label: modelDisplayLabel(model) + (model.availability === 'available' ? '' : ' · Unavailable'), disabled: !modelChoices.includes(model)}))]}
            disabled={!writable || locked || changing || authorizing || checking || !!catalogError} onChange={chooseModel}/></ProviderStep>
          {currentModel && <ProviderStep label="Thinking"><SigmaSelect ariaLabel="Thinking" className="sigma-select-compact model-provider-thinking-select"
            value={activeCatalog.selected_thinking_id ?? ''} options={[{value: '', label: 'Select', disabled: true}, ...(currentModel?.efforts.map(effort => ({value: effort.id, label: effort.label})) ?? [])]}
            disabled={!writable || locked || changing || authorizing || checking || !!catalogError || !currentModel || !modelChoices.includes(currentModel)} onChange={value => { if (currentModel) {rememberedEfforts.current.set(effortMemoryKey(currentModel.id), value); void savePair(currentModel, value);} }}/></ProviderStep>}
          {proControl && currentModel && activeCatalog.selected_thinking_id && <ProviderStep label="Pro mode"><label className="model-provider-pro-option">
            <input type="checkbox" checked={pendingPro ?? (proPreference === true)}
              disabled={!writable || locked || changing || authorizing || checking || !!catalogError || !modelChoices.includes(currentModel)}
              onChange={event => {const next = event.target.checked; setPendingPro(next); void savePair(currentModel, activeCatalog.selected_thinking_id!, next).finally(() => setPendingPro(undefined));}}/>
            <span>Enable when available</span>
          </label></ProviderStep>}
      </>}


      {!error && enabled && methodReady && committedDraft && catalogError && <>{!catalogErrorDismissed && <ProviderErrorToast message={catalogError} dismiss={() => setCatalogErrorDismissed(true)}/>}<button type="button" className="text-view-link" disabled={switchBlocked} onClick={() => invalidateHierarchyCatalog()}>Retry</button></>}
      {!error && !busy && !currentRevision && <p className="settings-hint" role="alert">Saved provider settings changed. Close and reopen to continue.</p>}
      {error && <ProviderErrorToast message={error} dismiss={() => setError('')}/>}
      <section className="model-provider-connection-summary" aria-label="Connection summary">
        <p role="status">{connectionSummary}</p>
        {enabled && methodReady && !changing && !error && !catalogError && activeCatalog && completeConnection && <ProviderModelTestPanel
        key={JSON.stringify(['model-test', slot, selectedKeyRevision, setupConnectionId(inventory, slot), activeCatalog.selected_model_id, activeCatalog.selected_thinking_id, activeCatalog.selected_mode_id ?? 'standard'])}
        inventory={inventory} slot={slot} catalog={activeCatalog} transport={transport}
        automatic={automaticTestReady} automaticDiscovery={pendingModelTest.current?.discover === true} claimAutomatic={claimAutomaticTest} onTesting={setTesting}
        onRecoverGemini={recoverGemini}
        recoveredOutcome={recoveryOutcome?.slot === slot && recoveryOutcome.connectionId === savedConnectionId && recoveryOutcome.revision === activeCatalog.revision ? recoveryOutcome : undefined}
        clearRecoveredOutcome={() => setRecoveryOutcome(null)}
        disabled={!writable || switchBlocked || !enabled || !master || !setupConnectionId(inventory, slot)
          || existing?.connection_id !== setupConnectionId(inventory, slot)
          || (!!savedConnectionId && (!activeCatalog || !!catalogError)) || (kind === 'gemini' && !allowGemini)}/>}
      </section>
      </>}
    </div>
    {statusReady && dual && <div className={`model-provider-swap-footer model-provider-swap-footer-${slot}`}>
      <button type="button" className="text-view-link" data-tooltip="Swap the two saved provider/model preferences atomically." disabled={!master || !writable || !swapAllowed || !swapReady}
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
        onOpen={(selected, element) => { anchor.current = element; setDialogSlot(selected); setProviderDialog(true); }}
        onTrigger={pill.triggerRef}/>
      {showSecondary && <RoleModelPill slot="secondary" rightmost inventory={inventory} transport={transport}
        runMutation={runMutation} disabled={disabled} stale={stale} sponsorAllowance={sponsorAllowance}
        onOpen={(selected, element) => { anchor.current = element; setDialogSlot(selected); setProviderDialog(true); }}/>}
    </div>
    {providerDialog && <ModelProviderDialog allowGemini={allowGemini} initialSlot={dialogSlot} inventory={inventory}
      transport={transport} runMutation={runMutation} stale={stale} refresh={refresh} sponsorAllowance={sponsorAllowance}
      onClose={() => {
        const target = anchor.current;
        setProviderDialog(false); onRequestedClose?.();
        requestAnimationFrame(() => {
          // Restore focus only when closing left it unassigned. A subsequent
          // keyboard or pointer interaction may already have moved focus.
          if (!target?.isConnected) return;
          const doc = target.ownerDocument;
          const active = doc.activeElement;
          if (!active || !active.isConnected || active === doc.body || active === doc.documentElement) target.focus();
        });
      }}/>}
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
/** Connection-keyed selector: only current catalog responses can update it. */
export function ConnectionModelSelector({ connection, transport, runMutation, blocked = false, selectionRevision }: { connection: Connection; transport: ProviderUiTransport; runMutation: (action: (signal: AbortSignal) => Promise<unknown>) => Promise<void>; blocked?: boolean; selectionRevision?: string }) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [reload, setReload] = useState(0);
  const [uncertain, setUncertain] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState({ model: 0, thinking: 0 });
  const mutation = useRef<AbortController | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    setCatalog(null); setBusy(false); setError('');
    void transport.catalog(connection.connection_id, controller.signal).then(next => {
      if (!controller.signal.aborted) {
        if (catalogMatches(next, connection)) setCatalog(next); else setError('Model catalog unavailable.');
      }
    }).catch(() => { if (!controller.signal.aborted) setError('Model catalog unavailable.'); });
    return () => { controller.abort(); mutation.current?.abort(); mutation.current = null; };
  }, [connection.connection_id, transport, reload]);
  const current = catalog && catalogMatches(catalog, connection) ? catalog : null;
  const model = current?.models.find(m => m.id === current.selected_model_id);
  const choices = current ? eligibleModels(current).filter(choice => current.prefer_pro !== undefined || modeCompatible(choice, current.selected_mode_id)).sort((a, b) => priceTier(a) - priceTier(b) || a.label.localeCompare(b.label)) : [];
  const index = choices.findIndex(m => m.id === model?.id);
  const next = index < 0 ? (current?.selected_mode_id === 'pro' ? undefined : choices[0]) : choices.length > 1 ? choices[(index + 1) % choices.length] : undefined;
  const effortIndex = model?.efforts.findIndex(e => e.id === current?.selected_thinking_id) ?? -1;
  const nextEffort = model && choices.includes(model) && model.efforts.length > 1 ? model.efforts[(effortIndex + 1) % model.efforts.length] : null;
  async function save(choice: Model, effort: string | null, cycle: 'model' | 'thinking') {
    if (current?.selected_model_id === choice.id && current.selected_thinking_id === effort) return;
    if (blocked || uncertain || !current || !effort || !choices.includes(choice) || !choice.efforts.some(e => e.id === effort) || mutation.current) return;
    const controller = new AbortController(); mutation.current = controller;
    setBusy(true); setError('');
    let applied = false;
    try {
      await runMutation(async signal => {
        if (controller.signal.aborted || signal.aborted) return;
        const nextCatalog = await transport.saveModel(connection.connection_id, current.revision, choice.id, effort, signal, 'primary', selectionRevision, current.prefer_pro === undefined ? modeForSave(choice, current.selected_mode_id) : undefined, current.prefer_pro);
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
  const label = model ? modelDisplayLabel(model) : current ? 'Unavailable' : error ? 'Unavailable' : 'Checking models…';
  const nextThinking = next && compatibleEffort(next, current?.selected_thinking_id ?? null);
  const thinkingNotice = nextThinking && nextThinking !== current?.selected_thinking_id
    ? ' Switching models also changes Thinking to ' + (next?.efforts.find(e => e.id === nextThinking)?.label ?? nextThinking) + '.' : '';
  return <span className="global-model-pill-position provider-model-position" style={{visibility: current || error ? 'visible' : 'hidden'}}>
    <ModelThinkingPillButton buttonRef={trigger} label={label} thinkingLabel={effort ? 'Thinking · ' + effort.label + (model && modeCompatible(model, current?.selected_mode_id) && current?.selected_mode_id === 'pro' ? ' · Pro' : '') : null}
      tooltip={error || 'Applies to the next admitted request; in-flight calls are unchanged. Click the upper half to cycle models; lower half to cycle thinking.' + thinkingNotice}
      disabled={blocked || uncertain || !current || busy || (!next && !nextEffort)}
      modelCycleRevision={revision.model} thinkingCycleRevision={revision.thinking}
      onCycleModel={() => { if (!next) return; void save(next, compatibleEffort(next, current?.selected_thinking_id ?? null), 'model'); }}
      onCycleThinking={() => { if (model && nextEffort) void save(model, nextEffort.id, 'thinking'); }}/>
    {error && <span className="global-model-error" role="alert">{error}{!current && !uncertain && <button type="button" className="text-view-link" onClick={() => setReload(r => r + 1)}>Retry</button>}</span>}
  </span>;
}
