/** UI-only transition fence for the staged provider dialog (#1586).
 * No network, persistence, credential values or inference authority.
 * Adapt the eventual server DTO into this projection, not the reverse.
 */
import type { PMTSlot } from './provider-ui-contract';

export type DraftStep = 'provider' | 'method' | 'account' | 'key' | 'project'
  | 'catalog' | 'model' | 'thinking' | 'mode' | 'test' | 'commit' | 'complete' | 'retired';
export type DraftAction = 'choose' | 'authorize' | 'verify' | 'test' | 'commit'
  | 'back' | 'status' | 'cancel';
type TestState = 'not_tested' | 'unavailable' | 'unsubmitted' | 'unknown' | 'verified';
export type DraftRecovery = {
  action: 'test' | 'commit';
  original: string;
  revision: string;
};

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
  // Project durable server-side obligations even for an expired draft. Null
  // means an authoritative read found no unresolved test/publication.
  recovery: DraftRecovery | null;
  expired: boolean;
  // Authoritative publication policy, durable across component lifetimes.
  // A previously rejected publication is never 'automatic' on reopen.
  commitPolicy: 'none' | 'automatic' | 'retry_only';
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
  recover?: DraftRecovery;
  needsRefresh?: boolean;
  autoCommitSuppressed?: boolean;
  retired: boolean;
};

function validCommitPolicy(view: DraftView): boolean {
  if (view.commitPolicy === 'none') return !view.allowed.includes('commit');
  if (view.commitPolicy !== 'automatic' && view.commitPolicy !== 'retry_only') return false;
  return view.step === 'commit' && view.test === 'verified' && !!view.original
    && !view.published && !view.expired && !view.recovery && view.allowed.includes('commit');
}

export function openDraft(view: DraftView): DraftFlow {
  // On reopen/reload this must be a fresh authorized server read, not a
  // cached local choice. An outstanding receipt outlives draft expiry.
  const recover = view.recovery ?? undefined;
  const invalid = view.recovery === undefined || typeof view.expired !== 'boolean' || !validCommitPolicy(view)
    || (view.test === 'unknown' && !recover)
    || (!!recover && (!recover.original || recover.original !== view.original))
    || (view.published && (view.step !== 'complete' || view.test !== 'verified' || !view.original || !!recover));
  return {view, serial: 0, retired: false, recover, needsRefresh: invalid,
    autoCommitSuppressed: view.commitPolicy !== 'automatic',
    ...(invalid ? {error: {message: 'Draft status is inconsistent. Refresh authoritative status.', retry: null}}
      : view.commitPolicy === 'retry_only'
        ? {error: {message: 'The verified test was not published.', retry: 'commit' as const}} : {})};
}

export function draftActions(flow: DraftFlow): readonly DraftAction[] {
  if (flow.retired || flow.pending || flow.needsRefresh) return [];
  // The recovery handle is authoritative permission to reconcile the
  // original, not permission to test or commit again. It survives expiry.
  if (flow.recover) return ['status'];
  if (flow.view.published || flow.view.expired || flow.view.step === 'retired' || flow.view.test === 'unknown') return [];
  return flow.view.allowed.filter(action => {
    if (action === 'commit') return flow.view.step === 'commit'
      && flow.view.test === 'verified' && !!flow.view.original && flow.view.commitPolicy !== 'none';
    if (action === 'test') return flow.view.step === 'test'
      && !!flow.view.original && (flow.view.test === 'not_tested' || flow.view.test === 'unsubmitted');
    return action !== 'status' || !!flow.view.original;
  });
}

/** Presentation can invoke this after accepting a verified test/status.
 * No Apply button and no automatic retry of failed publication. The caller
 * sends the one idempotent server commit for the accepted exact revision.
 */
export function automaticDraftAction(flow: DraftFlow): 'commit' | null {
  return !flow.error && !flow.autoCommitSuppressed && flow.view.commitPolicy === 'automatic'
    && draftActions(flow).includes('commit') ? 'commit' : null;
}

