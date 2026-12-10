export const REQUEST_TOAST_EXIT_MS: number;
export type RequestToastPhase = 'visible' | 'exiting';
export type RequestToast = { id: number; message: string; phase: RequestToastPhase; identity?: string };

export class RequestToastStore {
  constructor(options?: {
    setTimer?: (callback: () => void, delay: number) => ReturnType<typeof setTimeout>;
    clearTimer?: (timer: ReturnType<typeof setTimeout>) => void;
    prefersReducedMotion?: () => boolean;
    maxVisible?: number;
    preserveOverflow?: boolean;
  });
  subscribe: (listener: () => void) => () => void;
  getSnapshot: () => RequestToast[];
  add: (message: string, identity?: string) => RequestToast;
  dismiss: (id: number) => void;
  remove: (id: number) => void;
  dispose: () => void;
}
