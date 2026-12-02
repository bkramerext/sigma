import assert from 'node:assert/strict';
import test from 'node:test';
import { activatePaperScoreStep, preferredPaperScore } from '../src/paper-score-action.ts';

test('a completed Scored step opens its saved score instead of rescoring', () => {
  const calls = [];
  activatePaperScoreStep(true, () => calls.push('view'), () => calls.push('score'));
  assert.deepEqual(calls, ['view']);
});

test('a paper without a saved score retries through the cache-safe scoring path', () => {
  const calls = [];
  activatePaperScoreStep(false, () => calls.push('view'), () => calls.push('score'));
  assert.deepEqual(calls, ['score']);
});

test('v4 quality selection excludes material failures and unknown coverage at both thresholds', () => {
  for (const threshold of [50, 70]) {
    assert.equal(preferredPaperScore({ rubric_version: 3, total: 76 }, threshold), true);
    assert.equal(preferredPaperScore({ rubric_version: 4, total: 99 }, threshold), false);
    for (const disposition of ['material_failure', 'unverified']) {
      assert.equal(preferredPaperScore({ rubric_version: 4, total: 99,
        editorial_assessment: { disposition, coverage_status: 'bounded_review' } }, threshold), false);
    }
    for (const disposition of ['useful', 'useful_partial']) {
      assert.equal(preferredPaperScore({ rubric_version: 4, total: 80,
        editorial_assessment: { disposition, coverage_status: 'unverified' } }, threshold), false);
      assert.equal(preferredPaperScore({ rubric_version: 4, total: 80,
        editorial_assessment: { disposition, coverage_status: 'bounded_review' } }, threshold), true);
    }
  }
});
