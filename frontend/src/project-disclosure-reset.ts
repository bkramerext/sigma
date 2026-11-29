import { createContext, useContext, useLayoutEffect, useRef } from 'react';

// One generation per mounted project workspace, not a user-wide preference.
// Zero preserves existing first-visit defaults; each positive generation
// represents one explicit project-title recursive collapse.
export const ProjectDisclosureResetContext = createContext(0);

export function useProjectDisclosureResetGeneration(): number {
  return useContext(ProjectDisclosureResetContext);
}

// Controlled/default-open descendants synchronize once per reset, including
// lazy descendants first mounted after a reset. Ordinary parent toggles do
// not increment the generation or reset independent child choices.
export function useProjectDisclosureReset(reset: () => void): void {
  const generation = useProjectDisclosureResetGeneration();
  const handled = useRef(0);
  useLayoutEffect(() => {
    if (generation === 0 || handled.current === generation) return;
    handled.current = generation;
    reset();
  }, [generation, reset]);
}

// Native disclosures have their own state, even inside a hidden parent.
// Set the actual state rather than clicking summaries (which may contain
// unrelated actions). Only the current project workspace is traversed.
export function closeNativeProjectDisclosures(root: HTMLElement): void {
  for (const detail of root.querySelectorAll<HTMLDetailsElement>('details[open]')) {
    detail.open = false;
  }
}
