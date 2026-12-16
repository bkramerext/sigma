/** Adapter for the CURRENT unmounted provider_key_draft._project contract.
 * Deliberately rejects new execution/publication states until their real
 * durable receipt/status contract is integrated. No wire request or route.
 */
import type { DraftView, DraftAction, DraftRecovery } from './provider-draft-flow';
type KeyDraftStep = 'model_selection' | 'test_unavailable' | 'cancelled' | 'expired' | 'stale' | 'committed';

export type KeyDraftProjection = {
  view: DraftView;
  step: KeyDraftStep;
  connectionId: string;
  credentialConfigured: boolean;
  model: string | null;
  effort: string | null;
  publication: 'none' | 'unknown' | 'rejected' | 'applied';
};

const steps = {
  model_selection: ['choose_model', 'cancel'],
  test_unavailable: ['back', 'cancel'],
  cancelled: [],
  expired: [],
  stale: [],
  committed: [],
} as const;

const fields = new Set(['draft_id', 'revision', 'slot', 'connection_id', 'operation_id', 'step',
  'actions', 'credential_configured', 'generation_verified', 'committed', 'execution_available',
  'model', 'effort', 'mode', 'maximum_reviewed_liability_usd', 'recovery', 'commit_policy', 'publication_receipt', 'expires_at']);

const record = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value);
const text = (value: unknown): value is string => typeof value === 'string' && value.length > 0;
const nullableText = (value: unknown): value is string | null => value === null || text(value);

export function projectKeyDraft(value: unknown): KeyDraftProjection {
  if (!record(value) || !text(value.step) || !Object.prototype.hasOwnProperty.call(steps, value.step)
    || Object.keys(value).some(key => !fields.has(key))
    || !text(value.draft_id) || !text(value.revision) || !text(value.connection_id)
    || !text(value.operation_id) || (value.slot !== 'primary' && value.slot !== 'secondary')
    || value.mode !== 'standard' || value.commit_policy !== 'none'
    || value.execution_available !== false
    || typeof value.expires_at !== 'number' || !Number.isFinite(value.expires_at) || value.expires_at <= 0
    || !nullableText(value.model) || !nullableText(value.effort)
    || !(value.maximum_reviewed_liability_usd === null
      || (typeof value.maximum_reviewed_liability_usd === 'string' && /^\d+(\.\d+)?$/.test(value.maximum_reviewed_liability_usd)))) {
    throw new Error('Unsupported provider draft status.');
  }
  const step = value.step as KeyDraftStep;
  const committed = step === 'committed';
  if (value.generation_verified !== committed || value.committed !== committed)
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
  if ((committed && recovery) || (publication !== 'none' && publication !== 'applied' && !recovery))
    throw new Error('Inconsistent provider draft publication recovery.');
  const expected = recovery ? steps[step].filter(action => action === 'cancel') : steps[step];
  if (!Array.isArray(value.actions) || value.actions.length !== expected.length
    || !expected.every(action => value.actions instanceof Array && value.actions.includes(action))) {
    throw new Error('Unsupported provider draft actions.');
  }
  const active = step === 'model_selection' || step === 'test_unavailable';
  if (value.credential_configured !== active
    || (step === 'model_selection' && (value.model !== null || value.effort !== null))
    || ((step === 'test_unavailable' || committed) && (!text(value.model) || !text(value.effort)))) {
    throw new Error('Inconsistent provider draft status.');
  }
  const allowed: DraftAction[] = recovery ? ['status'] : step === 'model_selection' ? ['choose', 'cancel']
    : step === 'test_unavailable' ? ['back', 'cancel'] : [];
  return {
    step, connectionId: value.connection_id, credentialConfigured: active,
    model: value.model, effort: value.effort, publication,
    view: {
      id: value.draft_id, revision: value.revision, slot: value.slot as DraftView['slot'],
      step: committed ? 'complete' : step === 'model_selection' ? 'model' : step === 'test_unavailable' ? 'test' : 'retired',
      allowed, test: committed ? 'verified' : recovery ? 'unknown' : step === 'test_unavailable' ? 'unavailable' : 'not_tested',
      original: value.operation_id, published: committed, expired: step === 'expired',
      // Status-only until the original ledger settlement is exposed.
      recovery, commitPolicy: 'none',
    },
  };
}

/** Read-only original ledger observation. It NEVER creates a commit action,
 * even if the physical receipt is verified. A fresh server draft projection
 * must separately authorize publication under its current fences.
 */
export function originalKeyDraftResult(value: unknown, expectedOperation: string): 'unknown' | 'model_responded' {
  if (!record(value) || !text(expectedOperation) || value.operation_id !== expectedOperation)
    throw new Error('Original provider draft result did not match.');
  if (value.status === 'unknown' && Object.keys(value).length === 2) return 'unknown';
  if (value.status === 'model_responded' && value.physical_receipt_verified === true
    && Object.keys(value).length === 3) return 'model_responded';
  throw new Error('Unsupported original provider draft result.');
}
