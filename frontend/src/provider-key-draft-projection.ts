/** Adapter for the CURRENT unmounted provider_key_draft._project contract.
 * Deliberately rejects new execution/publication states until their real
 * durable receipt/status contract is integrated. No wire request or route.
 */
import type { DraftView, DraftAction, DraftRecovery } from './provider-draft-flow';
type KeyDraftStep = 'model_selection' | 'test_unavailable' | 'cancelled' | 'expired' | 'stale' | 'committed' | 'commit_ready';

export type KeyDraftProjection = {
  view: DraftView;
  step: KeyDraftStep;
  connectionId: string;
  credentialConfigured: boolean;
  model: string | null;
  effort: string | null;
  publication: 'none' | 'unknown' | 'rejected' | 'applied';
  originalStatus?: OriginalStatus;
  expiresAt: number;
};

const steps = {
  model_selection: ['choose_model', 'cancel'],
  test_unavailable: ['back', 'cancel'],
  cancelled: [],
  expired: [],
  stale: [],
  committed: [],
  commit_ready: ['commit', 'cancel'],
} as const;

const fields = new Set(['draft_id', 'revision', 'slot', 'connection_id', 'operation_id', 'step',
  'actions', 'credential_configured', 'generation_verified', 'committed', 'execution_available',
  'model', 'effort', 'mode', 'maximum_reviewed_liability_usd', 'recovery', 'commit_policy', 'publication_receipt', 'expires_at', 'original_status']);

const record = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value);
const text = (value: unknown): value is string => typeof value === 'string' && value.length > 0;
const nullableText = (value: unknown): value is string | null => value === null || text(value);

export function projectKeyDraft(value: unknown): KeyDraftProjection {
  if (!record(value) || !text(value.step) || !Object.prototype.hasOwnProperty.call(steps, value.step)
    || Object.keys(value).some(key => !fields.has(key))
    || !text(value.draft_id) || !text(value.revision) || !text(value.connection_id)
    || !text(value.operation_id) || (value.slot !== 'primary' && value.slot !== 'secondary')
    || value.mode !== 'standard'
    || (value.commit_policy !== 'none' && value.commit_policy !== 'automatic' && value.commit_policy !== 'retry_only')
    || value.execution_available !== false
    || typeof value.expires_at !== 'number' || !Number.isFinite(value.expires_at) || value.expires_at <= 0
    || !nullableText(value.model) || !nullableText(value.effort)
    || !(value.maximum_reviewed_liability_usd === null
      || (typeof value.maximum_reviewed_liability_usd === 'string' && /^\d+(\.\d+)?$/.test(value.maximum_reviewed_liability_usd)))) {
    throw new Error('Unsupported provider draft status.');
  }
  const step = value.step as KeyDraftStep;
  const committed = step === 'committed';
  const ready = step === 'commit_ready';
  const originalStatus = value.original_status === undefined ? undefined
    : originalKeyDraftResult(value.original_status, value.operation_id);
  const proven = originalStatus === 'model_responded';
  if (value.committed !== committed || typeof value.generation_verified !== 'boolean'
    || ((committed || ready) && !value.generation_verified)
    || (!committed && value.generation_verified && !proven)
    || (ready && !proven)
    || (ready ? value.commit_policy === 'none' : value.commit_policy !== 'none'))
    throw new Error('Inconsistent provider draft verification.');
  const receipt = value.publication_receipt;
  let publication: KeyDraftProjection['publication'] = 'none';
  if (receipt !== null) {
    if (!record(receipt) || receipt.operation_id !== value.operation_id
      || Object.keys(receipt).some(key => !['operation_id', 'status', 'revision', 'error_code', 'connection_id'].includes(key))
      || (receipt.status !== 'applied' && receipt.status !== 'unknown' && receipt.status !== 'rejected')
      || (receipt.revision !== undefined && !text(receipt.revision))
      || (receipt.error_code !== undefined && !text(receipt.error_code)))
      throw new Error('Unsupported provider draft publication receipt.');
    if (receipt.status === 'applied'
      ? (!committed || receipt.connection_id !== value.connection_id || !text(receipt.revision) || receipt.error_code !== undefined)
      : (committed || receipt.connection_id !== undefined))
      throw new Error('Inconsistent provider draft publication receipt.');
    publication = receipt.status;
  }
  if (committed !== (publication === 'applied'))
    throw new Error('Missing provider draft applied receipt.');
  let recovery: DraftRecovery | null = null;
  if (value.recovery !== null) {
    const candidate = value.recovery;
    if (!record(candidate) || Object.keys(candidate).length !== 3
      || candidate.phase !== 'test' || candidate.operation_id !== value.operation_id
      || !text(candidate.revision)) throw new Error('Unsupported provider draft recovery.');
    recovery = {action: 'test', original: value.operation_id, revision: candidate.revision};
  }
  if (((committed || ready) && recovery)
    || (!ready && publication !== 'none' && publication !== 'applied' && !recovery)
    || (ready && (value.commit_policy === 'automatic' ? publication !== 'none' : publication !== 'unknown')))
    throw new Error('Inconsistent provider draft publication recovery.');
  const expected = recovery ? steps[step].filter(action => action === 'cancel') : steps[step];
  if (!Array.isArray(value.actions) || value.actions.length !== expected.length
    || !expected.every(action => value.actions instanceof Array && value.actions.includes(action))) {
    throw new Error('Unsupported provider draft actions.');
  }
  const active = step === 'model_selection' || step === 'test_unavailable' || ready;
  if (value.credential_configured !== active
    || (step === 'model_selection' && (value.model !== null || value.effort !== null))
    || ((step === 'test_unavailable' || committed || ready) && (!text(value.model) || !text(value.effort)))) {
    throw new Error('Inconsistent provider draft status.');
  }
  const allowed: DraftAction[] = recovery ? ['status'] : ready ? ['commit', 'cancel'] : step === 'model_selection' ? ['choose', 'cancel']
    : step === 'test_unavailable' ? ['back', 'cancel'] : [];
  return {
    step, connectionId: value.connection_id, credentialConfigured: active,
    model: value.model, effort: value.effort, publication, originalStatus, expiresAt: value.expires_at,
    view: {
      id: value.draft_id, revision: value.revision, slot: value.slot as DraftView['slot'],
      step: committed ? 'complete' : ready ? 'commit' : step === 'model_selection' ? 'model' : step === 'test_unavailable' ? 'test' : 'retired',
      allowed, test: committed || ready ? 'verified' : recovery ? 'unknown' : step === 'test_unavailable' ? 'unavailable' : 'not_tested',
      original: value.operation_id, published: committed, expired: step === 'expired',
      recovery, commitPolicy: value.commit_policy,
    },
  };
}

