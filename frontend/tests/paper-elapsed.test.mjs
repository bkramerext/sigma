import assert from 'node:assert/strict';
import test from 'node:test';
import { PaperElapsedProjection, scoringActivityLabel } from '../src/paper-elapsed.ts';

test('whole elapsed survives interleaved stale polling, score and saved handoff', () => {
  const clock = new PaperElapsedProjection();
  const active = { status: 'active', started_at: '2026-12-03T10:00:00Z' };
  assert.equal(clock.observe('run8', { ...active, elapsed_seconds: 540 }), 540);
  assert.equal(clock.observe('run8', { ...active, elapsed_seconds: 720 }), 720);
  assert.equal(clock.observe('run8', { ...active, elapsed_seconds: 540 }), 720);
  assert.equal(clock.observe('run8', { ...active, elapsed_seconds: 780 }, 'paper8'), 780);
  assert.equal(clock.saved('paper8', 540), 780);
  assert.equal(clock.observe('run8', { status: 'complete', elapsed_seconds: 781 }, 'paper8'), 781);
  assert.equal(clock.observe('run8', { ...active, elapsed_seconds: 999 }, 'paper8'), 781);
  assert.equal(clock.saved('paper8', 540), 781);
  assert.equal(clock.saved('other', 120), 120);
  assert.equal(new PaperElapsedProjection().saved('paper8', 781), 781);
});

test('resume accumulates work, explicit rewind starts a distinct clock', () => {
  const clock = new PaperElapsedProjection();
  clock.observe('run', { status: 'interrupted', elapsed_seconds: 90, started_at: '2026-12-03T10:00:00Z' });
  assert.equal(clock.observe('run', { status: 'active', elapsed_seconds: 91, started_at: '2026-12-03T10:01:00Z' }), 91);
  assert.equal(clock.observe('run', { status: 'interrupted', elapsed_seconds: 0, started_at: '2026-12-03T10:02:00Z' }), 0);
  assert.equal(clock.observe('run', { status: 'active', elapsed_seconds: 12, started_at: '2026-12-03T10:02:00Z' }), 12);
});

test('scoring activity uses bounded status phrases, not raw diagnostic prose', () => {
  assert.equal(scoringActivityLabel('Waiting for scoring lock'), 'Waiting');
  assert.equal(scoringActivityLabel('Preparing scoring transport'), 'Preparing');
  assert.equal(scoringActivityLabel('Receiving scoring response'), 'Receiving');
  assert.equal(scoringActivityLabel('Saving score'), 'Saving');
  assert.equal(scoringActivityLabel('Detailed internal model/process explanation'), 'Evaluating');
});

test('delayed rewind cannot reset newer attempt; distinct legacy runs remain independent', () => {
  const clock = new PaperElapsedProjection();
  const older = '2026-12-03T10:00:00Z', newer = '2026-12-03T10:01:00Z';
  clock.observe('legacy-id-1', { status: 'active', started_at: newer, elapsed_seconds: 700 });
  assert.equal(clock.observe('legacy-id-1', { status: 'interrupted', started_at: older, elapsed_seconds: 0 }), 700);
  assert.equal(clock.observe('legacy-id-1', { status: 'complete', started_at: newer, elapsed_seconds: 650 }, 'paper1'), 650);
  assert.equal(clock.saved('paper1', 500), 650);
  assert.equal(clock.observe('legacy-id-2', { status: 'active', started_at: newer, elapsed_seconds: 5 }), 5);
});
