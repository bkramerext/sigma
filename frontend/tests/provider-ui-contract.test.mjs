import test from 'node:test';
import assert from 'node:assert/strict';
import { effectiveConnection, preselectedProject, canConfirmProject, eligibleModels, compatibleEffort, catalogMatches, isHigherCost, providerKinds, explicitProviderKinds } from '../src/provider-ui-contract.ts';
const personal = { connection_id: 'c1', provider: 'chatgpt', availability: 'available' };
const gemini = { connection_id: 'c2', provider: 'gemini', availability: 'available' };
test('server selection is authoritative, explicit mismatch never falls back', () => {
  const base = { revision: 'r1', mode: 'auto', requested_connection_id: null, effective_connection_id: 'c2', connections: [personal, gemini] };
  assert.equal(effectiveConnection(base), gemini);
  assert.equal(effectiveConnection({ ...base, mode: 'explicit', requested_connection_id: 'c1' }), undefined);
  assert.equal(effectiveConnection({ ...base, effective_connection_id: null }), undefined);
  assert.equal(effectiveConnection({ ...base, connections: [personal, { ...gemini, availability: 'temporarily_throttled' }] }), undefined);
  assert.deepEqual(providerKinds, ['chatgpt', 'chatgpt_sponsored', 'gemini', 'claude']);
});
test('singleton preselection is data only; invalid and unauthorized manual IDs rejected', () => {
  const d = { pending_id: 'p', account_label: 'fixture', projects: [{ project_id: 'sample-project', label: 'Sample' }], discovery_status: 'ready', manual_allowed: false };
  assert.equal(preselectedProject(d), 'sample-project');
  assert.equal(preselectedProject({ ...d, projects: [...d.projects, { project_id: 'second-project', label: 'Second' }] }), '');
  assert.equal(canConfirmProject(d, 'sample-project', false), true);
  assert.equal(canConfirmProject(d, 'other-project', false), false);
  assert.equal(canConfirmProject(d, 'other-project', true), false);
  assert.equal(canConfirmProject({ ...d, manual_allowed: true, discovery_status: 'discovery_denied' }, 'other-project', true), true);
  assert.equal(canConfirmProject({ ...d, manual_allowed: true }, '../secret', true), false);
});
test('catalog and thinking capabilities are connection-specific and preserve transient status', () => {
  const m = { id: 'fixture-model', label: 'Fixture', availability: 'available', efforts: [{ id: 'custom', label: 'Custom' }], relative_cost: '$' };
  const blocked = { ...m, id: 'throttled', availability: 'temporarily_throttled' };
  const catalog = { connection_id: 'c2', revision: 'r2', selected_model_id: m.id, selected_thinking_id: 'custom', models: [m, blocked] };
  assert.deepEqual(eligibleModels(catalog), [m]);
  assert.equal(compatibleEffort(m, 'unsupported'), 'custom');
  assert.equal(catalogMatches(catalog, personal), false);
  assert.equal(catalogMatches(catalog, gemini), true);
  assert.equal(isHigherCost(m, { ...m, relative_cost: '$$' }), true);
  assert.equal(isHigherCost(m, { ...m, relative_cost: undefined }), false);
});

test('explicit selection and browse never derive an effective provider from saved history', () => {
  const base = { revision: '1', explicit_selection: true, mode: 'explicit', requested_connection_id: 'c1', effective_connection_id: 'c1', connections: [personal, gemini] };
  assert.deepEqual(explicitProviderKinds, ['chatgpt', 'chatgpt_sponsored', 'gemini']);
  assert.equal(effectiveConnection(base), personal);
  assert.equal(effectiveConnection({ ...base, mode: 'browse', model_selection_enabled: false }), undefined);
  assert.equal(effectiveConnection({ ...base, requested_connection_id: null }), undefined);
});

import { normalizedProviderLimitMessage } from '../src/provider-usage-guidance.ts';
test('normalized manual fallback distinguishes provider-specific and shared limits', () => {
  assert.match(normalizedProviderLimitMessage({ provider: 'gemini', code: 'provider_rate_limit', scope: 'provider' }), /Choose another provider/);
  assert.match(normalizedProviderLimitMessage({ provider: 'chatgpt_sponsored', code: 'sponsored_allowance', scope: 'provider' }), /Choose another provider/);
  assert.doesNotMatch(normalizedProviderLimitMessage({ provider: 'gemini', code: 'operation_cap', scope: 'shared' }), /Choose another provider/);
  assert.equal(normalizedProviderLimitMessage({ provider: 'gemini', code: 'operation_cap', scope: 'provider' }), null);
  assert.equal(normalizedProviderLimitMessage({ provider: 'gemini', code: 'unknown', scope: 'provider' }), null);
});
