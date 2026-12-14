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
