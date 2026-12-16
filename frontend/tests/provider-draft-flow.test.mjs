import test from 'node:test';
import assert from 'node:assert/strict';
import {
  openDraft, draftActions, beginDraftAction, interruptDraftRead, acceptDraftView,
  failDraftAction, dismissDraftError, retryDraftAction, retireDraft, automaticDraftAction,
} from '../src/provider-draft-flow.ts';

const base = { id: 'draft-one', revision: 'r1', slot: 'secondary',
  step: 'provider', allowed: ['choose', 'back'], test: 'not_tested', published: false, recovery: null, expired: false, commitPolicy: 'none' };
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
  const rejected = acceptDraftView(goingBack, goingBack.pending, projection('method', {slot: 'primary'}));
  assert.equal(rejected.pending, undefined);
  assert.equal(rejected.needsRefresh, true);
  assert.deepEqual(draftActions(rejected), []);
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
  const wrong = projection('commit', {test: 'verified', original: 'different-operation', allowed: ['commit'], commitPolicy: 'automatic'});
  const rejected = acceptDraftView(retry, retry.pending, wrong);
  assert.equal(rejected.pending, undefined);
  assert.deepEqual(draftActions(rejected), ['status']);
  const second = retryDraftAction(rejected);
  const valid = {...wrong, original: 'original-operation'};
  const resolved = acceptDraftView(second, second.pending, valid);
  assert.equal(resolved.recover, undefined);
  assert.deepEqual(draftActions(resolved), ['commit']);
});

test('definitively unsubmitted test can be retried, unavailable cannot', () => {
  const sending = beginDraftAction(ready(), 'test');
  const failed = failDraftAction(sending, sending.pending, 'No request sent', 'not_sent');
  assert.equal(retryDraftAction(failed).pending.action, 'test');
  const unavailable = openDraft(projection('test', {
    test: 'unavailable', original: 'blocked', allowed: ['test', 'back'],
  }));
  assert.deepEqual(draftActions(unavailable), ['back']);
  const noOriginal = openDraft(projection('test', {allowed: ['test']}));
  assert.deepEqual(draftActions(noOriginal), []);
});

test('metadata and wrong receipt cannot invent physical success or publish', () => {
  const reading = beginDraftAction(openDraft(projection('catalog', {allowed: ['verify']})), 'verify');
  const fake = acceptDraftView(reading, reading.pending, projection('commit', {
    test: 'verified', original: 'fake', allowed: ['commit'], commitPolicy: 'automatic',
  }));
  assert.equal(fake.pending, undefined);
  assert.equal(fake.needsRefresh, true);
  assert.equal(automaticDraftAction(fake), null);
  const premature = acceptDraftView(reading, reading.pending, projection('complete', {published: true}));
  assert.equal(premature.view.published, false);
  assert.equal(premature.pending, undefined);
  const sending = beginDraftAction(ready(), 'test');
  const wrong = acceptDraftView(sending, sending.pending, projection('commit', {
    test: 'verified', original: 'wrong', allowed: ['commit'], commitPolicy: 'automatic',
  }));
  assert.equal(wrong.pending, undefined);
  assert.deepEqual(draftActions(wrong), ['status']);
});

