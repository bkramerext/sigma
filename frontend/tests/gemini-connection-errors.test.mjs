import test from 'node:test';
import assert from 'node:assert/strict';
import { GeminiRequestError, geminiDetail, geminiMessage } from '../src/gemini-connection-errors.ts';

test('OAuth failure retains sanitized stage and allowlisted backend diagnostic', () => {
  const error = new GeminiRequestError(403, {code: 'access_denied', diagnostic: 'token exchange: HTTP 403'}, 'Google authorization callback');
  const msg = geminiMessage(error, 'Unexpected failure');
  assert.equal(error.code, 'access_denied');
  assert.match(msg, /Google authorization callback/);
  assert.match(msg, /Google Cloud denied access/);
  assert.match(msg, /token exchange: HTTP 403/);
  assert.doesNotMatch(msg, /project discovery/);
});
test('project discovery error identifies its stage and HTTP status', () => {
  const msg = geminiMessage(new GeminiRequestError(503, {code: 'temporary'}, 'Google project discovery'), 'Unexpected failure');
  assert.match(msg, /Google project discovery/);
  assert.match(msg, /HTTP 503/);
  assert.match(msg, /temporarily unavailable/);
});
test('untrusted backend strings never reach the error toast', () => {
  assert.equal(geminiDetail({diagnostic: 'token exchange: Bearer secret'}).diagnostic, undefined);
  assert.equal(geminiDetail({code: 'https://accounts.google.com?code=secret'}).code, '');
  const msg = geminiMessage(new Error('raw token secret'), 'Google connection failed');
  assert.equal(msg, 'Google connection failed');
});
