import test from 'node:test';
import assert from 'node:assert/strict';
import { GeminiConnectionStageError, geminiConnectionFailureText, safeGeminiDiagnostic, safeGeminiErrorCode } from '../src/gemini-connection-errors.ts';

test('OAuth failure retains sanitized stage and backend code', () => {
  const msg = geminiConnectionFailureText(new GeminiConnectionStageError(
    'authorization', undefined, safeGeminiErrorCode('access_denied'), safeGeminiDiagnostic('token exchange: HTTP 403')));
  assert.match(msg, /authorization failed/);
  assert.match(msg, /access_denied/);
  assert.match(msg, /token exchange: HTTP 403/);
  assert.doesNotMatch(msg, /authorization succeeded/);
});
test('project discovery error distinguishes completed login and its HTTP status', () => {
  const msg = geminiConnectionFailureText(new GeminiConnectionStageError('project discovery', 503));
  assert.match(msg, /authorization succeeded, but Cloud project discovery failed/);
  assert.match(msg, /HTTP 503/);
  assert.match(msg, /Cloud Resource Manager API/);
});
test('untrusted backend strings never reach the error toast', () => {
  assert.equal(safeGeminiDiagnostic('token exchange: Bearer secret'), undefined);
  assert.equal(safeGeminiErrorCode('https://accounts.google.com?code=secret'), undefined);
  const msg = geminiConnectionFailureText(new Error('raw token secret'));
  assert.doesNotMatch(msg, /raw token secret/);
});
