/** Diagnostic information restricted to safe stages/codes, never Google payloads. */
export class GeminiConnectionStageError extends Error {
  readonly stage: 'authorization' | 'project discovery';
  readonly status?: number;
  readonly code?: string;
  readonly diagnostic?: string;

  constructor(stage: 'authorization' | 'project discovery',
    status?: number, code?: string, diagnostic?: string) {
    super('Gemini ' + stage + ' failed');
    this.stage = stage;
    this.status = status;
    this.code = code;
    this.diagnostic = diagnostic;
  }
}

export function safeGeminiErrorCode(value: unknown): string | undefined {
  return typeof value === 'string' && /^[a-z_]{1,48}$/.test(value) ? value : undefined;
}
export function safeGeminiDiagnostic(value: unknown): string | undefined {
  // Back end emits only stage labels and status. Do not show arbitrary Google responses.
  return typeof value === 'string'
    && /^(token exchange|token refresh|project discovery|Google account identity): HTTP [1-5][0-9]{2}$/.test(value)
    ? value : undefined;
}
export function geminiConnectionFailureText(cause: unknown): string {
  if (!(cause instanceof GeminiConnectionStageError)) {
    return 'Google connection failed before the project list could be loaded. Retry; if it repeats, inspect the Gemini start/status/projects requests.';
  }
  const detail = [
    cause.code ? 'code ' + cause.code : '',
    cause.diagnostic ?? (cause.status ? 'HTTP ' + cause.status : ''),
  ].filter(Boolean).join('; ');
  const reason = detail ? ' (' + detail + ')' : '';
  return cause.stage === 'authorization'
    ? 'Google account authorization failed' + reason + '. Check the Gemini OAuth application, consent test-user access, and callback; then retry.'
    : 'Google account authorization succeeded, but Cloud project discovery failed' + reason + '. Check Cloud Resource Manager API access, or select the known project manually if SIGMA offers that option.';
}
