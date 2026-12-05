import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createPollTask, finishRead } from '../src/poll-task.ts';

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

test('slow reads stay single-flight and resume after settling', async () => {
  const wait = deferred();
  let count = 0;
  const task = createPollTask(async () => { count++; await wait.promise; });
  const first = task.tick();
  await Promise.all([task.tick(), task.tick(), task.tick()]);
  assert.equal(count, 1);
  wait.resolve();
  await first;
  await task.tick();
  assert.equal(count, 2);
  task.dispose();
});

test('disposing aborts an outstanding read and prevents later ticks or publication', async () => {
  const wait = deferred();
  let received;
  let published = 0;
  let count = 0;
  const task = createPollTask(async signal => {
    received = signal;
    count++;
    await wait.promise;
    if (!signal.aborted) published++;
  });
  const first = task.tick();
  task.dispose();
  assert.equal(received.aborted, true);
  await task.tick();
  wait.resolve();
  await first;
  await task.tick();
  assert.equal(count, 1);
  assert.equal(published, 0);
});

test('deadline aborts hung cooperative reads and permits recovery', async () => {
  let count = 0;
  const task = createPollTask(async signal => {
    count++;
    await new Promise(resolve => signal.addEventListener('abort', resolve, { once: true }));
  }, 5);
  try {
    await task.tick();
    await task.tick();
    assert.equal(count, 2);
  } finally { task.dispose(); }
});

test('rejection releases the gate for a later retry', async () => {
  let count = 0;
  const task = createPollTask(async () => {
    if (++count === 1) throw new Error('read failed');
  });
  try {
    await assert.rejects(task.tick(), /read failed/);
    await task.tick();
    assert.equal(count, 2);
  } finally { task.dispose(); }
});

test('early parallel read rejection preserves the original error and aborts a held sibling', async () => {
  const controller = new AbortController();
  const failure = new Error('library read failed');
  let outstanding = 1;
  let finalized = false;
  const held = new Promise((resolve, reject) => {
    controller.signal.addEventListener('abort', () => {
      outstanding--;
      reject(controller.signal.reason);
    }, { once: true });
  });
  async function refresh() {
    try {
      await Promise.all([Promise.reject(failure), held]);
    } finally {
      finishRead(controller, () => {
        assert.equal(controller.signal.aborted, false);
        assert.equal(outstanding, 1);
        finalized = true;
      });
    }
  }
  await assert.rejects(refresh(), error => error === failure);
  assert.equal(finalized, true);
  assert.equal(controller.signal.aborted, true);
  assert.equal(outstanding, 0);
});

test('read finalization also aborts siblings if finalization throws', () => {
  const controller = new AbortController();
  const failure = new Error('finalization failed');
  assert.throws(() => finishRead(controller, () => { throw failure; }), error => error === failure);
  assert.equal(controller.signal.aborted, true);
});
