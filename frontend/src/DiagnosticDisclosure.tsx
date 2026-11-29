import type { ReactNode } from 'react';
import { getDiagnosticHoverText, type DiagnosticHoverTextId } from './diagnosticHoverText';

export function DiagnosticLabel({ id, children }: { id: DiagnosticHoverTextId; children: ReactNode }) {
  return <span tabIndex={0} data-tooltip={getDiagnosticHoverText(id)}>{children}</span>;
}

export function DiagnosticSummary({ id, children }: { id: DiagnosticHoverTextId; children: ReactNode }) {
  return <summary><svg aria-hidden="true" className="disclosure-chevron" viewBox="0 0 12 12"><path d="m4 2 4 4-4 4"/></svg><DiagnosticLabel id={id}>{children}</DiagnosticLabel></summary>;
}
