import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { type ProviderUiTransport } from './ProviderUi';
import { type Inventory, type Catalog, type ProjectDiscovery, type Connection } from './provider-ui-contract';

class ProviderRequestError extends Error { constructor(readonly status?: number) { super('Provider request failed'); } }
export class GeminiConfirmationUncertain extends Error {}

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
  if (typeof value.revision !== 'string' || !['auto', 'explicit'].includes(String(value.mode))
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
async function select(connectionId: string | null, revision: string, signal: AbortSignal) {
  return inventoryValue(await post('providers/select', { connection_id: connectionId, expected_revision: revision }, signal));
}
export const providerTransport: ProviderUiTransport = {
  inventory, select,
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
    let result: unknown;
    try { result = await post('gemini/confirm', { pending_id: pendingId, project_id: projectId, location: 'global' }, signal); }
    catch (cause) {
      if (cause instanceof ProviderRequestError && cause.status !== undefined && cause.status >= 400 && cause.status < 500 && cause.status !== 408) throw cause;
      throw new GeminiConfirmationUncertain();
    }
    if (!record(result) || result.provider !== 'gemini' || typeof result.connection_id !== 'string' || result.project_id !== projectId) throw new GeminiConfirmationUncertain();
    return result.connection_id;
  },
  async cancelGemini(id, kind = 'attempt') {
    const result = await post('gemini/cancel', kind === 'pending' ? { pending_id: id } : { attempt_id: id });
    if (!record(result) || result.cancelled !== true) throw new ProviderRequestError();
  },
  async disconnectGemini(connectionId, _revision, signal) {
    const result = await post('gemini/disconnect', { connection_id: connectionId }, signal);
    if (!record(result) || result.disconnected !== true || typeof result.remote_revoked !== 'boolean') throw new ProviderRequestError();
    return inventory(signal);
  },
  async catalog(connectionId, signal) {
    return catalogValue(await request('providers/' + encodeURIComponent(connectionId) + '/models', signal), connectionId);
  },
  async saveModel(connectionId, revision, modelId, thinkingId, signal) {
    return catalogValue(await request('providers/' + encodeURIComponent(connectionId) + '/preferences', signal, 'PUT', {
      expected_revision: revision, model_id: modelId, thinking_id: thinkingId,
    }), connectionId);
  },
};
type State = { inventory: Inventory | null; stale: boolean; legacy: boolean; busy: boolean; transport: ProviderUiTransport;
  refresh: () => Promise<void>; mutate: (action: (signal: AbortSignal) => Promise<unknown>) => Promise<void> };
const ProviderContext = createContext<State | null>(null);
export function useProviderUI() { return useContext(ProviderContext); }

export function ProviderUiProvider({ enabled, capability, children, legacyRevision }: {
  enabled: boolean; capability?: number; children: ReactNode; legacyRevision: string;
}) {
  // A successful cloud-auth status response from a pre-provider server has
  // no capability marker. Do not probe unknown routes on that installation.
  // Once advertised, every inventory failure is ambiguous, not legacy.
  const supported = enabled && capability === 1;
  const legacy = !enabled || capability === undefined;
  const [current, setCurrent] = useState<Inventory | null>(null);
  const [stale, setStale] = useState(true);
  const [busy, setBusy] = useState(false);
  const active = useRef<AbortController | null>(null);
  const mutation = useRef<AbortController | null>(null);
  const refresh = useCallback(async () => {
    if (!supported || mutation.current) return;
    active.current?.abort();
    const controller = new AbortController(); active.current = controller;
    try {
      const next = await providerTransport.inventory(controller.signal);
      if (!controller.signal.aborted && active.current === controller && !mutation.current) { setCurrent(next); setStale(false); }
    } catch { if (!controller.signal.aborted && active.current === controller) setStale(true); }
    finally { if (active.current === controller) active.current = null; }
  }, [supported]);
  const mutate = useCallback(async (action: (signal: AbortSignal) => Promise<unknown>) => {
    if (!supported || mutation.current) throw new ProviderRequestError();
    active.current?.abort(); active.current = null;
    const controller = new AbortController(); mutation.current = controller; setBusy(true);
    let failed = false;
    try { await action(controller.signal); }
    catch { failed = true; }
    try {
      if (controller.signal.aborted) return;
      // A single authoritative read after the write fence reconciles even
      // ambiguous responses. Never retry the write automatically.
      const next = await providerTransport.inventory(controller.signal);
      if (!controller.signal.aborted && mutation.current === controller) { setCurrent(next); setStale(false); }
    } catch { if (!controller.signal.aborted && mutation.current === controller) setStale(true); failed = true; }
    finally { if (mutation.current === controller) { mutation.current = null; setBusy(false); } }
    if (failed && !controller.signal.aborted) throw new ProviderRequestError();
  }, [supported]);
  useEffect(() => {
    if (!supported) { setCurrent(null); setStale(true); }
    else void refresh();
    const onRefresh = () => { void refresh(); };
    window.addEventListener('sigma-provider-inventory-refresh', onRefresh);
    return () => { active.current?.abort(); window.removeEventListener('sigma-provider-inventory-refresh', onRefresh); };
  }, [supported, refresh, legacyRevision]);
  useEffect(() => () => { active.current?.abort(); mutation.current?.abort(); }, [supported]);
  return <ProviderContext.Provider value={{ inventory: supported ? current : null, stale: !legacy && (!supported || stale), legacy, busy, transport: providerTransport, refresh, mutate }}>{children}</ProviderContext.Provider>;
}
