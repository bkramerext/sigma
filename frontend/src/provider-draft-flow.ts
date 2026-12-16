/** UI-only transition fence for the staged provider dialog (#1586).
 * No network, persistence, credential values or inference authority.
 * Adapt the eventual server DTO into this projection, not the reverse.
 */
import type { PMTSlot } from './provider-ui-contract';

export type DraftStep = 'provider' | 'method' | 'account' | 'key' | 'project'
  | 'catalog' | 'model' | 'thinking' | 'mode' | 'test' | 'commit' | 'complete';
export type DraftAction = 'choose' | 'authorize' | 'verify' | 'test' | 'commit'
  | 'back' | 'status';
type TestState = 'not_tested' | 'unavailable' | 'unsubmitted' | 'unknown' | 'verified';

/** Safe projection of server-owned state. "verified" must represent an
 * original physical response and reviewed settlement, not catalog evidence.
 * This is not a wire schema or an authorization decision.
 */
export type DraftView = {
  id: string;
  revision: string;
  slot: PMTSlot;
  step: DraftStep;
  allowed: readonly DraftAction[];
  test: TestState;
  original?: string;
  published: boolean;
};

export type DraftRequest = {
  serial: number;
  id: string;
  revision: string;
  slot: PMTSlot;
  action: DraftAction;
  original?: string;
};

export type DraftFlow = {
  view: DraftView;
  serial: number;
  pending?: DraftRequest;
  error?: { message: string; retry: DraftAction | null };
  // A possibly submitted test or commit requires authoritative status.
  recover?: DraftRequest;
  retired: boolean;
};

export function openDraft(view: DraftView): DraftFlow {
  return {view, serial: 0, retired: false};
}

export function draftActions(flow: DraftFlow): readonly DraftAction[] {
  if (flow.retired || flow.view.published || flow.pending) return [];
  if (flow.recover || flow.view.test === 'unknown') {
    return flow.view.allowed.filter(action => action === 'status');
  }
  return flow.view.allowed.filter(action => {
    if (action === 'commit') return flow.view.step === 'commit'
      && flow.view.test === 'verified' && !!flow.view.original;
    if (action === 'test') return flow.view.step === 'test'
      && !!flow.view.original && (flow.view.test === 'not_tested' || flow.view.test === 'unsubmitted');
    return action !== 'status' || !!flow.view.original;
  });
}

export function beginDraftAction(flow: DraftFlow, action: DraftAction): DraftFlow {
  if (!draftActions(flow).includes(action)) return flow;
  const serial = flow.serial + 1;
  const pending: DraftRequest = {
    serial, id: flow.view.id, revision: flow.view.revision, slot: flow.view.slot, action,
    original: flow.recover?.original ?? flow.view.original,
  };
  return {...flow, serial, pending, error: undefined};
}

/** Back may interrupt nonmutating work. The caller aborts that request and
 * performs the server-authorized Back/cancel action with the current revision.
 * Never interrupt a possible test or commit and then issue another write.
 */
export function interruptDraftRead(flow: DraftFlow): DraftFlow {
  if (!flow.pending || flow.pending.action !== 'verify') return flow;
  return {...flow, serial: flow.serial + 1, pending: undefined, error: undefined};
}

function matches(flow: DraftFlow, request: DraftRequest): boolean {
  const pending = flow.pending;
  return !flow.retired && !!pending && pending.serial === request.serial
    && pending.id === request.id && pending.revision === request.revision
    && pending.slot === request.slot && pending.action === request.action
    && pending.original === request.original;
}

export function acceptDraftView(flow: DraftFlow, request: DraftRequest, view: DraftView): DraftFlow {
  if (!matches(flow, request) || view.id !== request.id || view.slot !== request.slot) return flow;
  // A server response to a metadata or Back action cannot publish a draft or
  // assert a fresh physical result. Only an exact original test/status can.
  const canPublish = request.action === 'commit'
    || (request.action === 'status' && flow.recover?.action === 'commit');
  if (view.published && (!canPublish || view.step !== 'complete'
    || view.test !== 'verified' || !request.original || view.original !== request.original)) return flow;
  if (view.step === 'complete' && !view.published) return flow;
  if (request.action === 'back' && (view.test === 'verified' || view.test === 'unknown')) return flow;
  if (view.test === 'verified') {
    if (!view.original) return flow;
    if (view.original !== request.original) return flow;
    if (request.action !== 'test' && request.action !== 'status'
      && flow.view.test !== 'verified') return flow;
  }
  // Status for an uncertain send must refer to its original operation, never
  // turn a different successful test into proof for the current draft.
  if ((request.action === 'test' || request.action === 'status')
    && request.original && view.original !== request.original) return flow;
  const recover = view.test === 'unknown' || (flow.recover?.action === 'commit' && !view.published)
    ? flow.recover ?? {...request, original: view.original}
    : undefined;
  return {...flow, view, pending: undefined, error: undefined, recover};
}

/** Ambiguous send errors preserve a recovery obligation, not a new test.
 * original is an opaque server operation handle, never a credential.
 */
export function failDraftAction(
  flow: DraftFlow, request: DraftRequest, message: string,
  outcome: 'not_sent' | 'unknown' = 'unknown',
): DraftFlow {
  if (!matches(flow, request)) return flow;
  const possibleSend = outcome === 'unknown'
    && (request.action === 'test' || request.action === 'commit');
  const recover = flow.recover ?? (possibleSend ? request : undefined);
  const retry = recover ? 'status' : request.action;
  return {...flow, pending: undefined, recover, error: {message, retry}};
}

export function dismissDraftError(flow: DraftFlow): DraftFlow {
  return {...flow, error: undefined};
}

export function retryDraftAction(flow: DraftFlow): DraftFlow {
  const action = flow.error?.retry;
  return action ? beginDraftAction(flow, action) : flow;
}

/** Close retires all async callbacks. The server owns expiry, cancellation,
 * original receipts and settlement; retiring UI never releases a hold.
 */
export function retireDraft(flow: DraftFlow): DraftFlow {
  const pending = flow.pending;
  const recover = flow.recover ?? (pending?.action === 'test' || pending?.action === 'commit' ? pending : undefined);
  return {...flow, serial: flow.serial + 1, retired: true, pending: undefined, error: undefined, recover};
}
