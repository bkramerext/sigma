/**
 * A read-only polling lifecycle. Slow ticks cannot queue additional requests.
 * Cleanup cancels the current read; callers must check its signal after awaits
 * before publishing data. A bounded read deadline permits retry on hung fetches.
 */
export function createPollTask(
  read: (signal: AbortSignal) => Promise<void>,
  timeoutMs = 60_000,
) {
  let disposed = false;
  let current: AbortController | undefined;
  let deadline: ReturnType<typeof setTimeout> | undefined;
  async function tick(): Promise<void> {
    if (disposed || current) return;
    const controller = new AbortController();
    current = controller;
    deadline = setTimeout(() => controller.abort(), timeoutMs);
    try {
      await read(controller.signal);
    } finally {
      clearTimeout(deadline);
      deadline = undefined;
      current = undefined;
    }
  }
  function dispose() {
    disposed = true;
    clearTimeout(deadline);
    current?.abort();
  }
  return { tick, dispose };
}

/** Finalize visible read state before aborting any unfinished sibling fetches. */
export function finishRead(controller: AbortController, finalize: () => void): void {
  try {
    finalize();
  } finally {
    controller.abort();
  }
}
