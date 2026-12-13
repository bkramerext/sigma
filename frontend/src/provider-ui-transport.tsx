import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { type ProviderUiTransport } from './ProviderUi';
import { type Inventory, type Catalog, type ProjectDiscovery, type Connection } from './provider-ui-contract';

class ProviderRequestError extends Error { constructor(readonly status?: number) { super('Provider request failed'); } }
export class GeminiConfirmationUncertain extends Error {}
/** Only a matching durable terminal receipt can settle an attempted write. */
class OperationRejected extends Error {}
class OperationUnresolved extends Error {}
class OperationAppliedReadUnavailable extends Error {}
export function isDefinitiveProviderRejection(cause: unknown): boolean {
  return cause instanceof OperationRejected;
}
export function isAppliedReadUnavailable(cause: unknown): boolean {
  return cause instanceof OperationAppliedReadUnavailable;
}

function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}
function validConnection(value: unknown): value is Connection {
  return record(value) && typeof value.connection_id === 'string' && !!value.connection_id
    && ['chatgpt', 'chatgpt_sponsored', 'gemini'].includes(String(value.provider))
    && ['available', 'unavailable', 'temporarily_throttled'].includes(String(value.availability))
    && (value.account_label === undefined || typeof value.account_label === 'string')
    && (value.project_id === undefined || typeof value.project_id === 'string');
}
function inventoryValue(value: unknown): Inventory {
  if (!record(value) || value.provider_ui_version !== 1) throw new ProviderRequestError();
  if (typeof value.revision !== 'string' || !['auto', 'explicit', 'browse'].includes(String(value.mode))
    || (value.explicit_selection !== undefined && value.explicit_selection !== true)
    || (value.personal_staging_available !== undefined && typeof value.personal_staging_available !== 'boolean')
    || (value.model_selection_enabled !== undefined && typeof value.model_selection_enabled !== 'boolean')
    || (value.mode === 'browse' && (value.model_selection_enabled !== false || value.effective_connection_id !== null))
    || (value.explicit_selection === true && value.mode === 'auto')
    || !(value.requested_connection_id === null || typeof value.requested_connection_id === 'string')
    || !(value.effective_connection_id === null || typeof value.effective_connection_id === 'string')
    || !Array.isArray(value.connections) || !value.connections.every(validConnection)
    || new Set(value.connections.map(c => c.connection_id)).size !== value.connections.length
    || (value.unavailable_reason !== undefined && typeof value.unavailable_reason !== 'string')) throw new ProviderRequestError();
  return value as unknown as Inventory;
}
function catalogValue(value: unknown, id: string): Catalog {
  if (!record(value) || value.connection_id !== id || typeof value.revision !== 'string'
    || !(value.selected_model_id === null || typeof value.selected_model_id === 'string')
    || !(value.selected_thinking_id === null || typeof value.selected_thinking_id === 'string')
    || !Array.isArray(value.models) || !value.models.every(m => record(m) && typeof m.id === 'string'
      && typeof m.label === 'string' && ['available', 'advertised', 'unavailable', 'temporarily_throttled'].includes(String(m.availability))
      && (m.relative_cost === undefined || typeof m.relative_cost === 'string')
      && Array.isArray(m.efforts) && m.efforts.every(e => record(e) && typeof e.id === 'string' && typeof e.label === 'string'))) throw new ProviderRequestError();
  return value as unknown as Catalog;
}
async function request(path: string, signal?: AbortSignal, method = 'GET', body?: object): Promise<unknown> {
  const response = await fetch('/api/ai/' + path, {
    method, signal, credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-Sigma-Error-Handled': 'true' },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  if (!response.ok) throw new ProviderRequestError(response.status);
  return response.json();
}
const post = (path: string, body: object, signal?: AbortSignal) => request(path, signal, 'POST', body);
function wait(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(new DOMException('Aborted', 'AbortError')); return; }
    const stop = () => { clearTimeout(timer); reject(new DOMException('Aborted', 'AbortError')); };
    const timer = window.setTimeout(() => { signal.removeEventListener('abort', stop); resolve(); }, 850);
    signal.addEventListener('abort', stop, { once: true });
  });
}
async function inventory(signal: AbortSignal) { return inventoryValue(await request('providers', signal)); }
type OperationKind = 'providers' | 'gemini';
type PendingOperation = { id: string; kind: OperationKind };
type Receipt = { status: 'pending' | 'applied' | 'rejected' | 'unknown'; connection_id?: string };
function createOperationJournal(epoch: string) {
  // The epoch is opaque, noncredential and server-issued. Store only a
  // random operation ID and its route kind, not the payload or account label.
  const key = 'sigma.provider-operation.' + epoch;
  const pending = (): PendingOperation | null => {
    const raw = window.sessionStorage.getItem(key);
    if (!raw) return null;
    const value: unknown = JSON.parse(raw);
    if (!record(value) || typeof value.id !== 'string' || !/^[0-9a-f-]{36}$/i.test(value.id)
      || !['providers', 'gemini'].includes(String(value.kind))) throw new OperationUnresolved();
    return value as unknown as PendingOperation;
  };
  const clear = (operation: PendingOperation) => {
    if (pending()?.id === operation.id) window.sessionStorage.removeItem(key);
  };
  async function receipt(operation: PendingOperation, signal: AbortSignal): Promise<Receipt> {
    const value = await request(operation.kind + '/operations/' + encodeURIComponent(operation.id), signal);
    if (!record(value) || value.operation_id !== operation.id
      || !['pending', 'applied', 'rejected', 'unknown'].includes(String(value.status))
      || (value.connection_id !== undefined && typeof value.connection_id !== 'string')) throw new OperationUnresolved();
    return value as unknown as Receipt;
  }
  async function reconcile(signal: AbortSignal): Promise<boolean> {
    const operation = pending();
    if (!operation) return false;
    const result = await receipt(operation, signal);
    if (signal.aborted || (result.status !== 'applied' && result.status !== 'rejected')) throw new OperationUnresolved();
    // The following inventory/catalog reads happen after this terminal
    // observation. No write is resent, even after a reload.
    clear(operation);
    return true;
  }
  async function execute(kind: OperationKind, path: string, body: object, signal: AbortSignal, method = 'POST'): Promise<Receipt> {
    if (signal.aborted || pending()) throw new OperationUnresolved();
    const operation: PendingOperation = { id: crypto.randomUUID(), kind };
    // Fail before dispatch if durable same-tab recovery cannot be recorded.
    window.sessionStorage.setItem(key, JSON.stringify(operation));
    try {
      try { await request(path, signal, method, { ...body, operation_id: operation.id }); }
      catch { /* even HTTP 409 needs the matching durable rejected receipt */ }
      if (signal.aborted) throw new OperationUnresolved();
      const result = await receipt(operation, signal);
      if (signal.aborted || (result.status !== 'applied' && result.status !== 'rejected')) throw new OperationUnresolved();
      clear(operation);
      if (result.status === 'rejected') throw new OperationRejected();
      return result;
    } catch (cause) {
      if (cause instanceof OperationRejected) throw cause;
      throw new OperationUnresolved();
    }
  }
  return { pending, reconcile, execute };
}
function createProviderTransport(journal: ReturnType<typeof createOperationJournal>): ProviderUiTransport {
return {
  inventory,
  reconcile: journal.reconcile,
  async select(connectionId, revision, signal, enabled = true) {
    await journal.execute('providers', 'providers/select', {
      connection_id: connectionId, expected_revision: revision, ...(enabled ? {} : { model_selection_enabled: false }),
    }, signal);
    try { return await inventory(signal); } catch { throw new OperationAppliedReadUnavailable(); }
  },
  async beginPersonal() {
    const value = await post('personal/stage/start', {});
    if (!record(value) || typeof value.attempt_id !== 'string' || typeof value.authorization_url !== 'string') throw new ProviderRequestError();
    return { attempt_id: value.attempt_id, authorization_url: value.authorization_url };
  },
  async waitPersonal(attemptId, signal, onPending) {
    for (let i = 0; i < 360; i += 1) {
      if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
      const value = await post('personal/stage/status', { attempt_id: attemptId }, signal);
      if (!record(value)) throw new ProviderRequestError();
      if (value.status === 'authorizing') { await wait(signal); continue; }
      if (value.status !== 'account_selection' || typeof value.pending_id !== 'string' || typeof value.account_label !== 'string') throw new ProviderRequestError();
      onPending(value.pending_id);
      return { pending_id: value.pending_id, account_label: value.account_label };
    }
    throw new ProviderRequestError();
  },
  async cancelPersonal(id, kind) {
    const result = await post('personal/stage/cancel', kind === 'pending' ? { pending_id: id } : { attempt_id: id });
    if (!record(result) || result.cancelled !== true) throw new ProviderRequestError();
  },
  async commitPersonal(pendingId, revision, signal) {
    const receipt = await journal.execute('providers', 'personal/stage/commit-selection', {
      pending_id: pendingId, expected_revision: revision,
    }, signal);
    if (!receipt.connection_id) throw new GeminiConfirmationUncertain();
    try { return await inventory(signal); } catch { throw new OperationAppliedReadUnavailable(); }
  },
  async verifyGemini(pendingId, projectId, signal) {
    const result = await post('gemini/verify', { pending_id: pendingId, project_id: projectId, location: 'global' }, signal);
    if (!record(result) || result.project_id !== projectId || result.location !== 'global'
      || !record(result.validation) || result.validation.iam !== 'verified'
      || result.validation.inference !== 'unverified'
      || !['enabled', 'unknown'].includes(String(result.validation.vertex_api))
      || !['enabled', 'unknown'].includes(String(result.validation.billing))) throw new ProviderRequestError();
    return true;
  },
  async commitGemini(pendingId, projectId, revision, signal) {
    const receipt = await journal.execute('providers', 'gemini/commit-selection', {
      pending_id: pendingId, project_id: projectId, location: 'global', expected_revision: revision,
    }, signal);
    if (!receipt.connection_id) throw new GeminiConfirmationUncertain();
    try { return await inventory(signal); } catch { throw new OperationAppliedReadUnavailable(); }
  },
  // Do not abort the start response: if the user closes before it arrives,
  // its opaque attempt ID is needed to cancel the server-side authorization.
  async beginGemini() {
    const value = await post('gemini/start', {});
    if (!record(value) || typeof value.attempt_id !== 'string' || typeof value.authorization_url !== 'string') throw new ProviderRequestError();
    return { attempt_id: value.attempt_id, authorization_url: value.authorization_url };
  },
  async waitGemini(attemptId, signal, onPending) {
    for (let i = 0; i < 360; i += 1) {
      if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
      const value = await post('gemini/status', { attempt_id: attemptId }, signal);
      if (!record(value)) throw new ProviderRequestError();
      if (value.status === 'authorizing') { await wait(signal); continue; }
      if (value.status !== 'project_selection' || typeof value.pending_id !== 'string' || typeof value.account_label !== 'string') throw new ProviderRequestError();
      const pendingId = value.pending_id;
      onPending(pendingId);
      const result = await post('gemini/projects', { pending_id: pendingId }, signal);
      if (!record(result) || result.confirmation_required !== true || typeof result.manual_allowed !== 'boolean'
        || !['complete', 'unavailable', 'truncated'].includes(String(result.discovery_status))
        || !Array.isArray(result.projects) || !result.projects.every(p => record(p) && typeof p.project_id === 'string' && typeof p.display_name === 'string')) throw new ProviderRequestError();
      const projects = result.projects.map(p => ({ project_id: p.project_id as string, label: p.display_name as string }));
      const discoveryStatus: ProjectDiscovery['discovery_status'] = result.discovery_status === 'complete'
        ? (projects.length ? 'ready' : 'empty') : result.discovery_status === 'truncated' ? 'truncated' : 'discovery_denied';
      return { pending_id: pendingId, account_label: value.account_label, projects, discovery_status: discoveryStatus, manual_allowed: result.manual_allowed };
    }
    throw new ProviderRequestError();
  },
  async confirmGemini(pendingId, projectId, signal) {
    // The selected account/project is committed only by this explicit action.
    // Location is the campaign's agreed default Vertex endpoint; the server
    // validates it. No inference availability is inferred from IAM checks.
    const result = await journal.execute('gemini', 'gemini/confirm', { pending_id: pendingId, project_id: projectId, location: 'global' }, signal);
    if (typeof result.connection_id !== 'string' || !result.connection_id) throw new GeminiConfirmationUncertain();
    return result.connection_id;
  },
  async cancelGemini(id, kind = 'attempt') {
    const result = await post('gemini/cancel', kind === 'pending' ? { pending_id: id } : { attempt_id: id });
    if (!record(result) || result.cancelled !== true) throw new ProviderRequestError();
  },
  async disconnectGemini(connectionId, _revision, signal) {
    await journal.execute('gemini', 'gemini/disconnect', { connection_id: connectionId }, signal);
    return inventory(signal);
  },
  async catalog(connectionId, signal) {
    return catalogValue(await request('providers/' + encodeURIComponent(connectionId) + '/models', signal), connectionId);
  },
  async saveModel(connectionId, revision, modelId, thinkingId, signal) {
    const path = 'providers/' + encodeURIComponent(connectionId);
    await journal.execute('providers', path + '/preferences', {
      expected_revision: revision, model_id: modelId, thinking_id: thinkingId,
    }, signal, 'PUT');
    try { return catalogValue(await request(path + '/models', signal), connectionId); }
    catch { throw new OperationAppliedReadUnavailable(); }
  },
};
}
type State = { inventory: Inventory | null; stale: boolean; legacy: boolean; signedOut: boolean; busy: boolean; uncertain: boolean; transport: ProviderUiTransport; geminiSetupTransport?: ProviderUiTransport; connectorAvailable: boolean; connectorSetupMissing: string[]; registrationReady?: boolean;
  refresh: () => Promise<void>; mutate: (action: (signal: AbortSignal) => Promise<unknown>) => Promise<void> };
