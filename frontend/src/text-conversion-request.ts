// A logical conversion retains its identity across a lost HTTP result or page reload.
// New source, target, project, scope, or provider preferences mean a different request.
export function conversionRequestId(parts: readonly unknown[]): string {
  const key = 'sigma.textConversion:' + JSON.stringify(parts);
  const previous = window.sessionStorage.getItem(key);
  if (previous && /^[0-9a-f]{32}$/.test(previous)) return previous;
  const requestId = crypto.randomUUID().replaceAll('-', '');
  window.sessionStorage.setItem(key, requestId);
  return requestId;
}