test('only verified exact test may advance to automatic atomic commit', () => {
  const sending = beginDraftAction(ready(), 'test');
  const proven = acceptDraftView(sending, sending.pending, projection('commit', {
    revision: 'r2', allowed: ['commit', 'status', 'back'], commitPolicy: 'automatic', test: 'verified', original: 'original-operation',
  }));
  assert.equal(proven.view.published, false);
  assert.equal(automaticDraftAction(proven), 'commit');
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
    test: 'verified', original: 'original-operation', allowed: ['commit', 'back'], commitPolicy: 'automatic',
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

test('authoritative reopen after reload recovers an original operation even on expiry', () => {
  const recovery = {action: 'test', original: 'original-operation', revision: 'r1'};
  const resumed = openDraft(projection('test', {
    revision: 'r2', test: 'unknown', original: recovery.original, recovery, expired: true, allowed: [],
  }));
  assert.deepEqual(draftActions(resumed), ['status']);
  const status = beginDraftAction(resumed, 'status');
  assert.equal(status.pending.revision, 'r1');
  assert.equal(status.pending.original, recovery.original);
  const settled = acceptDraftView(status, status.pending, projection('commit', {
    revision: 'r3', original: recovery.original, test: 'verified', expired: true, allowed: [],
  }));
  assert.equal(settled.recover, undefined);
  assert.equal(automaticDraftAction(settled), null);
  assert.deepEqual(draftActions(settled), []);
});

test('authoritative reopen after uncertain publication requires original receipt', () => {
  const recovery = {action: 'commit', original: 'original-operation', revision: 'r2'};
  const resumed = openDraft(projection('commit', {
    revision: 'r3', test: 'verified', original: recovery.original, recovery, allowed: ['status'],
  }));
  assert.equal(automaticDraftAction(resumed), null);
  const status = beginDraftAction(resumed, 'status');
  const published = acceptDraftView(status, status.pending, projection('complete', {
    revision: 'r4', test: 'verified', original: recovery.original, published: true, allowed: [],
  }));
  assert.equal(published.view.published, true);
  assert.equal(published.recover, undefined);
});

test('reopening cannot accept an old callback with the same revision and serial', () => {
  const first = beginDraftAction(ready(), 'test');
  const second = beginDraftAction(ready(), 'test');
  assert.equal(first.pending.serial, second.pending.serial);
  const result = projection('commit', {
    revision: 'r2', test: 'verified', original: 'original-operation', allowed: ['commit'], commitPolicy: 'automatic',
  });
  assert.equal(acceptDraftView(second, first.pending, result), second);
  const current = acceptDraftView(second, second.pending, result);
  assert.equal(automaticDraftAction(current), 'commit');
});

test('an invalid authoritative projection and uncertain staged write fail closed', () => {
  const broken = openDraft(projection('test', {test: 'unknown', allowed: ['test']}));
  assert.deepEqual(draftActions(broken), []);
  assert.equal(broken.needsRefresh, true);
  const choosing = beginDraftAction(openDraft(base), 'choose');
  const failure = failDraftAction(choosing, choosing.pending, 'Request outcome unknown');
  assert.equal(failure.needsRefresh, true);
  assert.equal(failure.pending, undefined);
  assert.equal(retryDraftAction(failure), failure);
  assert.deepEqual(draftActions(dismissDraftError(failure)), []);
});

test('status may establish definitive no-send, but transport errors cannot clear recovery', () => {
  const sending = beginDraftAction(ready(), 'test');
  const unknown = failDraftAction(sending, sending.pending, 'Unknown');
  const status = retryDraftAction(unknown);
  const failed = failDraftAction(status, status.pending, 'Status unavailable', 'not_sent');
  assert.deepEqual(draftActions(failed), ['status']);
  const reading = retryDraftAction(failed);
  const unsubmitted = acceptDraftView(reading, reading.pending, projection('test', {
    test: 'unsubmitted', original: 'original-operation', allowed: ['test', 'back'],
  }));
  assert.equal(unsubmitted.recover, undefined);
  assert.deepEqual(draftActions(unsubmitted), ['test', 'back']);
});

test('failed publication cannot auto-replay when the toast is dismissed', () => {
  const sending = beginDraftAction(ready(), 'test');
  const proven = acceptDraftView(sending, sending.pending, projection('commit', {
    test: 'verified', original: 'original-operation', allowed: ['commit', 'status'], commitPolicy: 'automatic',
  }));
  const committing = beginDraftAction(proven, 'commit');
  const failed = failDraftAction(committing, committing.pending, 'Commit not sent', 'not_sent');
  assert.equal(automaticDraftAction(dismissDraftError(failed)), null);
  assert.equal(retryDraftAction(failed).pending.action, 'commit');
  const uncertain = failDraftAction(committing, committing.pending, 'Commit unknown');
  const status = retryDraftAction(uncertain);
  const notPublished = acceptDraftView(status, status.pending, {...proven.view, commitPolicy: 'retry_only'});
  assert.equal(notPublished.recover, undefined);
  assert.equal(automaticDraftAction(dismissDraftError(notPublished)), null);
  assert.equal(retryDraftAction(notPublished).pending.action, 'commit');
});

test('reopened rejected publication is explicit retry only, even after dismissal', () => {
  const rejected = projection('commit', {
    revision: 'r3', test: 'verified', original: 'original-operation',
    commitPolicy: 'retry_only', allowed: ['commit', 'back'],
  });
  const reopened = openDraft(rejected);
  assert.equal(automaticDraftAction(reopened), null);
  assert.equal(reopened.error.retry, 'commit');
  assert.equal(automaticDraftAction(dismissDraftError(reopened)), null);
  assert.equal(retryDraftAction(reopened).pending.action, 'commit');
  assert.equal(automaticDraftAction(openDraft(rejected)), null);
  const blocked = openDraft({...rejected, commitPolicy: 'none', allowed: ['back']});
  assert.equal(automaticDraftAction(blocked), null);
  assert.equal(beginDraftAction(blocked, 'commit'), blocked);
  const malformed = openDraft({...rejected, commitPolicy: undefined});
  assert.equal(malformed.needsRefresh, true);
  assert.deepEqual(draftActions(malformed), []);
});

test('uncertain publication cannot be reclassified as automatic by original status', () => {
  const verified = projection('commit', {
    test: 'verified', original: 'original-operation', allowed: ['commit'],
    commitPolicy: 'automatic',
  });
  const committing = beginDraftAction(openDraft(verified), 'commit');
  const unknown = failDraftAction(committing, committing.pending, 'Unknown publication');
  const status = retryDraftAction(unknown);
  const rejected = acceptDraftView(status, status.pending, verified);
  assert.equal(rejected.pending, undefined);
  assert.deepEqual(draftActions(rejected), ['status']);
  assert.equal(automaticDraftAction(rejected), null);
});
