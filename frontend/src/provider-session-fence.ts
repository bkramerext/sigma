/** A lease belongs to one committed provider session, not to the browser.
 * Aborting it also fences transports retained by an old dialog or callback.
 * Each activation has a fresh signal (including React effect replay).
 */
export function createProviderSessionFence() {
  let lease: AbortController | null = null;
  function activate() {
    lease?.abort();
    lease = new AbortController();
  }
  function deactivate() {
    lease?.abort();
    lease = null;
  }
  function isActive() {
    return lease !== null && !lease.signal.aborted;
  }
  async function run<T>(signal: AbortSignal | undefined, work: (signal: AbortSignal) => Promise<T>): Promise<T> {
    if (!lease) throw new DOMException('Provider session changed', 'AbortError');
    const scoped = signal ? AbortSignal.any([lease.signal, signal]) : lease.signal;
    scoped.throwIfAborted();
    const result = await work(scoped);
    scoped.throwIfAborted();
    return result;
  }
  return { activate, deactivate, isActive, run };
}
export type ProviderSessionFence = ReturnType<typeof createProviderSessionFence>;

/** Setup needs the original structured diagnostics, but its HTTP work must
 * use the same session lease as registered provider operations. */
export type GeminiSetupPath = 'start' | 'resume' | 'status' | 'projects' | 'cancel' | 'connections';
export function createGeminiSetupRequest(fence: ProviderSessionFence) {
  return (path: GeminiSetupPath, body?: object, signal?: AbortSignal) => fence.run(signal, async scoped => {
    const response = await fetch('/api/ai/gemini/' + path, {
      method: path === 'connections' ? 'GET' : 'POST',
      credentials: 'same-origin', cache: 'no-store', signal: scoped,
      headers: {'Content-Type': 'application/json', 'X-Sigma-Error-Handled': 'true'},
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const value: unknown = await response.json().catch(() => null);
    return { ok: response.ok, status: response.status, value };
  });
}
