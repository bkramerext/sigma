export const REQUEST_TOAST_LIFETIME_MS = 60_000;
export const REQUEST_TOAST_EXIT_MS = 960;
export const MAX_REQUEST_TOAST_MESSAGE_LENGTH = 600;

/**
 * The global fetch handler and local UI handlers may report the same failure
 * with different HTTP envelopes. Compare only the user-facing detail so one
 * provider/billing outage does not fill the toast stack with copies.
 */
function failureKey(message) {
  return message.trim()
    .replace(/^HTTP \d{3}(?: [^:\n]*)?:\s*/i, '')
    .replace(/\s+/g, ' ');
}

export class RequestToastStore {
  constructor({
    setTimer = globalThis.setTimeout.bind(globalThis),
    clearTimer = globalThis.clearTimeout.bind(globalThis),
    prefersReducedMotion = () => globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false,
    maxVisible = 5,
    preserveOverflow = false,
  } = {}) {
    this.setTimer = setTimer;
    this.clearTimer = clearTimer;
    this.prefersReducedMotion = prefersReducedMotion;
    this.maxVisible = maxVisible;
    this.preserveOverflow = preserveOverflow;
    this.queued = [];
    this.nextId = 0;
    this.failures = [];
    this.listeners = new Set();
    this.timers = new Map();
    this.subscribe = listener => {
      this.listeners.add(listener);
      return () => this.listeners.delete(listener);
    };
    this.getSnapshot = () => this.failures;
  }

  add(message, identity) {
    const text = String(message ?? 'An unexpected request error occurred.');
    const shortened = text.length > MAX_REQUEST_TOAST_MESSAGE_LENGTH
      ? `${text.slice(0, MAX_REQUEST_TOAST_MESSAGE_LENGTH - 22).trimEnd()}… [message shortened]`
      : text;
    // One active notification per distinct error. Keep the original expiry
    // rather than extending it on every background poll or repeated callback.
    const key = failureKey(shortened);
    const existing = [...this.failures, ...this.queued].find(failure => identity === undefined
      ? failure.identity === undefined && failureKey(failure.message) === key
      : failure.identity === identity);
    if (existing) return existing;

    const failure = { id: ++this.nextId, message: shortened, phase: 'visible', ...(identity === undefined ? {} : { identity }) };
    if (this.preserveOverflow && this.failures.length >= this.maxVisible) {
      // Warnings are distinct durable events; queue rather than evict.
      // The display lifetime starts only once the warning is shown.
      this.queued.push(failure);
      return failure;
    }
    const overflow = this.failures.slice(0, Math.max(0, this.failures.length + 1 - this.maxVisible));
    for (const old of overflow) this.clearTimers(old.id);
    this.failures = this.failures.slice(overflow.length);
    this.show(failure);
    return failure;
  }

  show(failure) {
    this.failures = [...this.failures, failure];
    this.timers.set(failure.id, {
      expiry: this.setTimer(() => this.dismiss(failure.id), REQUEST_TOAST_LIFETIME_MS),
      exit: null,
    });
    this.notify();
  }

  dismiss(id) {
    const failure = this.failures.find(item => item.id === id);
    if (!failure || failure.phase === 'exiting') return;
    const timers = this.timers.get(id);
    if (timers?.expiry !== null && timers?.expiry !== undefined) {
      this.clearTimer(timers.expiry);
      timers.expiry = null;
    }
    if (this.prefersReducedMotion()) {
      this.remove(id);
      return;
    }
    this.failures = this.failures.map(item => item.id === id ? { ...item, phase: 'exiting' } : item);
    this.notify();
    if (timers) {
      timers.exit = this.setTimer(() => this.remove(id), REQUEST_TOAST_EXIT_MS);
    }
  }

  remove(id) {
    if (!this.failures.some(item => item.id === id)) return;
    this.clearTimers(id);
    this.failures = this.failures.filter(item => item.id !== id);
    const next = this.queued.shift();
    if (next) this.show(next);
    else this.notify();
  }

  dispose() {
    for (const id of this.timers.keys()) this.clearTimers(id);
    this.failures = [];
    this.queued = [];
    this.notify();
  }

  clearTimers(id) {
    const timers = this.timers.get(id);
    if (!timers) return;
    if (timers.expiry !== null) this.clearTimer(timers.expiry);
    if (timers.exit !== null) this.clearTimer(timers.exit);
    this.timers.delete(id);
  }

  notify() {
    for (const listener of this.listeners) listener();
  }
}
