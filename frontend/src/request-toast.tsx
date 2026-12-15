import { lazy, Suspense, useLayoutEffect, useSyncExternalStore } from 'react';
import './request-toast.css';
import { RequestToastStore } from './request-toast-store.js';
import { normalizedProviderLimitMessage, providerInterruptionCopy } from './provider-usage-guidance';

const RenderedMarkdown = lazy(() => import('./RenderedMarkdown'));
const toastStore = new RequestToastStore();
const warningStore = new RequestToastStore({ preserveOverflow: true });
const warningShown = new Map<string, () => void>();


const FETCH_UNREACHABLE_HINT = 'The request could not reach the server. In production, the SIGMA backend may not be running or may be unreachable. Check the backend service and its logs; a network interruption can also cause this error.';

function actionableRequestMessage(message: string): string {
  const trimmed = message.trim();
  if (/^(?:TypeError:\s*)?Failed to fetch\.?$/i.test(trimmed)
      || /^(?:TypeError:\s*)?NetworkError when attempting to fetch resource\.?$/i.test(trimmed)
      || /^Network request failed\.?$/i.test(trimmed)) {
    return `${trimmed} — ${FETCH_UNREACHABLE_HINT}`;
  }
  return message;
}

export function reportRequestFailure(message: string) {
  toastStore.add(actionableRequestMessage(message));
}

/** Route HTTP and SSE limits through the same message-keyed toast store. */
export function reportProviderLimit(value: unknown): string | null {
  const message = normalizedProviderLimitMessage(value);
  if (message) reportRequestFailure(message);
  return message;
}

export function reportScientificExhaustion(identity: string, message: string, onShown: () => void) {
  warningShown.set(identity, onShown);
  warningStore.add(message, identity);
}

function describeError(body: unknown): string | null {
  if (typeof body === 'string') return body.trim() || null;
  if (!body || typeof body !== 'object') return null;
  const fields = body as Record<string, unknown>;
  for (const key of ['error', 'detail', 'message']) {
    const value = fields[key];
    if (typeof value === 'string' && value.trim()) return value;
    if (Array.isArray(value) && value.length) {
      const descriptions = value.map(item => typeof item === 'string' ? item : (item && typeof item === 'object' && 'msg' in item ? String(item.msg) : '')).filter(Boolean);
      if (descriptions.length) return descriptions.join('; ');
    }
  }
  return null;
}

async function responseError(response: Response): Promise<string> {
  const maxDetailLength = 600;
  let detail: string | null = null;
  try {
    const body = await response.clone().text();
    if (body) {
      try { detail = describeError(JSON.parse(body)); }
      catch { detail = body.slice(0, 300).trim(); }
    }
  } catch { /* Failure to read the body must not interfere with the caller. */ }
  const status = `HTTP ${response.status}${response.statusText ? ` ${response.statusText}` : ''}`;
  if (detail && detail.length > maxDetailLength) {
    return `${status}: The server returned an unusually long error response. SIGMA shortened it; review the session status for details.`;
  }
  return detail ? `${status}: ${detail}` : status;
}

/**
 * Centralized error reporting for the local API.
 * Preserve fetch semantics: callers still receive responses and rejections
 * so existing loading/error handling can restore the right view.
 */
