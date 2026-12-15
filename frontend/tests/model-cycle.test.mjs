import test from 'node:test';
import assert from 'node:assert/strict';
import { nextLowerCostModel } from '../src/model-cycle.ts';
import { eligibleModels, isHigherCost } from '../src/provider-ui-contract.ts';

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

test('both role pills descend in cost; only the cheap-to-expensive wrap confirms', () => {
  const catalog = fixture();
  const steps = [];
  let current = catalog.selected_model_id;
  for (let index = 0; index < 3; index += 1) {
    const next = nextLowerCostModel(eligibleModels(catalog), current);
    assert.ok(next);
    const previous = catalog.models.find(model => model.id === current);
    steps.push({ id: next.id, confirm: isHigherCost(previous, next) });
    current = next.id;
  }
  assert.deepEqual(steps, [
    { id: 'sol', confirm: false },
    { id: 'luna', confirm: false },
    { id: 'astra', confirm: true },
  ]);
});

test('rotation ignores unavailable and unverified model choices', () => {
  const catalog = fixture({ models: [
    ...fixture().models,
    { id: 'unavailable', label: 'Unavailable', relative_cost: '$', availability: 'unavailable', efforts: [{ id: 'medium', label: 'Medium' }] },
    { id: 'no-effort', label: 'No Thinking', relative_cost: '$', availability: 'available', efforts: [] },
  ] });
  assert.equal(nextLowerCostModel(eligibleModels(catalog), 'sol')?.id, 'luna');
  assert.equal(nextLowerCostModel(eligibleModels(catalog), 'luna')?.id, 'astra');
  assert.equal(nextLowerCostModel(eligibleModels(catalog), 'unknown'), null);
  assert.equal(nextLowerCostModel(eligibleModels(fixture({ models: [catalog.models[0]] })), 'sol'), null);
});

test('models at equal price stay deterministic and do not trigger cost confirmation', () => {
  const catalog = fixture({ models: [
    { id: 'beta', label: 'Beta', relative_cost: '$$', availability: 'available', efforts: [{ id: 'medium', label: 'Medium' }] },
    { id: 'alpha', label: 'Alpha', relative_cost: '$$', availability: 'available', efforts: [{ id: 'medium', label: 'Medium' }] },
  ] });
  const next = nextLowerCostModel(eligibleModels(catalog), 'beta');
  assert.equal(next?.id, 'alpha');
  assert.equal(isHigherCost(catalog.models[0], next), false);
});
