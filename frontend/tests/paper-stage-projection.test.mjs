import assert from 'node:assert/strict';
import test from 'node:test';
import {
  paperScoreStep, paperStagesForProgress, paperStepIsEditorialRevision,
  paperUnfinishedStagesForProgress, paperUsesEditorialRevision,
} from '../src/paper-stage-projection.ts';

test('legacy runs retain the original paper stage order and restart mapping', () => {
  const progress = { stage: 'validation' };
  assert.equal(paperUsesEditorialRevision(progress), false);
  assert.deepEqual(paperStagesForProgress(progress).map(stage => stage.label), [
    'Starting', 'Review publication standards', 'Extract evidence', 'Planning',
    'Write sections', 'Validate', 'Proofread', 'Generate PDF', 'Score', 'Finish',
  ]);
  assert.equal(paperScoreStep(progress), 8);
  assert.deepEqual(paperUnfinishedStagesForProgress(progress), [
    'started', 'review', 'evidence', 'planning', 'writing', 'validation',
    'typesetting', 'pdf', null, null,
  ]);
});

test('policy-v1 runs insert Editorial Revision without shifting legacy checkpoints', () => {
  const progress = { stage: 'validation', editorial_stage_version: 1 };
  assert.equal(paperUsesEditorialRevision(progress), true);
  assert.deepEqual(paperStagesForProgress(progress).map(stage => stage.label), [
    'Starting', 'Review publication standards', 'Extract evidence', 'Planning',
    'Write sections', 'Editorial Revision', 'Validate', 'Proofread', 'Generate PDF',
    'Score', 'Finish',
  ]);
  assert.equal(paperScoreStep(progress), 9);
  assert.equal(paperStepIsEditorialRevision(5, progress), true);
  assert.equal(paperStepIsEditorialRevision(5, { stage: 'validation' }), false);
  assert.deepEqual(paperUnfinishedStagesForProgress(progress), [
    'started', 'review', 'evidence', 'planning', 'writing', null,
    'validation', 'typesetting', 'pdf', null, null,
  ]);
});

test('new queued runs show Editorial Revision before generation progress arrives', () => {
  const progress = { stage: 'queued', editorial_stage_version: 1 };
  const stages = paperStagesForProgress(progress);
  assert.equal(stages.length, 11);
  assert.equal(stages[5].label, 'Editorial Revision');
});

test('the live editorial_revision stage activates the new progress view before the marker persists', () => {
  const progress = { stage: 'editorial_revision' };
  assert.equal(paperUsesEditorialRevision(progress), true);
  assert.equal(paperStagesForProgress(progress)[5].stages[0], 'editorial_revision');
});
