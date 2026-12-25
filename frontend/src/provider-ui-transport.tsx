import { GeminiRequestError, geminiRead } from './gemini-connection-errors';
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useState, type ReactNode } from 'react';
import { type ProviderUiTransport } from './ProviderUi';
import { createProviderSessionFence, createGeminiSetupRequest, type ProviderSessionFence } from './provider-session-fence';
import { geminiDisconnectBody, parseProjectDiscovery, explicitProviderKinds, preferredMode, modelTestPreviewValue, geminiConnectionCheckValue, modelTestStatusValue, modelTestConsentBody, modelTestCanExecute, modelTestSettled, modelTestRejected, ONE_SHOT_USED_MESSAGE, type ModelTestPreview, type ModelTestFunding, type Inventory, type Catalog, type Connection, type PMTSlot, type ApiKeyStatus, personalAuthorizationMessage } from './provider-ui-contract';

class ProviderRequestError extends Error { constructor(readonly status?: number) { super('Provider request failed'); } }
class PersonalAuthorizationError extends Error {}
export function personalAuthorizationFailure(cause: unknown): string {
  return cause instanceof PersonalAuthorizationError ? cause.message : personalAuthorizationMessage('failed');
}
class ModelTestRequestError extends Error {
  constructor(readonly kind: 'cost_bound_unavailable' | 'consent_unavailable' | 'previous_selection' | 'one_shot_used' | 'sponsored_test_unavailable',
    readonly oneShot = false) { super('Model test unavailable'); }
}
export function modelTestRequestFailure(cause: unknown): string | undefined {
  if (!(cause instanceof ModelTestRequestError)) return undefined;
  if (cause.kind === 'sponsored_test_unavailable') return 'This Sponsored API-key connection does not have a reviewed bounded model test. No model request was sent.';
  if (cause.kind === 'one_shot_used') return ONE_SHOT_USED_MESSAGE;
  if (cause.kind === 'cost_bound_unavailable') return cause.oneShot
    ? 'Model test unavailable: cannot safely run within the one-time $1.58 cost limit.'
    : 'Model test unavailable: cannot safely run within the $0.01 cost limit.';
  if (cause.kind === 'consent_unavailable') return 'Saved model settings changed or the test is unavailable. No new model request was sent.';
  return 'An older test has an unresolved result and did not record its exact model settings. No new request was sent. The previous attempt must be reconciled before testing again.';
}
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
    && explicitProviderKinds.some(kind => kind === value.provider)
    && ['available', 'unavailable', 'temporarily_throttled'].includes(String(value.availability))
    && (value.connection_method === undefined || (value.provider === 'chatgpt'
      && (value.connection_method === 'account' || value.connection_method === 'api_key')))
    && (value.account_label === undefined || typeof value.account_label === 'string')
    && (value.project_id === undefined || typeof value.project_id === 'string')
    && (value.sponsored === undefined || typeof value.sponsored === 'boolean');
}
function validSecondary(value: unknown): boolean {
  return record(value) && typeof value.configured === 'boolean'
    && (value.requested_connection_id === null || typeof value.requested_connection_id === 'string')
    && (value.effective_connection_id === null || typeof value.effective_connection_id === 'string')
    && value.configured === (value.requested_connection_id !== null)
    && (value.effective_connection_id === null || value.effective_connection_id === value.requested_connection_id)
    && (value.unavailable_reason === null || typeof value.unavailable_reason === 'string');
}
function inventoryValue(value: unknown): Inventory {
  if (!record(value) || value.provider_ui_version !== 1) throw new ProviderRequestError();
  if (typeof value.revision !== 'string' || !['auto', 'explicit', 'browse'].includes(String(value.mode))
    || (value.explicit_selection !== undefined && value.explicit_selection !== true)
    || (value.api_key_configuration_available !== undefined && typeof value.api_key_configuration_available !== 'boolean')
    || (value.api_key_revision !== undefined && value.api_key_revision !== null && typeof value.api_key_revision !== 'string')
    || (value.personal_staging_available !== undefined && typeof value.personal_staging_available !== 'boolean')
    || (value.model_selection_enabled !== undefined && typeof value.model_selection_enabled !== 'boolean')
    || (value.mode === 'browse' && (value.model_selection_enabled !== false || value.effective_connection_id !== null))
    || (value.explicit_selection === true && value.mode === 'auto')
    || !(value.requested_connection_id === null || typeof value.requested_connection_id === 'string')
    || !(value.effective_connection_id === null || typeof value.effective_connection_id === 'string')
    || !Array.isArray(value.connections) || !value.connections.every(validConnection)
    || new Set(value.connections.map(c => c.connection_id)).size !== value.connections.length
    || (value.secondary !== undefined && (!validSecondary(value.secondary)
      || (value.mode === 'browse' && record(value.secondary) && value.secondary.effective_connection_id !== null)))
    || (value.unavailable_reason !== undefined && typeof value.unavailable_reason !== 'string')) throw new ProviderRequestError();
  return value as unknown as Inventory;
}
function apiKeyStatusValue(value: unknown): ApiKeyStatus {
  if (!record(value) || typeof value.configured !== 'boolean' || typeof value.revision !== 'string'
    || !/^(0|[a-f0-9]{32})$/.test(value.revision)) throw new ProviderRequestError();
  const length = value.key_length;
  if (length !== undefined && (typeof length !== 'number' || !Number.isInteger(length)
    || length < 0 || length > 1024 || value.configured !== (length > 0))) throw new ProviderRequestError();
  return {configured: value.configured, revision: value.revision, ...(typeof length === 'number' ? {key_length: length} : {})};
}
function catalogValue(value: unknown, id: string): Catalog {
  if (!record(value) || value.connection_id !== id || typeof value.revision !== 'string'
    || !(value.selected_model_id === null || typeof value.selected_model_id === 'string')
    || !(value.selected_thinking_id === null || typeof value.selected_thinking_id === 'string')
    || (value.selected_mode_id !== undefined && value.selected_mode_id !== 'standard' && value.selected_mode_id !== 'pro')
    || (value.prefer_pro !== undefined && typeof value.prefer_pro !== 'boolean')
    || !Array.isArray(value.models) || !value.models.every(m => record(m) && typeof m.id === 'string'
      && typeof m.label === 'string' && ['available', 'advertised', 'unavailable', 'temporarily_throttled'].includes(String(m.availability))
      && (m.relative_cost === undefined || typeof m.relative_cost === 'string')
      && (m.generation_verified === undefined || typeof m.generation_verified === 'boolean')
      && (m.modes === undefined || (Array.isArray(m.modes) && m.modes.every(mode => record(mode)
        && (mode.id === 'standard' || mode.id === 'pro') && typeof mode.label === 'string')
        && new Set(m.modes.map(mode => mode.id)).size === m.modes.length))
      && Array.isArray(m.efforts) && m.efforts.every(e => record(e) && typeof e.id === 'string' && typeof e.label === 'string'))) throw new ProviderRequestError();
  const catalog = value as unknown as Catalog;
  if (catalog.prefer_pro !== undefined && catalog.selected_model_id !== null
    && catalog.selected_mode_id !== preferredMode(catalog.models.find(model => model.id === catalog.selected_model_id), catalog.prefer_pro)) throw new ProviderRequestError();
  return catalog;
}
async function request(path: string, signal?: AbortSignal, method = 'GET', body?: object): Promise<unknown> {
  const response = await fetch('/api/ai/' + path, {
    method, signal, credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-Sigma-Error-Handled': 'true' },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  if (!response.ok) {
    if (path.startsWith('gemini/')) {
      const value: unknown = await response.json().catch(() => null);
      throw new GeminiRequestError(response.status, record(value) ? value.detail : null, ({start: 'Google authorization start', status: 'Google authorization callback', projects: 'Cloud project discovery', verify: 'Cloud project verification', resume: 'Google authorization recovery'} as Record<string,string>)[path.slice(7)] ?? 'Gemini connection');
    }
    if (path.startsWith('providers/model-test/preview?') && response.status === 409) {
      const value: unknown = await response.json().catch(() => null);
      if (record(value) && value.status === 'sponsored_test_unavailable') {
        throw new ModelTestRequestError('sponsored_test_unavailable');
      }
    }
    if (path === 'providers/model-test/execute' && response.status === 409) {
      const value: unknown = await response.json().catch(() => null);
      if (record(value) && (value.status === 'cost_bound_unavailable' || value.status === 'consent_unavailable' || value.status === 'one_shot_used')) {
        throw new ModelTestRequestError(value.status, value.one_shot === true);
      }
    }
    throw new ProviderRequestError(response.status);
  }
  return response.json();
}
function sessionRequest(fence: ProviderSessionFence): typeof request {
  return (path, signal, method, body) => fence.run(signal, scoped => request(path, scoped, method, body));
}
function wait(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(new DOMException('Aborted', 'AbortError')); return; }
    const stop = () => { clearTimeout(timer); reject(new DOMException('Aborted', 'AbortError')); };
    const timer = window.setTimeout(() => { signal.removeEventListener('abort', stop); resolve(); }, 850);
    signal.addEventListener('abort', stop, { once: true });
  });
}
type OperationKind = 'providers' | 'gemini';
type PendingOperation = { id: string; kind: OperationKind };
type Receipt = { status: 'pending' | 'applied' | 'rejected' | 'unknown'; connection_id?: string };
function createOperationJournal(epoch: string, fence: ProviderSessionFence) {
  const scopedRequest = sessionRequest(fence);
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
    const value = await scopedRequest(operation.kind + '/operations/' + encodeURIComponent(operation.id), signal);
    if (!record(value) || value.operation_id !== operation.id
      || !['pending', 'applied', 'rejected', 'unknown'].includes(String(value.status))
      || (value.connection_id !== undefined && typeof value.connection_id !== 'string')) throw new OperationUnresolved();
    return value as unknown as Receipt;
  }
  async function reconcile(signal: AbortSignal): Promise<boolean> {
    return fence.run(signal, async scoped => {
      const operation = pending();
      if (!operation) return false;
      const result = await receipt(operation, scoped);
      if (scoped.aborted || (result.status !== 'applied' && result.status !== 'rejected')) throw new OperationUnresolved();
      // The following inventory/catalog reads happen after this terminal
      // observation. No write is resent, even after a reload.
      clear(operation);
      return true;
    });
  }
  async function execute(kind: OperationKind, path: string, body: object, signal: AbortSignal, method = 'POST'): Promise<Receipt> {
    return fence.run(signal, async scoped => {
      if (scoped.aborted || pending()) throw new OperationUnresolved();
      const operation: PendingOperation = { id: crypto.randomUUID(), kind };
      // Fail before dispatch if durable same-tab recovery cannot be recorded.
      window.sessionStorage.setItem(key, JSON.stringify(operation));
      try {
        try { await scopedRequest(path, scoped, method, { ...body, operation_id: operation.id }); }
        catch { /* even HTTP 409 needs the matching durable rejected receipt */ }
        if (scoped.aborted) throw new OperationUnresolved();
        const result = await receipt(operation, scoped);
        if (scoped.aborted || (result.status !== 'applied' && result.status !== 'rejected')) throw new OperationUnresolved();
        clear(operation);
        if (result.status === 'rejected') throw new OperationRejected();
        return result;
      } catch (cause) {
        if (cause instanceof OperationRejected) throw cause;
        throw new OperationUnresolved();
      }
    });
  }
  // Separate diagnostic journal: persist only UUID, opaque commitments and
  // the attempted flag, never credentials or private selection fields.
  type Diagnostic = { id: string; scope?: string; budget?: string; attempted: boolean;
    selection?: string; preference?: string; blocked?: boolean; funding?: ModelTestFunding; routine?: boolean };
  const diagnosticKey = (slot: PMTSlot, scope?: string) => {
    if (scope !== undefined && !/^[a-f0-9]{64}$/.test(scope)) throw new OperationUnresolved();
    return 'sigma.model-test.' + epoch + '.' + slot + (scope === undefined ? '' : '.' + scope);
  };
  function diagnostic(slot: PMTSlot, scope?: string): Diagnostic | null {
    const raw = window.sessionStorage.getItem(diagnosticKey(slot, scope));
    if (!raw) return null;
    const value: unknown = JSON.parse(raw);
    if (!record(value) || typeof value.id !== 'string'
      || !/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/.test(value.id)
      || typeof value.attempted !== 'boolean'
      || (value.scope === undefined) !== (value.budget === undefined)
      || (value.scope !== undefined && (typeof value.scope !== 'string' || !/^[a-f0-9]{64}$/.test(value.scope)))
      || (value.budget !== undefined && (typeof value.budget !== 'string' || !/^[a-f0-9]{64}$/.test(value.budget)))
      || (value.selection !== undefined && typeof value.selection !== 'string')
      || (value.preference !== undefined && typeof value.preference !== 'string')
      || (value.blocked !== undefined && typeof value.blocked !== 'boolean')
      || (value.routine !== undefined && typeof value.routine !== 'boolean')
      || (value.funding !== undefined && value.funding !== 'personal' && value.funding !== 'sponsored' && value.funding !== 'google_project')
      || (value.funding !== undefined && !value.scope)
      || (value.attempted && !value.scope)) throw new OperationUnresolved();
    return value as unknown as Diagnostic;
  }
  function storeDiagnostic(slot: PMTSlot, scope: string, value: Diagnostic) {
    window.sessionStorage.setItem(diagnosticKey(slot, scope), JSON.stringify(value));
  }
  function diagnosticsForStatus(slot: PMTSlot, scope: string, selection: string, preference: string, funding: ModelTestFunding | null) {
    const entries: { saved: Diagnostic; storageScope?: string }[] = [];
    const scoped = diagnostic(slot, scope);
    if (scoped?.attempted) entries.push({ saved: scoped, storageScope: scope });
    const legacy = diagnostic(slot);
    if (!legacy || (legacy.funding ?? 'google_project') !== funding) return entries;
    const exact = legacy.selection === selection && legacy.preference === preference;
    if (!scoped && exact) {
      // Only the exact revision pair establishes a legacy record's scope.
      storeDiagnostic(slot, scope, legacy);
      window.sessionStorage.removeItem(diagnosticKey(slot));
      if (legacy.attempted) entries.push({ saved: legacy, storageScope: scope });
    } else if (legacy.attempted) {
      // Revision changes are NOT proof of different payer/PMT. Reconcile
      // potentially submitted legacy work in place before any fresh preview.
      // Do not attach an ambiguous old UUID to the current scoped key.
      entries.push({ saved: legacy });
    }
    return entries;
  }
  function modelTestId(slot: PMTSlot, selection: string, preference: string, scope: string, routine = false): string {
    const saved = diagnostic(slot, scope);
    // A previous possible physical send can only be reconciled by original GET.
    if (saved?.attempted) throw new OperationUnresolved();
    // A new explicit click may replace a conclusively unsubmitted preview.
    // Preserve an unresolved preview ID across timeout/reopen.
    if (saved && (saved.routine ?? false) === routine && !saved.blocked && (!saved.scope
      || (saved.selection === selection && saved.preference === preference))) return saved.id;
    const id = crypto.randomUUID();
    storeDiagnostic(slot, scope, { id, attempted: false, routine });
    return id;
  }
  function finishDiagnostic(slot: PMTSlot, id: string, scope?: string) {
    if (diagnostic(slot, scope)?.id !== id) throw new OperationUnresolved();
    window.sessionStorage.removeItem(diagnosticKey(slot, scope));
  }
  function bindPreview(preview: ModelTestPreview, signal: AbortSignal, scope: string): ModelTestPreview {
    const saved = diagnostic(preview.slot, scope);
    if (signal.aborted || !saved || saved.id !== preview.operation_id
      || (saved.scope !== undefined && (saved.scope !== preview.scope_commitment || saved.budget !== preview.budget_commitment
        || (saved.funding ?? 'google_project') !== preview.funding))) throw new OperationUnresolved();
    storeDiagnostic(preview.slot, scope, { ...saved, scope: preview.scope_commitment, budget: preview.budget_commitment,
      selection: preview.selection_revision, preference: preview.preference_revision, funding: preview.funding,
      blocked: !saved.attempted && !modelTestCanExecute(preview) });
    return { ...preview, client_execution_attempted: saved.attempted };
  }
  function markDiagnosticAttempt(preview: ModelTestPreview, scope: string) {
    const saved = diagnostic(preview.slot, scope);
    if (!saved || saved.attempted || saved.id !== preview.operation_id
      || saved.scope !== preview.scope_commitment || saved.budget !== preview.budget_commitment
      || (saved.funding ?? 'google_project') !== preview.funding) throw new OperationUnresolved();
    storeDiagnostic(preview.slot, scope, { ...saved, attempted: true, blocked: false });
  }
  return { pending, reconcile, execute, modelTestId, diagnosticsForStatus, bindPreview, markDiagnosticAttempt, finishDiagnostic };
}
function createProviderTransport(journal: ReturnType<typeof createOperationJournal>, fence: ProviderSessionFence, registeredDisconnect: boolean, allowSetup = false): ProviderUiTransport {
const request = sessionRequest(fence);
const post = (path: string, body: object, signal?: AbortSignal) => request(path, signal, 'POST', body);
const read = (path: string, body: object, signal: AbortSignal) => geminiRead(() => post(path, body, signal), signal);
async function inventory(signal: AbortSignal) { return inventoryValue(await request('providers', signal)); }
const slotBody = (slot: PMTSlot) => slot === 'secondary' ? { slot } : {};
const slotQuery = (slot: PMTSlot) => slot === 'secondary' ? '?slot=secondary' : '';
return {
  inventory,
  ...(allowSetup ? { setupGeminiRequest: createGeminiSetupRequest(fence) } : {}),
  reconcile: journal.reconcile,
  async geminiConnectionCheck(slot, signal) {
    return fence.run(signal, async scoped => {
      const id = crypto.randomUUID();
      const query = new URLSearchParams({ slot, operation_id: id });
      const path = 'providers/model-test/check?' + query;
      // Metadata is read-only: retry a transient network failure once.
      let value: unknown;
      try { value = await request(path, scoped, 'POST'); }
      catch (cause) {
        if (scoped.aborted || !(cause instanceof TypeError || (cause instanceof ProviderRequestError
          && [502, 503, 504].includes(cause.status ?? 0)))) throw cause;
        await wait(scoped);
        value = await request(path, scoped, 'POST');
      }
      return geminiConnectionCheckValue(value, slot, id);
    });
  },
  async modelTestPreview(slot, signal, selectionRevision, preferenceRevision, diagnosticScope, routine = false) {
    return fence.run(signal, async scoped => {
      const id = journal.modelTestId(slot, selectionRevision, preferenceRevision, diagnosticScope, routine);
      const query = new URLSearchParams({ slot, operation_id: id, ...(routine ? {routine: 'true'} : {}) });
      const path = 'providers/model-test/preview?' + query;
      let value: unknown;
      try { value = await request(path, scoped, 'POST'); }
      catch (cause) {
        // Preview does not dispatch or reserve. Retrying it is safe, but the
        // execute POST below always preserves the exact original attempt.
        if (!routine || scoped.aborted || !(cause instanceof TypeError || (cause instanceof ProviderRequestError
          && [502, 503, 504].includes(cause.status ?? 0)))) throw cause;
        await wait(scoped);
        value = await request(path, scoped, 'POST');
      }
      return journal.bindPreview(modelTestPreviewValue(value, slot, id), scoped, diagnosticScope);
    });
  },
  async modelTestStatus(slot, signal, selectionRevision, preferenceRevision, currentFunding, diagnosticScope, automatic = false, freshRejected = false) {
    return fence.run(signal, async scoped => {
      for (const { saved, storageScope } of journal.diagnosticsForStatus(slot, diagnosticScope, selectionRevision, preferenceRevision, currentFunding)) {
        // Legacy journals predate the funding discriminator and could only be Gemini.
        const funding = saved.funding ?? 'google_project';
        let result;
        try {
          result = modelTestStatusValue(await request('providers/model-test/status/' + encodeURIComponent(saved.id), scoped), slot, saved.id, funding);
        } catch (cause) {
          // A legacy entry cannot be linked to this configuration. A new
          // explicit click may start its own scoped operation; never replay
          // the older UUID or release its uncertain ledger hold.
          if (storageScope === undefined && !automatic && !scoped.aborted && cause instanceof ProviderRequestError && cause.status === 404) continue;
          throw cause;
        }
        scoped.throwIfAborted();
        // A scoped journal already identifies the exact payer, model,
        // effort, effective mode and key generation. Preference revisions
        // alone (e.g. a Pro preference with unchanged effective mode) are
        // not a different diagnostic configuration.
        const matches = storageScope === diagnosticScope && funding === currentFunding;
        if (modelTestSettled(result)) {
          // Release only proven settlement. If revisions changed, the old
          // result cannot verify this selection. Check any remaining original
          // before starting a fresh test.
          journal.finishDiagnostic(slot, saved.id, storageScope);
          if (matches) return result;
          continue;
        }
        if (saved.routine && modelTestRejected(result)) {
          // The server retains the original liability. Retire only this
          // client record; another explicit click is a separate operation.
          journal.finishDiagnostic(slot, saved.id, storageScope);
          if (matches && !freshRejected) return result;
          continue;
        }
        if (!matches) {
          if (!automatic && storageScope === undefined) continue;
          throw new ModelTestRequestError('previous_selection');
        }
        return result;
      }
      return null;
    });
  },
  async modelTestExecute(preview, signal, diagnosticScope) {
    return fence.run(signal, async scoped => {
      const body = modelTestConsentBody(preview);
      if (scoped.aborted) throw new OperationUnresolved();
      // Record before POST. Never resend after a timeout, close or ambiguous error.
      journal.markDiagnosticAttempt(preview, diagnosticScope);
      const result = modelTestStatusValue(await post('providers/model-test/execute', body, scoped), preview.slot, preview.operation_id, preview.funding);
      scoped.throwIfAborted();
      // A received, verified terminal result is settled, not an unresolved
      // attempt. Another explicit Test model click must test present access.
      if (modelTestSettled(result) || (preview.transport === 'gemini' && preview.routine && modelTestRejected(result))) journal.finishDiagnostic(preview.slot, preview.operation_id, diagnosticScope);
      return result;
    });
  },
  async apiKeyStatus(signal) {
    return apiKeyStatusValue(await request('providers/api-key', signal));
  },
  async configureApiKey(key, revision, keyRevision, signal) {
    // No operation journal, localStorage, retries or response echo of the key.
    // A failed response is ambiguous: reopen/refresh status before a new CAS.
    return apiKeyStatusValue(await request('providers/api-key', signal, 'PUT', {
      key, expected_revision: revision, expected_key_revision: keyRevision,
    }));
  },
  async select(connectionId, revision, signal, enabled = true, slot = 'primary') {
    await journal.execute('providers', 'providers/select', {
      connection_id: connectionId, expected_revision: revision, ...slotBody(slot), ...(enabled ? {} : { model_selection_enabled: false }),
    }, signal);
    try { return await inventory(signal); } catch { throw new OperationAppliedReadUnavailable(); }
  },
  async swap(body, signal) {
    await journal.execute('providers', 'providers/swap', body, signal);
    try { return await inventory(signal); } catch { throw new OperationAppliedReadUnavailable(); }
  },
  async beginPersonal() {
    const value = await post('personal/stage/start', {});
    if (!record(value) || typeof value.attempt_id !== 'string' || typeof value.authorization_url !== 'string') throw new ProviderRequestError();
    return { attempt_id: value.attempt_id, authorization_url: value.authorization_url };
  },
  async waitPersonal(attemptId, signal, onPending) {
    const deadline = AbortSignal.any([signal, AbortSignal.timeout(310_000)]);
    try {
      for (let i = 0; i < 360; i += 1) {
        deadline.throwIfAborted();
        const bounded = AbortSignal.any([deadline, AbortSignal.timeout(15_000)]);
        const value = await post('personal/stage/status', { attempt_id: attemptId }, bounded);
        bounded.throwIfAborted();
        if (!record(value)) throw new ProviderRequestError();
        if (value.status === 'authorizing') { await wait(deadline); continue; }
        if (value.status !== 'account_selection') throw new PersonalAuthorizationError(personalAuthorizationMessage(value.status, value.diagnostic_code));
        if (typeof value.pending_id !== 'string' || !value.pending_id || typeof value.account_label !== 'string') throw new ProviderRequestError();
        onPending(value.pending_id);
        return { pending_id: value.pending_id, account_label: value.account_label };
      }
    } catch (cause) {
      if (signal.aborted || cause instanceof PersonalAuthorizationError) throw cause;
      if (cause instanceof ProviderRequestError && cause.status === 400) throw new PersonalAuthorizationError(personalAuthorizationMessage('expired'));
      throw new PersonalAuthorizationError(personalAuthorizationMessage('timeout'));
    }
    throw new PersonalAuthorizationError(personalAuthorizationMessage('timeout'));
  },
  async cancelPersonal(id, kind) {
    const result = await post('personal/stage/cancel', kind === 'pending' ? { pending_id: id } : { attempt_id: id });
    if (!record(result) || result.cancelled !== true) throw new ProviderRequestError();
  },
  async commitPersonal(pendingId, revision, signal, slot = 'primary') {
    const receipt = await journal.execute('providers', 'personal/stage/commit-selection', {
      pending_id: pendingId, expected_revision: revision, ...slotBody(slot),
    }, signal);
    if (!receipt.connection_id) throw new GeminiConfirmationUncertain();
    try { return await inventory(signal); } catch { throw new OperationAppliedReadUnavailable(); }
  },
  async verifyGemini(pendingId, projectId, signal) {
    const result = await read('gemini/verify', { pending_id: pendingId, project_id: projectId, location: 'global' }, signal);
    if (!record(result) || result.project_id !== projectId || result.location !== 'global'
      || !record(result.validation) || result.validation.iam !== 'verified'
      || result.validation.inference !== 'unverified'
      || !['enabled', 'unknown'].includes(String(result.validation.vertex_api))
      || !['enabled', 'unknown'].includes(String(result.validation.billing))) throw new ProviderRequestError();
    return true;
  },
  async catalogGemini(pendingId, projectId, signal) {
    const value = await read('gemini/catalog', {pending_id: pendingId, project_id: projectId, location: 'global'}, signal);
    if (!record(value) || value.project_id !== projectId || value.location !== 'global' || !Array.isArray(value.models)) throw new GeminiRequestError(undefined, {code: 'catalog_unavailable'}, 'Gemini model discovery');
    const catalog = catalogValue({connection_id: pendingId, revision: 'pending', selected_model_id: null, selected_thinking_id: null, models: value.models.map(m => record(m) ? {...m, availability: 'available'} : m)}, pendingId);
    if (!catalog.models.length || new Set(catalog.models.map(m => m.id)).size !== catalog.models.length || catalog.models.some(m => !m.efforts.length || new Set(m.efforts.map(e => e.id)).size !== m.efforts.length)) throw new GeminiRequestError(undefined, {code: 'catalog_unavailable'}, 'Gemini model discovery');
    return catalog.models;
  },
  async commitGemini(pendingId, projectId, revision, signal, slot = 'primary', pair) {
    const receipt = await journal.execute('providers', 'gemini/commit-selection', {
      pending_id: pendingId, project_id: projectId, location: 'global', expected_revision: revision, ...slotBody(slot), ...pair,
    }, signal);
    if (!receipt.connection_id) throw new GeminiConfirmationUncertain();
    try { return await inventory(signal); } catch { throw new OperationAppliedReadUnavailable(); }
  },
  async beginGemini(signal) {
    let value: unknown;
    try { value = await post('gemini/start', {}); }
    catch (cause) {
      if (!(cause instanceof GeminiRequestError) || cause.status !== 409 || cause.code !== 'busy') throw cause;
      value = await read('gemini/resume', {}, signal);
    }
    if (record(value) && typeof value.pending_id === 'string' && typeof value.account_label === 'string') {
      return { attempt_id: value.pending_id, authorization_url: '', resumed: true };
    }
    if (!record(value) || typeof value.attempt_id !== 'string' || typeof value.authorization_url !== 'string') throw new GeminiRequestError(409, {code: 'busy'}, 'Google authorization start');
    return { attempt_id: value.attempt_id, authorization_url: value.authorization_url };
  },
  async waitGemini(attemptId, signal, onPending, resumed = false) {
    for (let i = 0; i < 360; i += 1) {
      signal.throwIfAborted();
      const value = resumed ? await read('gemini/resume', {}, signal) : await read('gemini/status', { attempt_id: attemptId }, signal);
      if (!record(value)) throw new GeminiRequestError(undefined, {code: 'response_invalid'}, 'Google authorization callback');
      if (value.status === 'authorizing') { await wait(signal); continue; }
      if ((!resumed && value.status !== 'project_selection') || typeof value.pending_id !== 'string' || typeof value.account_label !== 'string') throw new GeminiRequestError(undefined, {code: value.error_code ?? 'confirmation_expired', diagnostic: value.diagnostic}, 'Google authorization callback');
      const pendingId = value.pending_id, accountLabel = value.account_label;
      if (resumed && pendingId !== attemptId) throw new GeminiRequestError(undefined, {code: 'confirmation_expired'}, 'Google authorization recovery');
      onPending(pendingId);
      const result = await read('gemini/projects', { pending_id: pendingId }, signal);
      try { return parseProjectDiscovery(pendingId, accountLabel, result); }
      catch { throw new GeminiRequestError(undefined, {code: 'response_invalid'}, 'Google project discovery'); }
    }
    throw new GeminiRequestError(undefined, {code: 'confirmation_expired'}, 'Google authorization callback');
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
  async disconnectGemini(connectionId, revision, signal) {
    await journal.execute('gemini', 'gemini/disconnect', geminiDisconnectBody(connectionId, revision, registeredDisconnect), signal);
    try { return await inventory(signal); } catch { throw new OperationAppliedReadUnavailable(); }
  },
  async catalog(connectionId, signal, slot = 'primary') {
    return catalogValue(await request('providers/' + encodeURIComponent(connectionId) + '/models' + slotQuery(slot), signal), connectionId);
  },
  async saveModel(connectionId, revision, modelId, thinkingId, signal, slot = 'primary', selectionRevision, modeId, preferPro) {
    const path = 'providers/' + encodeURIComponent(connectionId);
    await journal.execute('providers', path + '/preferences', {
      expected_revision: revision, model_id: modelId, thinking_id: thinkingId, ...slotBody(slot),
      ...(selectionRevision ? {expected_selection_revision: selectionRevision} : {}),
      ...(modeId !== undefined ? {mode_id: modeId} : {}),
      ...(preferPro !== undefined ? {prefer_pro: preferPro} : {}),
    }, signal, 'PUT');
    try {
      const catalog = catalogValue(await request(path + '/models' + slotQuery(slot), signal), connectionId);
      if (modeId !== undefined && catalog.selected_mode_id !== modeId) throw new ProviderRequestError();
      if (preferPro !== undefined && catalog.prefer_pro !== preferPro) throw new ProviderRequestError();
      return catalog;
    } catch { throw new OperationAppliedReadUnavailable(); }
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
  // One scope per generation/capability lifetime. Do not key the whole
  // application subtree: only provider state and its async work are replaced.
  const session = useMemo(() => ({
    fence: createProviderSessionFence(),
    active: null as AbortController | null,
    mutation: null as AbortController | null,
  }), [sessionGeneration, enabled, supported, registrationReady, capability, connectorAvailable]);
  const journal = useMemo(() => createOperationJournal(sessionGeneration ?? 'unavailable', session.fence), [sessionGeneration, session]);
  const registeredDisconnect = capability === 2 && registrationReady === true;
  const transport = useMemo(() => createProviderTransport(journal, session.fence, registeredDisconnect), [journal, session, registeredDisconnect]);
  // Independent setup receipts cannot be confused with earlier registered
  // provider selection receipts. Never journal an unverified browser.
  const geminiSetupTransport = useMemo(() => sessionGeneration && enabled && registrationReady !== true
    ? createProviderTransport(createOperationJournal(sessionGeneration + '.gemini-setup', session.fence), session.fence, false, true)
    : undefined, [sessionGeneration, enabled, registrationReady, session]);
  const legacy = capability !== 2 && (!enabled || capability === undefined);
  const initialState = useMemo(() => ({ session, inventory: null as Inventory | null, stale: true, busy: false, uncertain: false }), [session]);
  const [saved, setSaved] = useState(initialState);
  // Hide a previous generation's snapshot immediately, before effects run.
  const state = saved.session === session ? saved : initialState;
  const update = useCallback((patch: Partial<Omit<typeof initialState, 'session'>>) => {
    if (!session.fence.isActive()) return;
    setSaved(prev => prev.session === session && session.fence.isActive() ? { ...prev, ...patch } : prev);
  }, [session]);
  useLayoutEffect(() => {
    session.fence.activate();
    setSaved(initialState);
    return () => {
      // Retire before aborting: a late continuation or old dialog cleanup
      // must not start work using the replacement browser session.
      session.fence.deactivate();
      session.active?.abort(); session.active = null;
      session.mutation?.abort(); session.mutation = null;
    };
  }, [session, initialState]);
  const refresh = useCallback(async () => {
    if (!supported || !session.fence.isActive() || session.mutation) return;
    session.active?.abort();
    const controller = new AbortController(); session.active = controller;
    try {
      if (journal.pending()) {
        update({ uncertain: true, stale: true });
        await journal.reconcile(controller.signal);
      }
      const next = await transport.inventory(controller.signal);
      if (!controller.signal.aborted && session.active === controller && !session.mutation) update({ inventory: next, stale: false, uncertain: false });
    } catch {
      if (!controller.signal.aborted && session.active === controller) {
        let uncertain = true;
        try { uncertain = !!journal.pending(); } catch { /* journal unreadable */ }
        update({ stale: true, uncertain });
      }
    }
    finally { if (session.active === controller) session.active = null; }
  }, [supported, journal, transport, session, update]);
  const mutate = useCallback(async (action: (signal: AbortSignal) => Promise<unknown>) => {
    if (!supported || !session.fence.isActive() || session.mutation || journal.pending()) throw new OperationUnresolved();
    session.active?.abort(); session.active = null;
    const controller = new AbortController(); session.mutation = controller; update({ busy: true });
    let failure: unknown;
    try { await action(controller.signal); }
    catch (cause) { failure = cause; }
    try {
      if (controller.signal.aborted || !session.fence.isActive()) throw new OperationUnresolved();
      if (journal.pending()) {
        update({ uncertain: true, stale: true });
        throw new OperationUnresolved();
      }
      const next = await transport.inventory(controller.signal);
      if (!controller.signal.aborted && session.mutation === controller) update({ inventory: next, stale: false, uncertain: false });
    } catch (cause) {
      if (!controller.signal.aborted && session.mutation === controller) update({ stale: true });
      failure ??= cause;
    } finally { if (session.mutation === controller) { session.mutation = null; update({ busy: false }); } }
    if (failure) throw failure;
    if (controller.signal.aborted || !session.fence.isActive()) throw new OperationUnresolved();
  }, [supported, journal, transport, session, update]);
  useEffect(() => {
    if (supported) void refresh();
    const onRefresh = () => { void refresh(); };
    window.addEventListener('sigma-provider-inventory-refresh', onRefresh);
    return () => { session.active?.abort(); window.removeEventListener('sigma-provider-inventory-refresh', onRefresh); };
  }, [supported, refresh, legacyRevision, session]);
  return <ProviderContext.Provider value={{ inventory: supported ? state.inventory : null, stale: !legacy && (!supported || state.stale), legacy, signedOut, busy: state.busy, uncertain: state.uncertain, transport, geminiSetupTransport, refresh, mutate, connectorAvailable, connectorSetupMissing: Array.isArray(connectorSetupMissing) ? connectorSetupMissing.filter(x => typeof x === 'string') : [], registrationReady }}>{children}</ProviderContext.Provider>;
}
