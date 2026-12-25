import test from 'node:test';
import assert from 'node:assert/strict';
import { nextHigherCostModel, nextHigherThinking } from '../src/model-cycle.ts';
import { eligibleModels } from '../src/provider-ui-contract.ts';

const fixture = (overrides = {}) => ({
  connection_id: 'verified-sponsored',
  revision: 'r1',
  selected_model_id: 'astra',
  selected_thinking_id: 'medium',
  models: [
    { id: 'sol', label: 'Sol', relative_cost: '$$', availability: 'available', efforts: [{ id: 'medium', label: 'Medium' }] },
    { id: 'astra', label: 'Astra', relative_cost: '$$$', availability: 'available', efforts: [{ id: 'medium', label: 'Medium' }] },
    { id: 'luna', label: 'Luna', relative_cost: '$', availability: 'available', efforts: [{ id: 'medium', label: 'Medium' }] },
  ],
  ...overrides,
});

test('both role pills ascend in cost and wrap to the cheapest model', () => {
  const catalog = fixture();
  const steps = [];
  let current = 'luna';
  for (let index = 0; index < 3; index += 1) {
    const next = nextHigherCostModel(eligibleModels(catalog), current);
    assert.ok(next);
    steps.push(next.id);
    current = next.id;
  }
  assert.deepEqual(steps, ['sol', 'astra', 'luna']);
});

test('rotation ignores unavailable and unverified model choices', () => {
  const catalog = fixture({ models: [
    ...fixture().models,
    { id: 'unavailable', label: 'Unavailable', relative_cost: '$', availability: 'unavailable', efforts: [{ id: 'medium', label: 'Medium' }] },
    { id: 'no-effort', label: 'No Thinking', relative_cost: '$', availability: 'available', efforts: [] },
  ] });
  assert.equal(nextHigherCostModel(eligibleModels(catalog), 'sol')?.id, 'astra');
  assert.equal(nextHigherCostModel(eligibleModels(catalog), 'luna')?.id, 'sol');
  assert.equal(nextHigherCostModel(eligibleModels(catalog), 'unknown'), null);
  assert.equal(nextHigherCostModel(eligibleModels(fixture({ models: [catalog.models[0]] })), 'sol'), null);
});

test('models at equal price stay deterministic', () => {
  const catalog = fixture({ models: [
    { id: 'beta', label: 'Beta', relative_cost: '$$', availability: 'available', efforts: [{ id: 'medium', label: 'Medium' }] },
    { id: 'alpha', label: 'Alpha', relative_cost: '$$', availability: 'available', efforts: [{ id: 'medium', label: 'Medium' }] },
  ] });
  const next = nextHigherCostModel(eligibleModels(catalog), 'beta');
  assert.equal(next?.id, 'alpha');
  assert.equal(nextHigherCostModel(eligibleModels(catalog), 'alpha')?.id, 'beta');
});

test('thinking ascends through supported levels and wraps, irrespective of catalog order', () => {
  const efforts = ['high', 'extra-high', 'low', 'medium'].map(id => ({id, label: id}));
  for (const [current, next] of [['low', 'medium'], ['medium', 'high'], ['high', 'extra-high'], ['extra-high', 'low']]) {
    assert.equal(nextHigherThinking(efforts, current)?.id, next);
  }
  assert.equal(nextHigherThinking([efforts[0]], 'high'), null);
  assert.equal(nextHigherThinking(efforts, 'unavailable'), null);
  const custom = ['dynamic-b', 'dynamic-a'].map(id => ({id, label: id}));
  assert.equal(nextHigherThinking(custom, 'dynamic-b')?.id, 'dynamic-a');
});
