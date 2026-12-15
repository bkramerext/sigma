/** Only fixed protocol codes and bounded stage diagnostics cross the UI boundary. */
const messages: Record<string, string> = {
  busy: 'Gemini authorization is still being processed. Wait briefly, then select Connect to resume.',
  confirmation_pending: 'Finish or cancel Gemini project selection in the original SIGMA window.',
  operation_conflict: 'This Gemini operation conflicts with an earlier request. Refresh status before continuing.',
  operation_limit: 'Gemini operation capacity is exhausted. Existing connections are unchanged.',
  identity_invalid: 'Google account identity could not be verified. Select Connect to authorize again.',
  authorization_invalid: 'Google did not return valid Cloud credentials. Select Connect to authorize again.',
  response_invalid: 'Google returned an invalid response. Retry discovery.',
  session_invalid: 'Your SIGMA session changed. Sign in again before connecting Gemini.',
  identity_required: 'Sign in to SIGMA before connecting Gemini.',
  confirmation_expired: 'The staged Google grant expired. Select Connect to authorize again.',
  state_invalid: 'The Google authorization attempt expired or changed. Select Connect again.',
  reauthorize: 'Google authorization expired or was revoked. Select Connect to authorize again.',
  consent_required: 'Google did not grant the required Cloud scope. Select Connect and approve Cloud access.',
  project_denied: 'Project verification failed. Choose an active project where this account has Vertex prediction and Service Usage permissions.',
  access_denied: 'Google Cloud denied access. Choose another authorized project or account.',
  vertex_disabled: 'Vertex AI is disabled on this project. Choose an enabled project.',
  billing_disabled: 'Billing is disabled on this project. Choose a billing-enabled project.',
  not_configured: 'Gemini OAuth configuration is unavailable. Run SIGMA setup.',
  temporary: 'Google Cloud is temporarily unavailable. Retry this step shortly.',
  catalog_unavailable: 'No compatible Gemini Model and Thinking pair was found for this project. Choose another project or retry discovery.',
};
export function geminiDetail(value: unknown): {code: string; diagnostic?: string} {
  if (!value || typeof value !== 'object') return {code: ''};
  const detail = value as Record<string, unknown>;
  const code = typeof detail.code === 'string' && Object.hasOwn(messages, detail.code) ? detail.code : '';
  const diagnostic = typeof detail.diagnostic === 'string' && /^(token exchange|token refresh|identity signing keys|Google account identity|project discovery|project IAM|project metadata|Vertex API status|project billing status|Google Cloud metadata|Vertex model catalog): (HTTP [1-5][0-9]{2}|transport failure)$/.test(detail.diagnostic) ? detail.diagnostic : undefined;
  return {code, diagnostic};
}
export class GeminiRequestError extends Error {
  readonly code: string;
  readonly status: number | undefined;
  readonly stage: string;
  constructor(status: number | undefined, detail: unknown, stage: string) {
    const safe = geminiDetail(detail);
    super(stage + ': ' + (messages[safe.code] ?? 'The request failed. Retry this step or choose another account.') + (status ? ' (HTTP ' + status + ')' : '') + (safe.diagnostic ? ' — ' + safe.diagnostic : ''));
    this.code = safe.code; this.status = status; this.stage = stage;
  }
}
export function geminiMessage(cause: unknown, fallback: string): string {
  return cause instanceof GeminiRequestError ? cause.message : fallback;
}
export function abortableGeminiDelay(signal: AbortSignal, ms: number): Promise<void> {
  return new Promise((resolve, reject) => {
    signal.throwIfAborted();
    const stop = () => { clearTimeout(timer); reject(new DOMException('Aborted', 'AbortError')); };
    const timer = window.setTimeout(() => { signal.removeEventListener('abort', stop); resolve(); }, ms);
    signal.addEventListener('abort', stop, {once: true});
  });
}
/** Only named, idempotent Gemini reads may retry a proven owner-lock conflict. */
export async function geminiRead<T>(work: () => Promise<T>, signal: AbortSignal): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    signal.throwIfAborted();
    try { const value = await work(); signal.throwIfAborted(); return value; }
    catch (cause) {
      if (!(cause instanceof GeminiRequestError) || cause.status !== 409 || cause.code !== 'busy' || attempt >= 5) throw cause;
      await abortableGeminiDelay(signal, Math.min(250 * 2 ** attempt, 1500) + Math.floor(Math.random() * 100));
    }
  }
}