const ProviderContext = createContext<State | null>(null);
export function useProviderUI() { return useContext(ProviderContext); }

export function ProviderUiProvider({ enabled, capability, sessionGeneration, children, legacyRevision, connectorAvailable = false, connectorSetupMissing = [], registrationReady }: {
  enabled: boolean; capability?: number; sessionGeneration?: string; children: ReactNode; legacyRevision: string;
  connectorAvailable?: boolean; connectorSetupMissing?: string[]; registrationReady?: boolean;
}) {
  // A successful cloud-auth status response from a pre-provider server has
  // no capability marker. Do not probe unknown routes on that installation.
  // Once advertised, every inventory failure is ambiguous, not legacy.
  const supported = enabled && (capability === 1 || capability === 2) && !!sessionGeneration && (!connectorAvailable || registrationReady === true);
  const signedOut = ((connectorAvailable || capability === 2) && !enabled)
    || (connectorAvailable && registrationReady === true && !sessionGeneration);
  const journal = useMemo(() => createOperationJournal(sessionGeneration ?? 'unavailable'), [sessionGeneration]);
  const transport = useMemo(() => createProviderTransport(journal), [journal]);
  // Independent setup receipts cannot be confused with earlier registered
  // provider selection receipts. Never journal an unverified browser.
  const geminiSetupTransport = useMemo(() => sessionGeneration
    ? createProviderTransport(createOperationJournal(sessionGeneration + '.gemini-setup'))
    : undefined, [sessionGeneration]);
  const legacy = capability !== 2 && (!enabled || capability === undefined);
  const [current, setCurrent] = useState<Inventory | null>(null);
  const [stale, setStale] = useState(true);
  const [busy, setBusy] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const active = useRef<AbortController | null>(null);
  const mutation = useRef<AbortController | null>(null);
  const refresh = useCallback(async () => {
    if (!supported || mutation.current) return;
    active.current?.abort();
    const controller = new AbortController(); active.current = controller;
    try {
      if (journal.pending()) {
        setUncertain(true); setStale(true);
        await journal.reconcile(controller.signal);
      }
      const next = await transport.inventory(controller.signal);
      if (!controller.signal.aborted && active.current === controller && !mutation.current) { setCurrent(next); setStale(false); setUncertain(false); }
    } catch {
      if (!controller.signal.aborted && active.current === controller) {
        setStale(true);
        try { setUncertain(!!journal.pending()); } catch { setUncertain(true); }
      }
    }
    finally { if (active.current === controller) active.current = null; }
  }, [supported, journal, transport]);
  const mutate = useCallback(async (action: (signal: AbortSignal) => Promise<unknown>) => {
    if (!supported || mutation.current || journal.pending()) throw new OperationUnresolved();
    active.current?.abort(); active.current = null;
    const controller = new AbortController(); mutation.current = controller; setBusy(true);
    let failure: unknown;
    try { await action(controller.signal); }
    catch (cause) { failure = cause; }
    try {
      if (controller.signal.aborted) throw new OperationUnresolved();
      if (journal.pending()) {
        setUncertain(true); setStale(true);
        throw new OperationUnresolved();
      }
      const next = await transport.inventory(controller.signal);
      if (!controller.signal.aborted && mutation.current === controller) { setCurrent(next); setStale(false); setUncertain(false); }
    } catch (cause) {
      if (!controller.signal.aborted && mutation.current === controller) setStale(true);
      failure ??= cause;
    } finally { if (mutation.current === controller) { mutation.current = null; setBusy(false); } }
    if (failure) throw failure;
  }, [supported, journal, transport]);
  useEffect(() => {
    if (!supported) { setCurrent(null); setStale(true); setBusy(false); }
    else void refresh();
    const onRefresh = () => { void refresh(); };
    window.addEventListener('sigma-provider-inventory-refresh', onRefresh);
    return () => { active.current?.abort(); window.removeEventListener('sigma-provider-inventory-refresh', onRefresh); };
  }, [supported, refresh, legacyRevision]);
  useEffect(() => () => {
    active.current?.abort();
    if (mutation.current) {
      mutation.current.abort(); mutation.current = null;
    }
  }, [supported]);
  return <ProviderContext.Provider value={{ inventory: supported ? current : null, stale: !legacy && (!supported || stale), legacy, signedOut, busy, uncertain, transport, geminiSetupTransport, refresh, mutate, connectorAvailable, connectorSetupMissing: Array.isArray(connectorSetupMissing) ? connectorSetupMissing.filter(x => typeof x === 'string') : [], registrationReady }}>{children}</ProviderContext.Provider>;
}