export function installRequestErrorToasts() {
  const originalFetch = window.fetch.bind(window);
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    const isApi = new URL(url, window.location.href).pathname.startsWith('/api/');
    // Dialogs with their own actionable error UI opt out of duplicate global toasts.
    const handledLocally = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined))
      .get('X-Sigma-Error-Handled') === 'true';
    try {
      const response = await originalFetch(input, init);
      const requestPath = new URL(url, window.location.href).pathname;
      const expectedSignedOutCheck = response.status === 401 && requestPath === '/api/ai/connection' &&
        (await response.clone().json().catch(() => null) as { error?: unknown } | null)?.error === 'Authentication required.';
      const requestMethod = (init?.method ?? (input instanceof Request ? input.method : 'GET')).toUpperCase();
      const handledReadError = requestMethod === 'GET' && response.status >= 400 && response.status < 500
        && response.status !== 401 && response.status !== 403;
      // Read-only stale resources are reported by their owner, not globally.
      if (isApi && !response.ok && !expectedSignedOutCheck && !handledLocally && !handledReadError) {
        const body = await response.clone().json().catch(() => null);
        const limit = reportProviderLimit(body?.provider_limit ?? body?.detail?.provider_limit ?? body?.detail);
        if (!limit) reportRequestFailure(await responseError(response));
      }
      return response;
    } catch (error) {
      const aborted = init?.signal?.aborted || (input instanceof Request && input.signal.aborted)
        || (error instanceof DOMException && error.name === 'AbortError');
      if (isApi && !aborted && !handledLocally) {
        reportRequestFailure(error instanceof Error ? error.message : 'Network request failed');
      }
      throw error;
    }
  };
}

export function RequestErrorToasts() {
  const failures = useSyncExternalStore(toastStore.subscribe, toastStore.getSnapshot, toastStore.getSnapshot);
  const warnings = useSyncExternalStore(warningStore.subscribe, warningStore.getSnapshot, warningStore.getSnapshot);
  useLayoutEffect(() => {
    // A queued warning is not delivered. Persist its identity only after the
    // visible notification has been committed to the existing toast stack.
    for (const warning of warnings) {
      if (warning.phase !== 'visible' || !warning.identity) continue;
      const onShown = warningShown.get(warning.identity);
      warningShown.delete(warning.identity);
      onShown?.();
    }
  }, [warnings]);
  const notifications = [...failures.map(failure => ({ failure, warning: false })),
    ...warnings.map(failure => ({ failure, warning: true }))];
  return <div className="request-toast-stack" aria-label="Request errors and warnings">
    {notifications.map(({ failure, warning }) => <div className="request-toast-item" data-phase={failure.phase} key={(warning ? 'warning:' : 'error:') + failure.id}>
      <div className="request-toast-item-inner">
        <div className="request-toast" data-kind={warning ? 'warning' : 'error'} data-phase={failure.phase} role="alert">
          <div className="request-toast-content"><strong>{warning ? 'Scientific exhaustion' : providerInterruptionCopy(failure.message)?.title ?? 'Request Failed'}</strong><p>{!warning && providerInterruptionCopy(failure.message) ? `${providerInterruptionCopy(failure.message)?.description} ${providerInterruptionCopy(failure.message)?.next}` : failure.message}</p></div>
          <button type="button" className="request-toast-dismiss" aria-label={warning ? 'Dismiss scientific exhaustion warning' : 'Dismiss request error'} data-tooltip={warning ? 'Dismiss scientific exhaustion warning' : 'Dismiss request error'} onClick={() => (warning ? warningStore : toastStore).dismiss(failure.id)}><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="4" strokeLinecap="round" aria-hidden="true"><path d="M8 8 16 16M16 8 8 16"/></svg></button>
        </div>
      </div>
    </div>)}
  </div>;
}

/** Controlled by the action owner, not the global expiring fetch queue. In a
 * modal, render this inside the dialog's top layer, not behind its backdrop.
 * A dismissed action stays dismissed until the owner records a new failure. */
export function ContextualErrorToast({ title, message, context, dismissLabel = 'Dismiss error', onDismiss }: {
  title: string; message: string; context: string; dismissLabel?: string; onDismiss: () => void;
}) {
  return <div className="request-toast request-toast-contextual" data-kind="error" role="alert" aria-label={context}>
    <div className="request-toast-content"><strong>{title}</strong>
      <div className="request-toast-markdown"><Suspense fallback={<p>{message}</p>}>
        <RenderedMarkdown body={actionableRequestMessage(message)}/>
      </Suspense></div>
    </div>
    <button type="button" className="request-toast-dismiss" aria-label={dismissLabel} data-tooltip={dismissLabel} onClick={onDismiss}>
      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="4" strokeLinecap="round" aria-hidden="true"><path d="M8 8 16 16M16 8 8 16"/></svg>
    </button>
  </div>;
}
