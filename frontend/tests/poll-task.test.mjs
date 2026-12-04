import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createPollTask } from '../src/poll-task.ts';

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
