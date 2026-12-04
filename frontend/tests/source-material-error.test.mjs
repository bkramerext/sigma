import assert from 'node:assert/strict';
import test from 'node:test';
import { sourceMaterialOverflowCopy, currentSourceMaterialWarnings, sourceMaterialWarningRecovery, summarizeSourceMaterialWarnings } from '../src/source-material-error.ts';

const exact = 'Source Material contains 279,835 extracted characters; the session supports at most 60,000. Split or shorten the supplied documents.';

test('excess Source Material is named with exact persisted counts and a concrete action', () => {
  const copy = sourceMaterialOverflowCopy(exact);
  assert.match(copy.cause, /Too much Source Material/);
  assert.match(copy.cause, /279,835/);
  assert.match(copy.cause, /60,000/);
  assert.match(copy.cause, /219,835 over/);
  assert.match(copy.cause, /not the selected model’s context window/);
  assert.match(copy.next, /Source Material list/);
  assert.match(copy.next, /disable or remove/);
  assert.match(copy.next, /click Resume/);
  assert.match(copy.next, /reload the current enabled sources/);
});

test('historical blocked event preserves sizes even after top-level message changes', () => {
  const copy = sourceMaterialOverflowCopy('Stopped after Resume', [
    { kind: 'source_material.compilation.blocked', message: exact },
  ]);
  assert.match(copy.cause, /279,835/);
  assert.match(copy.cause, /60,000/);
});

test('new larger limit is displayed from persisted backend measurements', () => {
  const copy = sourceMaterialOverflowCopy(
    'Source Material contains 450,010 extracted characters; the session supports at most 400,000.',
  );
  assert.match(copy.cause, /450,010/);
  assert.match(copy.cause, /400,000/);
  assert.match(copy.cause, /50,010 over/);
});

test('missing counts are not invented', () => {
  const copy = sourceMaterialOverflowCopy('Source material exceeds context limit');
  assert.match(copy.cause, /exceed SIGMA’s extracted-text limit/);
  assert.doesNotMatch(copy.cause, /\d+,\d+/);
});

test('source warnings are individual, session-local, and deduplicated by event sequence', () => {
  const failure = (sequence, message) => ({ sequence, kind: 'source_material.source_failed', message });
  const first = failure(2, 'first (http_403)');
  const second = failure(3, 'second (timeout)');
  const events = [second, first, first];
  assert.deepEqual(currentSourceMaterialWarnings(events), [
    { sequence: 2, message: first.message }, { sequence: 3, message: second.message },
  ]);
  assert.deepEqual(currentSourceMaterialWarnings(events), currentSourceMaterialWarnings(events));
  assert.deepEqual(currentSourceMaterialWarnings([]), []);
});

test('resume clears old notices and a new failure is independently dismissible', () => {
  const old = { sequence: 2, kind: 'source_material.source_failed', message: 'same link (http_403)' };
  const resumed = { sequence: 4, kind: 'resumed' };
  const retry = { ...old, sequence: 5 };
  assert.deepEqual(currentSourceMaterialWarnings([old, resumed]), []);
  assert.deepEqual(currentSourceMaterialWarnings([old, resumed, retry]), [
    { sequence: 5, message: retry.message },
  ]);
  assert.deepEqual(currentSourceMaterialWarnings([old, resumed, retry,
    { sequence: 6, kind: 'source_material.compilation.completed' }]), []);
  assert.deepEqual(currentSourceMaterialWarnings([old,
    { sequence: 3, kind: 'source_material.selection_refreshed' }]), []);
});


test('settled unavailable sources remain visible after completion and resume', () => {
  const events = [{ sequence: 6, kind: 'source_material.compilation.completed' },
    { sequence: 7, kind: 'resumed' }];
  const stage = { status: 'completed', sources: [
    { id: 'first', status: 'retrieved' },
    { id: 'second', status: 'unavailable', url: 'https://example.org/blocked', reason: 'http_403' },
  ] };
  assert.deepEqual(currentSourceMaterialWarnings(events, stage), [
    { sequence: -2, message: 'https://example.org/blocked (http_403)' },
  ]);
  assert.deepEqual(currentSourceMaterialWarnings([], stage), currentSourceMaterialWarnings(events, stage));
});

test('warning summary counts every source and retains distinct recorded failure types', () => {
  const messages = [
    'https://example.org/a (http_403)',
    'https://example.org/b (http_403)',
    'https://example.org/c (timeout)',
    'https://example.org/d (http_404)',
    'Historical free text',
  ].map(message => ({ message }));
  assert.equal(summarizeSourceMaterialWarnings(messages),
    'HTTP 403: 2 · timeout: 1 · HTTP 404: 1 · Other recorded failure: 1');
  assert.equal(summarizeSourceMaterialWarnings(messages.slice(1)),
    'HTTP 403: 1 · timeout: 1 · HTTP 404: 1 · Other recorded failure: 1');
  assert.equal(summarizeSourceMaterialWarnings([]), '');
  assert.equal(summarizeSourceMaterialWarnings([messages[0], messages[0]]), 'HTTP 403: 2');
});


test('nonpolicy redirect recovery explains the gap and offers a permitted PDF import', () => {
  const message = 'https://example.org/article (robots_redirect_nonpolicy)';
  const settled = sourceMaterialWarningRecovery(message, true);
  assert.match(settled, /not a usable policy/);
  assert.match(settled, /did not retrieve the document/);
  assert.match(settled, /does not establish an access denial/);
  assert.match(settled, /saving is permitted/);
  assert.match(settled, /12 MiB/);
  assert.match(settled, /original URL/);
  assert.match(settled, /next intended source-selection change/);
  assert.match(sourceMaterialWarningRecovery(message, false), /Resume when ready/);
  assert.equal(sourceMaterialWarningRecovery('https://example.org/denied (robots_disallowed)', true), null);
  assert.equal(sourceMaterialWarningRecovery('https://example.org/denied (http_403)', true), null);
  assert.equal(sourceMaterialWarningRecovery('https://example.org/other (robots_policy_unavailable)', true), null);
  const warnings = [{ message }];
  assert.equal(summarizeSourceMaterialWarnings(warnings), 'robots_redirect_nonpolicy: 1');
});
