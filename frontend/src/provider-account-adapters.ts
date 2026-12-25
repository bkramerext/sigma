/** Provider-owned authorization capabilities. The dialog owns popup lifetime,
 * cancellation fences, draft state and receipt-backed selection publication.
 * An implementation owns the exact transport, URL policy and commit readiness.
 */
import type { ProviderUiTransport } from './ProviderUi';
import type { ConnectionMethod, Inventory, Model, PMTSlot, ProjectDiscovery, ProviderKind } from './provider-ui-contract';

type AttemptKind = 'attempt' | 'pending';
type AuthorizationStart = { attempt_id: string; authorization_url: string; resumed?: boolean };
type Account = { pending_id: string; account_label: string };
type AuthorizationStage = { stage: 'account'; value: Account } | { stage: 'project'; value: ProjectDiscovery };
export type StagedAttempt = { id: string; kind: AttemptKind; provider: ProviderKind };
type Availability = { personalSupported: boolean; allowGemini: boolean; method: ConnectionMethod; methodReady: boolean };
type CommitDraft = {
  changing: boolean; personal: Account | null; discovery: ProjectDiscovery | null;
  project: string; verified: string; stagedModels: Model[]; stagedModel: string; stagedThinking: string;
};
type PreparedCommit = {
  key: string;
  apply: (revision: string, signal: AbortSignal, slot: PMTSlot) => Promise<Inventory>;
};
type AccountAdapter = {
  available: (state: Availability) => boolean;
  begin: (signal: AbortSignal) => Promise<AuthorizationStart>;
  handoff: (start: AuthorizationStart, origin: string, scopeLocalUrl: (path: string) => string) => string | null;
  wait: (start: AuthorizationStart, signal: AbortSignal, onPending: (id: string) => void) => Promise<AuthorizationStage>;
  failure: (cause: unknown, messages: { personal: (cause: unknown) => string; project: (cause: unknown) => string }) => string;
  projectVerification?: { verify: NonNullable<ProviderUiTransport['verifyGemini']>; catalog?: ProviderUiTransport['catalogGemini'] };
  prepare: (draft: CommitDraft) => PreparedCommit | null;
};

export function safeGoogleChooserUrl(value: string): string | null {
  try {
    const url = new URL(value);
    if (url.username || url.password || url.hash) return null;
    if (url.origin === 'https://accounts.google.com' && url.pathname === '/o/oauth2/v2/auth') return url.href;
  } catch { /* reject invalid URL */ }
  return null;
}

function personalAdapter(transport: ProviderUiTransport): AccountAdapter | null {
  const { beginPersonal, waitPersonal, cancelPersonal, commitPersonal } = transport;
  if (!beginPersonal || !waitPersonal || !cancelPersonal || !commitPersonal) return null;
  return {
    available: state => state.personalSupported && state.method === 'account' && state.methodReady,
    begin: signal => beginPersonal(signal),
    handoff: (start, origin, scopeLocalUrl) => {
      const candidate = new URL(start.authorization_url, origin);
      if (candidate.origin === origin && !candidate.username && !candidate.password && !candidate.search && !candidate.hash
        && candidate.pathname === '/api/ai/personal/stage/open/' + encodeURIComponent(start.attempt_id)) {
        return scopeLocalUrl(candidate.pathname);
      }
      return null;
    },
    wait: async (start, signal, onPending) => ({ stage: 'account', value: await waitPersonal(start.attempt_id, signal, onPending) }),
    failure: (cause, messages) => messages.personal(cause),
    prepare: draft => {
      if (!draft.changing || !draft.personal) return null;
      const pending = draft.personal.pending_id;
      return { key: 'chatgpt:' + pending + ':', apply: (revision, signal, slot) => commitPersonal(pending, revision, signal, slot) };
    },
  };
}

function geminiAdapter(transport: ProviderUiTransport): AccountAdapter {
  const { beginGemini, waitGemini, verifyGemini, catalogGemini, commitGemini } = transport;
  return {
    available: state => state.allowGemini,
    begin: signal => beginGemini(signal),
    handoff: start => start.resumed ? null : safeGoogleChooserUrl(start.authorization_url),
    wait: async (start, signal, onPending) => ({ stage: 'project', value: await waitGemini(start.attempt_id, signal, onPending, start.resumed) }),
    failure: (cause, messages) => messages.project(cause),
    projectVerification: verifyGemini ? { verify: verifyGemini, catalog: catalogGemini } : undefined,
    prepare: draft => {
      if (!commitGemini || !draft.changing || !draft.discovery || draft.verified !== draft.project || !draft.project) return null;
      if (catalogGemini && !draft.stagedModels.some(m => m.id === draft.stagedModel && m.efforts.some(e => e.id === draft.stagedThinking))) return null;
      const pending = draft.discovery.pending_id;
      const project = draft.project;
      const pair = catalogGemini ? {model_id: draft.stagedModel, thinking_id: draft.stagedThinking} : undefined;
      return { key: 'gemini:' + pending + ':' + project, apply: (revision, signal, slot) => commitGemini(pending, project, revision, signal, slot, pair) };
    },
  };
}

// Sponsored is a preconfigured connection, not an account chooser. Unknown
// provider implementations have no adapter; never route them to another payer.
type AccountImplementation = {
  create: (transport: ProviderUiTransport) => AccountAdapter | null;
  cancel: (transport: ProviderUiTransport, attempt: StagedAttempt) => Promise<void> | undefined;
};
const accountAdapters: Record<ProviderKind, AccountImplementation | null> = {
  chatgpt: { create: personalAdapter, cancel: (transport, attempt) => transport.cancelPersonal?.(attempt.id, attempt.kind) },
  gemini: { create: geminiAdapter, cancel: (transport, attempt) => transport.cancelGemini(attempt.id, attempt.kind) },
  chatgpt_sponsored: null,
};
export function accountAdapterFor(kind: ProviderKind, transport: ProviderUiTransport): AccountAdapter | null {
  return accountAdapters[kind]?.create(transport) ?? null;
}
export async function cancelStagedAttempt(transport: ProviderUiTransport, attempt: StagedAttempt): Promise<void> {
  // Cancellation only needs the original provider's cancel capability; a
  // later capability refresh may have removed its begin or commit operation.
  const cancellation = accountAdapters[attempt.provider]?.cancel(transport, attempt);
  if (!cancellation) throw new Error('Authorization cancellation unavailable.');
  await cancellation;
}
