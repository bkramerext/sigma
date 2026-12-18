import test from 'node:test';
import assert from 'node:assert/strict';
import { compactModelName, shortModelPillLine, pillWidthCandidates, modelDisplayLabel } from '../src/model-pill-label.ts';

const model = {id: 'sol', label: 'Sol · Balanced ($$)', relative_cost: '$$', availability: 'available',
  efforts: [{id:'medium', label:'Medium'}, {id:'extra-high', label:'Extra High'}]};

test('compact model label removes redundant tier and shows Pro only when chosen', () => {
  assert.equal(compactModelName(model), 'Sol');
  assert.equal(shortModelPillLine(model, 'Medium'), 'Sol $$ · Medium');
  assert.equal(shortModelPillLine(model, 'Medium', 'pro'), 'Sol $$ · Medium · Pro');
  assert.equal(shortModelPillLine(model, 'Medium', 'standard'), 'Sol $$ · Medium');
});
test('width reserves every eligible model and Thinking, plus Pro if applicable', () => {
  const options = pillWidthCandidates([model, {...model, id:'astra', label:'Astra · Advanced ($$$)', relative_cost:'$$$'}], true);
  assert.ok(options.includes('Sol $$ · Extra High · Pro'));
  assert.ok(options.includes('Astra $$$ · Medium · Pro'));
  assert.ok(options.includes('Astra $$$ · Extra High'));
  assert.equal(pillWidthCandidates([model], false).length, 2);
});
test('unadorned model names retain their identity', () => {
  assert.equal(shortModelPillLine({...model, label:'Gemini 4 Neon', relative_cost:'$'}, 'High'), 'Gemini 4 Neon $ · High');
});

test('dropdown labels preserve existing parenthesized and trailing cost tiers exactly once', () => {
  for (const [label, cost] of [['Luna · Economy ($)', '$'], ['Sol · Balanced ($$)', '$$'], ['Astra · Advanced ($$$)', '$$$'], ['Sol $$', '$$'], ['Sol · $$', '$$'], ['Sol ($$)', '$$']]) {
    const entry = {...model, label, relative_cost:cost};
    assert.equal(modelDisplayLabel(entry), label);
    assert.equal(shortModelPillLine(entry, 'Medium'), label.split(/[ ·(]/)[0] + ' ' + cost + ' · Medium');
  }
  assert.equal(modelDisplayLabel({...model, label:'Sol'}), 'Sol · $$');
  assert.equal(modelDisplayLabel({...model, label:'Sol', relative_cost:undefined}), 'Sol');
  assert.equal(shortModelPillLine({...model, label:'Sol ($$)', relative_cost:undefined}, 'Medium'), 'Sol $$ · Medium');
});
