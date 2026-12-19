import { RequestToastDismissButton } from './request-toast';

export default function ProviderErrorToast({ message, dismiss }: { message: string; dismiss: () => void }) {
  return <div className="request-toast model-provider-error-toast" data-kind="error" role="alert">
    <div className="request-toast-content"><strong>Request Failed</strong><p>{message}</p></div>
    <RequestToastDismissButton onDismiss={dismiss}/>
  </div>;
}

/** Reveal feedback within the provider body alone. Never scroll the outer
 * modal, its fixed header/footer, or the underlying workspace. */
export function revealProviderOutcome(element: HTMLElement | null) {
  const body = element?.closest<HTMLElement>('.model-provider-fields');
  if (!element || !body) return;
  const viewport = body.getBoundingClientRect();
  const target = element.getBoundingClientRect();
  const top = viewport.top + body.clientTop + 4;
  const bottom = viewport.top + body.clientTop + body.clientHeight - 4;
  if (target.height > bottom - top || target.top < top) body.scrollTop += target.top - top;
  else if (target.bottom > bottom) body.scrollTop += target.bottom - bottom;
}
