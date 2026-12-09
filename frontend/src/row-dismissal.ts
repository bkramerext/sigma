import { REQUEST_TOAST_EXIT_MS } from './request-toast-store.js';

/** Retain the actual keyed row until the deletion acknowledgement and exit.
 * A background listing must not remove or replace the pending row. */
export function retainPendingRows<T>(next: T[], previous: T[], pending: ReadonlySet<string>, key: (row: T) => string): T[] {
  const retained = previous.filter(row => pending.has(key(row)));
  const ids = new Set(retained.map(key));
  return [...next.filter(row => !ids.has(key(row))), ...retained];
}

/** Same downward fade, ease and duration as request-toast dismissal.
 * Only successful deletion collapses the row. No clone or replacement DOM. */
export function beginRowDismissal(row: HTMLElement | null) {
  const focus = row?.contains(document.activeElement)
    ? row.querySelector<HTMLElement>('.session-remove-link, .paper-remove-button') : null;
  const fallbackFocus = row?.closest('.session-table, .saved-paper-library')?.parentElement
    ?.querySelector<HTMLElement>('.sigma-heading-icon-action, .saved-paper-expand, .session-row-disclosure');
  if (row) {
    row.inert = true;
    row.dataset.removalPending = 'true';
  }
  return {
    async accept() {
      if (focus && fallbackFocus?.isConnected && !row?.contains(fallbackFocus) && document.activeElement === document.body)
        fallbackFocus.focus({ preventScroll: true });
      if (!row?.isConnected || row.getBoundingClientRect().height === 0 ||
          window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
      const style = getComputedStyle(row);
      const height = row.getBoundingClientRect().height;
      const parent = row.parentElement;
      const gap = parent && (row.previousElementSibling || row.nextElementSibling)
        ? parseFloat(getComputedStyle(parent).rowGap) || 0 : 0;
      row.dataset.removalPhase = 'exiting';
      row.style.overflow = 'hidden';
      const animation = row.animate([
        { height: `${height}px`, boxSizing: 'border-box', minHeight: '0', opacity: 1, transform: 'translateY(0)',
          paddingTop: style.paddingTop, paddingBottom: style.paddingBottom, borderTopWidth: style.borderTopWidth,
          borderBottomWidth: style.borderBottomWidth, marginBottom: style.marginBottom },
        { height: '0px', boxSizing: 'border-box', minHeight: '0', opacity: 0, transform: `translateY(${height + 10}px)`,
          paddingTop: '0px', paddingBottom: '0px', borderTopWidth: '0px', borderBottomWidth: '0px',
          marginBottom: `${-gap}px` },
      ], { duration: REQUEST_TOAST_EXIT_MS, easing: 'ease', fill: 'forwards' });
      try { await animation.finished; } catch { /* Detached or cancelled animation does not undo deletion. */ }
    },
    reject() {
      if (!row?.isConnected) return;
      row.inert = false;
      delete row.dataset.removalPending;
      if (focus?.isConnected) focus.focus({ preventScroll: true });
    },
  };
}