export function beginDraftAction(flow: DraftFlow, action: DraftAction): DraftFlow {
  if (!draftActions(flow).includes(action)) return flow;
  const serial = flow.serial + 1;
  const pending: DraftRequest = {
    serial, id: flow.view.id, revision: action === 'status' && flow.recover ? flow.recover.revision : flow.view.revision, slot: flow.view.slot, action,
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
  // Request object identity is local-only. A reopened component may reuse
  // serial 1 and the same server revision, but an old callback cannot match.
  return !flow.retired && pending === request;
}

export function acceptDraftView(flow: DraftFlow, request: DraftRequest, view: DraftView): DraftFlow {
  if (!matches(flow, request)) return flow;
  const reject = () => rejectDraftView(flow, request);
  if (view.id !== request.id || view.slot !== request.slot || !view.revision
    || view.recovery === undefined || typeof view.expired !== 'boolean' || !validCommitPolicy(view)) return reject();
  if (view.recovery && (!view.recovery.original || view.recovery.original !== view.original)) return reject();
  if (view.test === 'unknown' && !view.recovery) return reject();
  // A server response to a metadata or Back action cannot publish a draft or
  // assert a fresh physical result. Only an exact original test/status can.
  const canPublish = request.action === 'commit'
    || (request.action === 'status' && flow.recover?.action === 'commit');
  if (view.published && (!canPublish || view.step !== 'complete'
    || view.test !== 'verified' || !request.original || view.original !== request.original || !!view.recovery)) return reject();
  if (view.step === 'complete' && !view.published) return reject();
  if (request.action === 'back' && (view.test === 'verified' || view.test === 'unknown' || view.recovery)) return reject();
  if (view.test === 'verified') {
    if (!view.original) return reject();
    if (view.original !== request.original) return reject();
    if (request.action !== 'test' && request.action !== 'status'
      && flow.view.test !== 'verified') return reject();
  }
  // Status for an uncertain send must refer to its original operation, never
  // turn a different successful test into proof for the current draft.
  if ((request.action === 'test' || request.action === 'status')
    && request.original && view.original !== request.original) return reject();
  // Authoritative original status can resolve an unsubmitted test or an
  // unsettled commit, but cannot silently replace its operation/phase.
  if (flow.recover && view.recovery
    && (view.recovery.action !== flow.recover.action
      || view.recovery.original !== flow.recover.original
      || view.recovery.revision !== flow.recover.revision)) return reject();
  if ((request.action === 'test' || request.action === 'commit') && view.recovery
    && (view.recovery.action !== request.action || view.recovery.original !== request.original)) return reject();
  const commitNotPublished = (request.action === 'commit' || flow.recover?.action === 'commit')
    && !view.published && !view.recovery;
  // A rejected/settled-but-unpublished attempt cannot be reclassified
  // as automatic for the same test by an inconsistent status projection.
  if (commitNotPublished && view.commitPolicy === 'automatic') return reject();
  const freshVerifiedTest = view.test === 'verified' && !view.recovery
    && (request.action === 'test' || flow.recover?.action === 'test');
  return {...flow, view, pending: undefined, recover: view.recovery ?? undefined, needsRefresh: false,
    autoCommitSuppressed: view.commitPolicy !== 'automatic' || commitNotPublished
      || (!freshVerifiedTest && flow.autoCommitSuppressed),
    error: commitNotPublished || view.commitPolicy === 'retry_only' ? {message: 'The verified test was not published.',
      retry: view.commitPolicy === 'retry_only' ? 'commit' : null} : undefined};
}

function possibleRecovery(request: DraftRequest): DraftRecovery | undefined {
  return (request.action === 'test' || request.action === 'commit') && request.original
    ? {action: request.action, original: request.original, revision: request.revision}
    : undefined;
}

function rejectDraftView(flow: DraftFlow, request: DraftRequest): DraftFlow {
  const recover = flow.recover ?? possibleRecovery(request);
  return {...flow, pending: undefined, recover, needsRefresh: !recover,
    error: {message: 'Draft response did not match the current request. Refresh authoritative status.',
      retry: recover ? 'status' : null}};
}

/** Ambiguous send errors preserve a recovery obligation, not a new test.
 * original is an opaque server operation handle, never a credential.
 */
export function failDraftAction(
  flow: DraftFlow, request: DraftRequest, message: string,
  outcome: 'not_sent' | 'unknown' = 'unknown',
): DraftFlow {
  if (!matches(flow, request)) return flow;
  const recover = flow.recover ?? (outcome === 'unknown' ? possibleRecovery(request) : undefined);
  // An uncertain staged mutation may have changed the draft revision even
  // without billing. Refresh rather than replay it against stale authority.
  const needsRefresh = outcome === 'unknown' && !recover && request.action !== 'verify';
  const retry = recover ? 'status' : needsRefresh ? null : request.action;
  return {...flow, pending: undefined, recover, needsRefresh,
    autoCommitSuppressed: request.action === 'commit' || flow.autoCommitSuppressed,
    error: {message, retry}};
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
  const recover = flow.recover ?? (pending ? possibleRecovery(pending) : undefined);
  return {...flow, serial: flow.serial + 1, retired: true, pending: undefined, error: undefined, recover};
}