/** Read-only original ledger observation. It NEVER creates a commit action,
 * even if the physical receipt is verified. A fresh server draft projection
 * must separately authorize publication under its current fences.
 */
export type OriginalStatus = 'unknown' | 'not_dispatched' | 'unknown_held' | 'response_not_verified' | 'model_responded';
export function originalKeyDraftResult(value: unknown, expectedOperation: string): OriginalStatus {
  if (!record(value) || !text(expectedOperation) || value.operation_id !== expectedOperation)
    throw new Error('Original provider draft result did not match.');
  if ((value.status === 'unknown' || value.status === 'not_dispatched' || value.status === 'unknown_held'
    || value.status === 'response_not_verified') && Object.keys(value).length === 2) return value.status;
  if (value.status === 'model_responded' && value.physical_receipt_verified === true
    && Object.keys(value).length === 3) return 'model_responded';
  throw new Error('Unsupported original provider draft result.');
}

/** Separate catalog/preview reads are bound to the request's captured draft
 * object by the caller. Neither metadata nor a preview can grant execution.
 */
export type DraftCatalog = {revision: string; saved_preference: {model_id: string; thinking_id: string; mode_id: 'standard' | 'pro' | null; compatible: boolean} | null; models: {id: string; label: string;
  efforts: {id: string; label: string}[]; availability: 'available' | 'unavailable' | 'temporarily_throttled'}[]};
export function projectDraftCatalog(value: unknown): DraftCatalog {
  if (!record(value) || Object.keys(value).length !== 3 || !text(value.revision) || !Array.isArray(value.models))
    throw new Error('Unsupported provider draft catalog.');
  const ids = new Set<string>();
  const models: DraftCatalog['models'] = [];
  for (const model of value.models) {
    if (!record(model) || Object.keys(model).length !== 4 || !text(model.id) || !text(model.label)
      || ids.has(model.id) || !Array.isArray(model.efforts)
      || (model.availability !== 'available' && model.availability !== 'unavailable' && model.availability !== 'temporarily_throttled'))
      throw new Error('Unsupported provider draft model.');
    ids.add(model.id);
    const efforts: {id: string; label: string}[] = [];
    for (const effort of model.efforts) {
      if (!record(effort) || Object.keys(effort).length !== 2 || !text(effort.id) || !text(effort.label)
        || efforts.some(old => old.id === effort.id)) throw new Error('Unsupported provider draft thinking.');
      efforts.push({id: effort.id, label: effort.label});
    }
    models.push({id: model.id, label: model.label, efforts, availability: model.availability});
  }
  const preference = value.saved_preference;
  let saved_preference: DraftCatalog['saved_preference'] = null;
  if (preference !== null) {
    if (!record(preference) || Object.keys(preference).length !== 4
      || !text(preference.model_id) || !text(preference.thinking_id)
      || (preference.mode_id !== null && preference.mode_id !== 'standard' && preference.mode_id !== 'pro')
      || typeof preference.compatible !== 'boolean')
      throw new Error('Unsupported provider draft saved preference.');
    const model = models.find(row => row.id === preference.model_id);
    if (preference.compatible && (!model || model.availability !== 'available'
      || !model.efforts.some(effort => effort.id === preference.thinking_id)
      || preference.mode_id === 'pro')) throw new Error('Inconsistent provider draft saved preference.');
    saved_preference = {model_id: preference.model_id, thinking_id: preference.thinking_id,
      mode_id: preference.mode_id, compatible: preference.compatible};
  }
  return {revision: value.revision, models, saved_preference};
}
export type DraftPreview = {revision: string; operationId: string; scopeCommitment: string;
  catalogRevision: string; maximumCost: string; executionAvailable: false};
export function projectDraftPreview(value: unknown, expectedOperation: string, expectedCatalog: string): DraftPreview {
  if (!record(value) || Object.keys(value).length !== 6 || !text(value.revision)
    || !text(expectedOperation) || value.operation_id !== expectedOperation
    || !text(expectedCatalog) || value.catalog_revision !== expectedCatalog
    || !text(value.scope_commitment) || !text(value.maximum_reviewed_liability_usd)
    || !/^\d+(\.\d+)?$/.test(value.maximum_reviewed_liability_usd) || value.execution_available !== false)
    throw new Error('Unsupported provider draft preview.');
  return {revision: value.revision, operationId: expectedOperation, catalogRevision: expectedCatalog,
    scopeCommitment: value.scope_commitment, maximumCost: value.maximum_reviewed_liability_usd, executionAvailable: false};
}
