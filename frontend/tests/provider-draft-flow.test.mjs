import test from 'node:test';
import assert from 'node:assert/strict';
import {
  openDraft, draftActions, beginDraftAction, interruptDraftRead, acceptDraftView,
  failDraftAction, dismissDraftError, retryDraftAction, retireDraft,
} from '../src/provider-draft-flow.ts';

const base = { id: 'draft-one', revision: 'r1', slot: 'secondary',
  step: 'provider', allowed: ['choose', 'back'], test: 'not_tested', published: false };
const projection = (step, patch = {}) => ({ ...base, step, ...patch });
const advance = (flow, action, view) => {
  const started = beginDraftAction(flow, action);
  assert.ok(started.pending, action);
  return acceptDraftView(started, started.pending, view);
};
const ready = () => openDraft(projection('test', {
  allowed: ['test', 'back', 'status'], original: 'original-operation',
}));

test('one server-projected step at a time; method and key choices do not publish', () => {
  let flow = openDraft(base);
  flow = advance(flow, 'choose', projection('method', {revision: 'r2'}));
  flow = advance(flow, 'choose', projection('key', {revision: 'r3', allowed: ['authorize', 'back']}));
  flow = advance(flow, 'authorize', projection('catalog', {revision: 'r4', allowed: ['verify', 'back']}));
  flow = advance(flow, 'verify', projection('model', {revision: 'r5'}));
  flow = advance(flow, 'choose', projection('thinking', {revision: 'r6'}));
  flow = advance(flow, 'choose', projection('test', {revision: 'r7', allowed: ['back', 'status'], test: 'unavailable'}));
  assert.deepEqual(draftActions(flow), ['back']);
  assert.equal(beginDraftAction(flow, 'commit'), flow);
  assert.equal(beginDraftAction(flow, 'test'), flow);
  assert.equal(flow.view.published, false);
});

test('Back interrupts metadata, rejects late response and preserves slot identity', () => {
  const start = openDraft(projection('catalog', {allowed: ['verify', 'back']}));
  const reading = beginDraftAction(start, 'verify');
  const interrupted = interruptDraftRead(reading);
  const goingBack = beginDraftAction(interrupted, 'back');
  assert.equal(acceptDraftView(goingBack, reading.pending, projection('model')), goingBack);
  assert.equal(acceptDraftView(goingBack, goingBack.pending, projection('method', {slot: 'primary'})), goingBack);
  const back = acceptDraftView(goingBack, goingBack.pending, projection('method', {revision: 'r2'}));
  assert.equal(back.view.step, 'method');
  assert.equal(back.view.slot, 'secondary');
  assert.equal(back.pending, undefined);
});

test('one toast; retry repeats failed nonbillable step without losing earlier choices', () => {
  const reading = beginDraftAction(openDraft(projection('catalog', {allowed: ['verify', 'back']})), 'verify');
  const failed = failDraftAction(reading, reading.pending, 'Catalog unavailable', 'not_sent');
  assert.deepEqual(failed.error, {message: 'Catalog unavailable', retry: 'verify'});
  assert.equal(failed.view, reading.view);
  const retry = retryDraftAction(failed);
  assert.equal(retry.pending.action, 'verify');
  assert.notEqual(retry.pending.serial, reading.pending.serial);
  assert.equal(retry.error, undefined);
  assert.equal(dismissDraftError(failed).error, undefined);
});

test('ambiguous original send can only reconcile that operation, never resend', () => {
  const sending = beginDraftAction(ready(), 'test');
  assert.equal(beginDraftAction(sending, 'test'), sending);
  assert.equal(interruptDraftRead(sending), sending);
  const failed = failDraftAction(sending, sending.pending, 'Unknown response');
  assert.deepEqual(draftActions(failed), ['status']);
  const retry = retryDraftAction(failed);
  assert.equal(retry.pending.action, 'status');
  assert.equal(retry.pending.original, 'original-operation');
  const wrong = projection('commit', {test: 'verified', original: 'different-operation', allowed: ['commit']});
  assert.equal(acceptDraftView(retry, retry.pending, wrong), retry);
  const valid = {...wrong, original: 'original-operation'};
  const resolved = acceptDraftView(retry, retry.pending, valid);
  assert.equal(resolved.recover, undefined);
  assert.deepEqual(draftActions(resolved), ['commit']);
});

test('definitively unsubmitted test can be retried, unavailable cannot', () => {
  const sending = beginDraftAction(ready(), 'test');
  const failed = failDraftAction(sending, sending.pending, 'No request sent', 'not_sent');
  assert.equal(retryDraftAction(failed).pending.action, 'test');
  const unavailable = openDraft(projection('test', {
    test: 'unavailable', original: 'blocked', allowed: ['test', 'commit', 'back'],
  }));
  assert.deepEqual(draftActions(unavailable), ['back']);
  const noOriginal = openDraft(projection('test', {allowed: ['test']}));
  assert.deepEqual(draftActions(noOriginal), []);
});

test('metadata and wrong receipt cannot invent physical success or publish', () => {
  const reading = beginDraftAction(openDraft(projection('catalog', {allowed: ['verify']})), 'verify');
  assert.equal(acceptDraftView(reading, reading.pending, projection('commit', {
    test: 'verified', original: 'fake', allowed: ['commit'],
  })), reading);
  assert.equal(acceptDraftView(reading, reading.pending, projection('complete', {published: true})), reading);
  const sending = beginDraftAction(ready(), 'test');
  assert.equal(acceptDraftView(sending, sending.pending, projection('commit', {
    test: 'verified', original: 'wrong', allowed: ['commit'],
  })), sending);
});

test('only verified exact test may advance to automatic atomic commit', () => {
  const sending = beginDraftAction(ready(), 'test');
  const proven = acceptDraftView(sending, sending.pending, projection('commit', {
    revision: 'r2', allowed: ['commit', 'status', 'back'], test: 'verified', original: 'original-operation',
  }));
  assert.equal(proven.view.published, false);
  const committing = beginDraftAction(proven, 'commit');
  const uncertain = failDraftAction(committing, committing.pending, 'Commit acknowledgement lost');
  assert.deepEqual(draftActions(uncertain), ['status']);
  const status = retryDraftAction(uncertain);
  const published = acceptDraftView(status, status.pending, projection('complete', {
    revision: 'r3', allowed: [], test: 'verified', original: 'original-operation', published: true,
  }));
  assert.equal(published.view.published, true);
  assert.deepEqual(draftActions(published), []);
});

test('Back clears proof; closing fences late results and retains unresolved receipt', () => {
  const sending = beginDraftAction(ready(), 'test');
  const proven = acceptDraftView(sending, sending.pending, projection('commit', {
    test: 'verified', original: 'original-operation', allowed: ['commit', 'back'],
  }));
  const back = advance(proven, 'back', projection('thinking', {revision: 'r2'}));
  assert.equal(back.view.original, undefined);
  assert.equal(back.view.test, 'not_tested');
  assert.equal(beginDraftAction(back, 'commit'), back);
  const closed = retireDraft(sending);
  assert.equal(closed.recover.original, 'original-operation');
  assert.equal(acceptDraftView(closed, sending.pending, proven.view), closed);
  assert.deepEqual(draftActions(closed), []);
});
