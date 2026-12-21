import test from 'node:test';
import assert from 'node:assert/strict';
import { accountAdapterFor, cancelStagedAttempt } from '../src/provider-account-adapters.ts';
import { effectiveConnection, secondaryPillVisible, preselectedProject, canConfirmProject, parseProjectDiscovery, projectDiscoveryIssue, eligibleModels, compatibleEffort, missingModelDefaults, catalogMatches, isHigherCost, providerKinds, explicitProviderKinds, providerLabels, dialogInitialConnection, isUnchangedProviderDraft, geminiDisconnectBody, availableModes, preferredMode, modeCompatible, modeForSave, modeLabel, catalogSelectionUsable, connectionMethod, connectionForMethod } from '../src/provider-ui-contract.ts';
const personal = { connection_id: 'c1', provider: 'chatgpt', availability: 'available' };
const gemini = { connection_id: 'c2', provider: 'gemini', availability: 'available' };
test('ChatGPT connection method never substitutes another payer or slot', () => {
  const direct = { connection_id: 'key', provider: 'chatgpt', connection_method: 'api_key', availability: 'available' };
  const base = { revision: 'r1', mode: 'explicit', requested_connection_id: 'c1', effective_connection_id: 'c1', connections: [direct, personal, gemini],
    secondary: { configured: true, requested_connection_id: 'key', effective_connection_id: 'key', unavailable_reason: null } };
  assert.equal(connectionMethod(personal), 'account');
  assert.equal(connectionMethod(direct), 'api_key');
  assert.equal(connectionForMethod(base, 'chatgpt', 'account', 'primary'), personal);
  assert.equal(connectionForMethod(base, 'chatgpt', 'api_key', 'secondary'), direct);
  assert.equal(connectionForMethod(base, 'chatgpt', 'api_key', 'primary'), direct);
  assert.equal(connectionForMethod({ ...base, connections: [direct, gemini] }, 'chatgpt', 'account', 'primary'), undefined);
  const removed = { ...direct, availability: 'unavailable' };
  const after = { ...base, connections: [removed, personal, gemini], secondary: { ...base.secondary, effective_connection_id: null } };
  assert.equal(connectionForMethod(after, 'chatgpt', 'api_key', 'secondary'), removed);
  assert.equal(secondaryPillVisible(after), false);
  assert.equal(effectiveConnection(after), personal);
  assert.equal(connectionForMethod({ ...base, connections: [personal, gemini] }, 'chatgpt', 'api_key', 'primary'), undefined);
});
test('server selection is authoritative, explicit mismatch never falls back', () => {
  const base = { revision: 'r1', mode: 'auto', requested_connection_id: null, effective_connection_id: 'c2', connections: [personal, gemini] };
  assert.equal(effectiveConnection(base), gemini);
  assert.equal(effectiveConnection({ ...base, mode: 'explicit', requested_connection_id: 'c1' }), undefined);
  assert.equal(effectiveConnection({ ...base, effective_connection_id: null }), undefined);
  assert.equal(effectiveConnection({ ...base, connections: [personal, { ...gemini, availability: 'temporarily_throttled' }] }), undefined);
  assert.deepEqual(providerKinds, ['chatgpt', 'claude', 'gemini', 'chatgpt_sponsored']);
});
test('Secondary header visibility requires the exact available saved provider, not catalog evidence', () => {
  const secondary = { configured: true, requested_connection_id: 'c2', effective_connection_id: 'c2', unavailable_reason: null };
  const base = { revision: 'r1', explicit_selection: true, mode: 'explicit', requested_connection_id: 'c1', effective_connection_id: 'c1', connections: [personal, gemini], secondary };
  assert.equal(secondaryPillVisible(base), true);
  assert.equal(secondaryPillVisible({ ...base, secondary: undefined }), false);
  for (const patch of [
    { configured: false }, { effective_connection_id: null }, { requested_connection_id: null },
    { requested_connection_id: 'c1' }, { effective_connection_id: 'c1' },
    { requested_connection_id: 'missing', effective_connection_id: 'missing' },
  ]) {
    assert.equal(secondaryPillVisible({ ...base, secondary: { ...secondary, ...patch } }), false);
  }
  for (const availability of ['unavailable', 'temporarily_throttled']) {
    assert.equal(secondaryPillVisible({ ...base, connections: [personal, { ...gemini, availability }] }), false);
  }
  assert.equal(secondaryPillVisible({ ...base, connections: [personal] }), false);
  assert.equal(secondaryPillVisible({ ...base, mode: 'browse' }), false);
  assert.equal(secondaryPillVisible({ ...base, model_selection_enabled: false }), false);
  // A deliberately saved same-provider Secondary remains a separate role.
  assert.equal(secondaryPillVisible({ ...base, secondary: { ...secondary, requested_connection_id: 'c1', effective_connection_id: 'c1' } }), true);
  assert.equal(secondaryPillVisible(base), true);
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
test('project discovery distinguishes empty and unavailable from selectable projects', () => {
  const result = (status, projects, manual = true) => parseProjectDiscovery('pending', 'Account', {
    confirmation_required: true, discovery_status: status, projects, manual_allowed: manual,
  });
  const empty = result('complete', []);
  assert.equal(empty.discovery_status, 'empty');
  assert.match(projectDiscoveryIssue(empty), /No accessible Google Cloud projects/);
  assert.match(projectDiscoveryIssue(empty), /enter an authorized project ID manually/);
  assert.equal(preselectedProject(empty), '');
  assert.equal(canConfirmProject(empty, '', false), false);
  assert.equal(canConfirmProject(empty, 'authorized-project', true), true);
  const denied = result('unavailable', []);
  assert.equal(denied.discovery_status, 'discovery_denied');
  assert.match(projectDiscoveryIssue(denied), /could not be listed/);
  const noManual = result('complete', [], false);
  assert.doesNotMatch(projectDiscoveryIssue(noManual), /manually/);
  assert.equal(canConfirmProject(noManual, 'authorized-project', true), false);
  const one = result('complete', [{project_id: 'authorized-project', display_name: 'Project'}]);
  assert.equal(projectDiscoveryIssue(one), null);
  assert.equal(preselectedProject(one), 'authorized-project');
  assert.equal(canConfirmProject(one, 'authorized-project', false), true);
  assert.throws(() => result('unexpected', []), /Invalid Google Cloud project list/);
  assert.throws(() => result('complete', [{project_id: 15, display_name: 'Project'}]));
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
  assert.deepEqual(explicitProviderKinds, ['chatgpt', 'gemini', 'chatgpt_sponsored']);
  assert.equal(providerLabels.chatgpt_sponsored, 'Sponsored');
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

test('unchosen and unresolved are not persisted None; automatic selection is server authoritative', () => {
  const unchosen = { revision: '1', mode: 'explicit', explicit_selection: true, model_selection_enabled: true, requested_connection_id: null, effective_connection_id: null, connections: [personal, gemini] };
  const browse = { ...unchosen, mode: 'browse', model_selection_enabled: false };
  const unresolved = { ...unchosen, requested_connection_id: 'unresolved-legacy:chatgpt' };
  assert.equal(dialogInitialConnection(unchosen), undefined);
  assert.equal(dialogInitialConnection(unresolved), undefined);
  assert.equal(isUnchangedProviderDraft(unchosen, false, 'chatgpt', 'chatgpt', false), false);
  assert.equal(isUnchangedProviderDraft(unresolved, false, 'chatgpt', 'chatgpt', false), false);
  assert.equal(isUnchangedProviderDraft(browse, false, 'chatgpt', 'chatgpt', false), true);
  assert.equal(isUnchangedProviderDraft(browse, false, 'chatgpt', 'chatgpt', true), false);
  assert.equal(isUnchangedProviderDraft(unchosen, true, 'chatgpt', 'chatgpt', true), true);
  assert.equal(isUnchangedProviderDraft(unchosen, true, 'chatgpt', 'gemini', true), false);
  const sponsored = { connection_id: 's1', provider: 'chatgpt_sponsored', availability: 'available' };
  const auto = { ...unchosen, explicit_selection: undefined, mode: 'auto', effective_connection_id: 's1', connections: [personal, sponsored] };
  assert.equal(dialogInitialConnection(auto), sponsored);
  assert.equal(dialogInitialConnection({ ...auto, effective_connection_id: null }), undefined);
  assert.equal(dialogInitialConnection({ ...auto, connections: [personal, { ...sponsored, availability: 'unavailable' }] }), undefined);
  assert.equal(dialogInitialConnection({ ...unchosen, requested_connection_id: 'c1', connections: [{ ...personal, availability: 'unavailable' }] })?.connection_id, 'c1');
  assert.equal(dialogInitialConnection({ ...browse, requested_connection_id: 'c1', effective_connection_id: 'c1' }), undefined);
});

test('Minimal is retained by identity, not by provider-specific effort index', () => {
  const minimal = { id: 'minimal', label: 'Minimal' };
  const high = { id: 'high', label: 'High' };
  assert.equal(compatibleEffort({ efforts: [high, minimal] }, 'minimal'), 'minimal');
  assert.equal(compatibleEffort({ efforts: [high, minimal] }, 'unsupported'), 'minimal');
  assert.equal(compatibleEffort({ efforts: [minimal, high] }, 'minimal'), 'minimal');
  assert.equal(compatibleEffort({ efforts: [high] }, 'minimal'), 'high');
  assert.equal(compatibleEffort({ efforts: [] }, 'minimal'), null);
});

import { createProviderSessionFence, createGeminiSetupRequest } from '../src/provider-session-fence.ts';
const deferred = () => {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
};
test('provider generation replacement rejects late inventory and old cleanup before dispatch', async () => {
  const old = createProviderSessionFence();
  old.activate();
  const pending = deferred();
  let oldSignal;
  const read = old.run(undefined, signal => { oldSignal = signal; return pending.promise; });
  old.deactivate();
  const replacement = createProviderSessionFence();
  replacement.activate();
  assert.equal(oldSignal.aborted, true);
  assert.equal(await replacement.run(undefined, async () => 'new inventory'), 'new inventory');
  let dispatched = false;
  await assert.rejects(old.run(undefined, async () => { dispatched = true; }), { name: 'AbortError' });
  assert.equal(dispatched, false);
  pending.resolve('old inventory');
  await assert.rejects(read, { name: 'AbortError' });
  assert.equal(replacement.isActive(), true);
});

test('generation replacement fences a delayed write receipt and never clears the old journal', async () => {
  const old = createProviderSessionFence();
  old.activate();
  const pending = deferred();
  const journal = new Map([['old', 'pending'], ['new', 'pending']]);
  const controller = new AbortController();
  const receipt = old.run(controller.signal, async scoped => {
    await pending.promise;
    scoped.throwIfAborted();
    journal.delete('old');
    return 'applied';
  });
  old.deactivate();
  const replacement = createProviderSessionFence();
  replacement.activate();
  await replacement.run(undefined, async scoped => { scoped.throwIfAborted(); journal.delete('new'); });
  pending.resolve();
  await assert.rejects(receipt, { name: 'AbortError' });
  assert.deepEqual([...journal.entries()], [['old', 'pending']]);
  assert.equal(controller.signal.aborted, false);
});

test('session fence honors caller abort and keeps prior effect activation retired', async () => {
  const fence = createProviderSessionFence();
  fence.activate();
  const pending = deferred();
  const old = fence.run(undefined, () => pending.promise);
  fence.deactivate();
  fence.activate();
  pending.resolve('old');
  await assert.rejects(old, { name: 'AbortError' });
  const caller = new AbortController();
  caller.abort();
  let called = false;
  await assert.rejects(fence.run(caller.signal, async () => { called = true; }), { name: 'AbortError' });
  assert.equal(called, false);
  assert.equal(await fence.run(undefined, async () => 'current'), 'current');
});

test('Gemini disconnect binds the confirmed inventory revision only for registered execution', () => {
  assert.deepEqual(geminiDisconnectBody('connection', 'inventory-r1', true), { connection_id: 'connection', expected_revision: 'inventory-r1' });
  assert.deepEqual(geminiDisconnectBody('connection', 'inventory-r1', false), { connection_id: 'connection' });
  assert.throws(() => geminiDisconnectBody('connection', '', true), /inventory revision/);
});

test('legacy Gemini setup preserves diagnostics but fences delayed start and stale cleanup', async () => {
  const original = globalThis.fetch;
  const fence = createProviderSessionFence();
  fence.activate();
  const request = createGeminiSetupRequest(fence);
  const pending = deferred();
  const seen = [];
  globalThis.fetch = (path, init) => {
    seen.push({ path, init });
    if (path.endsWith('/start')) return pending.promise;
    return Promise.resolve(new Response(JSON.stringify({ detail: { code: 'busy' } }), { status: 409 }));
  };
  try {
    const diagnostic = await request('status', { attempt_id: 'old' });
    assert.deepEqual(diagnostic, { ok: false, status: 409, value: { detail: { code: 'busy' } } });
    await request('connections');
    assert.equal(seen[1].init.method, 'GET');
    assert.equal(seen[1].init.body, undefined);
    const start = request('start', {});
    fence.deactivate();
    assert.equal(seen[2].init.signal.aborted, true);
    await assert.rejects(request('cancel', { attempt_id: 'old' }), { name: 'AbortError' });
    pending.resolve(new Response(JSON.stringify({ attempt_id: 'old' })));
    await assert.rejects(start, { name: 'AbortError' });
    assert.equal(seen.length, 3);
  } finally {
    globalThis.fetch = original;
    fence.deactivate();
  }
});


test('mode options come exclusively from a verified available model catalog', () => {
  const model = { id: 'gpt-6.1-sol', label: 'Sol', availability: 'available', efforts: [{id: 'high', label: 'High'}] };
  const standard = {id: 'standard', label: 'Standard'};
  const pro = {id: 'pro', label: 'Pro'};
  assert.deepEqual(availableModes(model), []);
  assert.deepEqual(availableModes({...model, modes: [standard]}), [standard]);
  assert.deepEqual(availableModes({...model, modes: [standard, pro]}), [standard, pro]);
  assert.deepEqual(availableModes({...model, availability: 'advertised', modes: [standard, pro]}), []);
  assert.deepEqual(availableModes({...model, availability: 'temporarily_throttled', modes: [standard, pro]}), []);
  assert.equal(modeCompatible(model, 'pro'), false);
  assert.equal(modeCompatible({...model, modes: [standard]}, 'pro'), false);
  assert.equal(modeCompatible({...model, modes: [standard, pro]}, 'pro'), true);
  assert.equal(modeLabel(model, 'pro'), undefined);
});
test('mode edits preserve explicit Pro and Standard without inventing a legacy field', () => {
  const model = {id: 'sol', availability: 'available', modes: [{id: 'standard', label: 'Standard'}, {id: 'pro', label: 'Pro'}]};
  assert.equal(modeForSave(model, 'pro'), 'pro');
  assert.equal(modeForSave(model, 'standard'), 'standard');
  assert.equal(modeForSave(model, undefined), undefined);
  assert.equal(modeForSave({...model, modes: undefined}, 'standard'), undefined);
  assert.equal(modeCompatible({...model, modes: undefined}, 'pro'), false);
  assert.equal(modeCompatible({...model, modes: undefined}, 'standard'), true);
  assert.equal(modeLabel(model, 'pro'), 'Pro');
});

import { nextHigherCostModel } from '../src/model-cycle.ts';
test('Pro cost cycle skips incompatible models and keeps explicit mode', () => {
  const standard = {id: 'standard', label: 'Standard'}, pro = {id: 'pro', label: 'Pro'};
  const common = {availability: 'available', efforts: [{id: 'high', label: 'High'}]};
  const top = {...common, id: 'top', label: 'Top', relative_cost: '$$$', modes: [standard, pro]};
  const middle = {...common, id: 'middle', label: 'Middle', relative_cost: '$$', modes: [standard]};
  const low = {...common, id: 'low', label: 'Low', relative_cost: '$', modes: [standard, pro]};
  const choices = [top, middle, low].filter(model => modeCompatible(model, 'pro'));
  assert.equal(nextHigherCostModel(choices, top.id), low);
  assert.equal(modeForSave(low, 'pro'), 'pro');
  assert.equal(nextHigherCostModel(choices, low.id), top);
  assert.equal(nextHigherCostModel([top], top.id), null);
  assert.throws(() => modeForSave(middle, 'pro'), /Saved Pro/);
  assert.equal(modeCompatible({...middle, modes: [pro]}, 'pro'), false);
});
test('swap gate checks each saved mode independently without inventing permission', () => {
  const model = {id: 'model', label: 'Model', availability: 'available', efforts: [{id: 'high', label: 'High'}], modes: [{id: 'standard', label: 'Standard'}, {id: 'pro', label: 'Pro'}]};
  const primary = {connection_id: 'a', revision: 'r1', selected_model_id: 'model', selected_thinking_id: 'high', selected_mode_id: 'pro', models: [model]};
  const secondary = {...primary, connection_id: 'b', revision: 'r2', selected_mode_id: 'standard', models: [{...model, modes: undefined}]};
  assert.equal([primary, secondary].every(catalogSelectionUsable), true);
  assert.equal(catalogSelectionUsable({...primary, models: [{...model, modes: undefined}]}), false);
  assert.equal(catalogSelectionUsable({...primary, models: [{...model, availability: 'advertised'}]}), false);
  assert.equal(primary.selected_mode_id, 'pro');
  assert.equal(secondary.selected_mode_id, 'standard');
});

import { checkProviderSetup, setupConnectionId } from '../src/provider-ui-contract.ts';
const setupInventory = { revision: '1', mode: 'explicit', requested_connection_id: 'c1', effective_connection_id: 'c1', connections: [personal, gemini],
  secondary: { configured: true, requested_connection_id: 'c2', effective_connection_id: 'c2', unavailable_reason: null } };
const setupCatalog = { connection_id: 'c2', revision: 'p1', selected_model_id: 'gemini-3.6-flash', selected_thinking_id: 'high', selected_mode_id: 'standard',
  models: [{ id: 'gemini-3.6-flash', label: 'Gemini 3.6 Flash', availability: 'available', generation_verified: false, efforts: [{ id: 'high', label: 'High' }] }] };
test('setup check uses only one catalog GET, exact Secondary, and never infers generation access from availability', async () => {
  const calls = [];
  const reads = { inventory: async () => assert.fail('setup must never read inventory'), catalog: async (id, signal, slot) => { calls.push([id, slot]); return setupCatalog; } };
  const result = await checkProviderSetup(reads, setupInventory, 'secondary', setupCatalog, new AbortController().signal);
  assert.deepEqual(calls, [['c2', 'secondary']]);
  assert.equal(result.provider, 'Gemini');
  assert.equal(result.model, 'Gemini 3.6 Flash');
  assert.equal(result.effort, 'High');
  assert.equal(result.mode, 'standard');
  assert.equal(result.payer, 'Google Cloud project');
  assert.equal(result.available, true);
  assert.equal(result.generationPreviouslyVerified, false);
  assert.equal(result.cutoffWarning, true);
  const absent = { ...setupInventory, secondary: { configured: false, requested_connection_id: null, effective_connection_id: null, unavailable_reason: 'secondary_unconfigured' } };
  assert.equal(setupConnectionId(absent, 'secondary'), null);
  await assert.rejects(checkProviderSetup(reads, absent, 'secondary', undefined, new AbortController().signal), /No committed provider/);
  assert.equal(calls.length, 1);
});
test('setup check rejects wrong connection, changed preference, failed read and aborted response', async () => {
  const signal = new AbortController().signal;
  const reads = { inventory: async () => assert.fail('setup must never read inventory'), catalog: async () => setupCatalog };
  await assert.rejects(checkProviderSetup({ ...reads, catalog: async () => ({ ...setupCatalog, connection_id: 'c1' }) }, setupInventory, 'secondary', setupCatalog, signal), /settings changed/);
  await assert.rejects(checkProviderSetup({ ...reads, catalog: async () => assert.fail('wrong snapshot must not be probed') }, setupInventory, 'secondary', { ...setupCatalog, connection_id: 'c1' }, signal), /settings changed/);
  for (const [field, value] of [['selected_model_id', 'other'], ['selected_thinking_id', 'low'], ['selected_mode_id', 'pro']]) {
    await assert.rejects(checkProviderSetup({ ...reads, catalog: async () => ({ ...setupCatalog, [field]: value }) }, setupInventory, 'secondary', setupCatalog, signal), /settings changed/);
  }
  await assert.rejects(checkProviderSetup({ ...reads, catalog: async () => ({ ...setupCatalog, revision: 'p2' }) }, setupInventory, 'secondary', setupCatalog, signal), /settings changed/);
  await assert.rejects(checkProviderSetup({ ...reads, catalog: async () => { throw new Error('GET failed'); } }, setupInventory, 'secondary', setupCatalog, signal), /GET failed/);
  const controller = new AbortController();
  const pending = deferred();
  const check = checkProviderSetup({ ...reads, catalog: async () => pending.promise }, setupInventory, 'secondary', setupCatalog, controller.signal);
  controller.abort(); pending.resolve(setupCatalog);
  await assert.rejects(check, { name: 'AbortError' });
});
test('setup check reports unavailable without substituting another slot', async () => {
  const unavailable = { ...setupInventory, secondary: { ...setupInventory.secondary, effective_connection_id: null },
    connections: [personal, { ...gemini, availability: 'unavailable' }] };
  const result = await checkProviderSetup({ inventory: async () => assert.fail('setup must never read inventory'), catalog: async () => assert.fail('unavailable connection must not be probed') }, unavailable, 'secondary', undefined, new AbortController().signal);
  assert.equal(result.provider, 'Gemini');
  assert.equal(result.available, false);
  assert.equal(result.generationPreviouslyVerified, false);
});

test('setup checks distinct slot preferences on one connection without inventing generation verification', async () => {
  const same = { ...setupInventory, requested_connection_id: 'c2', effective_connection_id: 'c2' };
  const primary = { ...setupCatalog, revision: 'p2', selected_thinking_id: 'medium',
    models: [{ ...setupCatalog.models[0], generation_verified: true, efforts: [{ id: 'medium', label: 'Medium' }] }] };
  const calls = [];
  const reads = { inventory: async () => assert.fail('setup must never read inventory'),
    catalog: async (id, signal, slot) => { calls.push([id, slot]); return slot === 'primary' ? primary : setupCatalog; } };
  const signal = new AbortController().signal;
  const a = await checkProviderSetup(reads, same, 'primary', primary, signal);
  const b = await checkProviderSetup(reads, same, 'secondary', setupCatalog, signal);
  assert.deepEqual(calls, [['c2', 'primary'], ['c2', 'secondary']]);
  assert.equal(a.effort, 'Medium');
  assert.equal(a.generationPreviouslyVerified, true);
  assert.equal(a.cutoffWarning, false);
  assert.equal(b.effort, 'High');
  assert.equal(b.cutoffWarning, true);
  const absentProof = { ...setupCatalog, models: [{ ...setupCatalog.models[0], generation_verified: undefined }] };
  const c = await checkProviderSetup({ catalog: async () => absentProof }, same, 'secondary', setupCatalog, signal);
  assert.equal(c.generationPreviouslyVerified, false);
  assert.equal(c.cutoffWarning, true);
});

import { modelTestPreviewValue, modelTestPreviewMatches, modelTestStatusValue, modelTestCanExecute, modelTestConsentBody, modelTestOutcome, modelTestSettled, modelTestRejected, modelTestBlockedMessage } from '../src/provider-ui-contract.ts';
test('model test preview binds to original UUID, exact saved slot and PMT; status cannot invent success', () => {
  const id = 'a0000000-0000-4000-8000-000000000001';
  const preview = {operation_id: id, slot: 'secondary', model: 'gemini-3.6-flash', effort: 'high', mode: 'standard', transport: 'gemini', funding: 'google_project', region: 'global', selection_revision: '1', preference_revision: 'p1', budget_commitment: 'a'.repeat(64), scope_commitment: 'b'.repeat(64), maximum_reviewed_liability_usd: '1.576704', maximum_test_liability_usd: '0.01', total_token_bound: 1049088, output_token_bound: 512, execution_available: false, status: 'cost_bound_unavailable'};
  const accepted = modelTestPreviewValue(preview, 'secondary', id);
  assert.equal(accepted.execution_available, false);
  assert.equal(modelTestCanExecute(accepted), false);
  assert.throws(() => modelTestConsentBody(accepted));
  const ready = modelTestPreviewValue({...preview, maximum_reviewed_liability_usd: '0.005', execution_available: true, status: 'ready'}, 'secondary', id);
  assert.equal(modelTestCanExecute(ready), true);
  assert.deepEqual(Object.keys(modelTestConsentBody(ready)).sort(), ['operation_id', 'slot', 'model', 'effort', 'mode', 'transport', 'funding', 'region', 'selection_revision', 'preference_revision', 'budget_commitment', 'scope_commitment', 'consented'].sort());
  assert.equal(modelTestConsentBody(ready).consented, true);
  assert.equal(modelTestCanExecute({...ready, client_execution_attempted: true}), false);
  assert.equal(modelTestCanExecute({...ready, maximum_test_liability_usd: '1.58'}), false);
  assert.equal(modelTestPreviewMatches(accepted, setupInventory, 'secondary', setupCatalog), true);
  assert.equal(modelTestPreviewMatches(accepted, {...setupInventory, revision: '2'}, 'secondary', setupCatalog), false);
  assert.equal(modelTestPreviewMatches(accepted, {...setupInventory, secondary: undefined}, 'secondary', setupCatalog), false);
  assert.equal(modelTestPreviewMatches(accepted, setupInventory, 'secondary', {...setupCatalog, selected_thinking_id: 'low'}), false);
  assert.throws(() => modelTestPreviewValue(preview, 'primary', id));
  assert.throws(() => modelTestPreviewValue(preview, 'secondary', 'other'));
  assert.throws(() => modelTestPreviewValue({...preview, execution_available: true, status: 'ready'}, 'secondary', id));
  assert.throws(() => modelTestPreviewValue({...preview, maximum_reviewed_liability_usd: 'unknown'}, 'secondary', id));
  assert.throws(() => modelTestStatusValue({slot: 'secondary', status: 'model_responded', http_status: 200, physical_receipt_verified: false, execution_available: false}, 'secondary'));
  assert.equal(modelTestStatusValue({slot: 'secondary', status: 'unknown_held', http_status: 404, physical_receipt_verified: false, execution_available: false}, 'secondary').status, 'unknown_held');
});

test('model test outcome is success only for verified original HTTP 200 exact response', () => {
  const status = {slot: 'secondary', status: 'model_responded', http_status: 200, physical_receipt_verified: true, execution_available: false};
  assert.deepEqual(modelTestOutcome(status), { succeeded: true, message: 'Succeeded' });
  assert.equal(modelTestOutcome({...status, physical_receipt_verified: false}).succeeded, false);
  assert.equal(modelTestOutcome({...status, http_status: 404}).succeeded, false);
  for (const http_status of [403, 404, 429]) {
    const failure = modelTestOutcome({...status, status: 'unknown_held', physical_receipt_verified: false, http_status});
    assert.equal(failure.succeeded, false);
    assert.match(failure.message, new RegExp(String(http_status)));
    assert.match(failure.message, /Click Test model to check the original result; no new model request will be sent/);
  }
  for (const state of ['dispatch_disabled', 'receipt_conflict', 'response_not_verified', 'response_not_accepted', 'incomplete', 'unknown_held']) {
    assert.equal(modelTestOutcome({...status, status: state}).succeeded, false);
  }
});

test('only verified terminal original receipts release the diagnostic journal', () => {
  const original = {slot: 'secondary', status: 'model_responded', http_status: 200, physical_receipt_verified: true, execution_available: false};
  for (const status of ['model_responded', 'response_not_accepted', 'incomplete']) {
    assert.equal(modelTestSettled({...original, status}), true);
    assert.equal(modelTestSettled({...original, status, physical_receipt_verified: false}), false);
    assert.equal(modelTestSettled({...original, status, http_status: 404}), false);
  }
  for (const status of ['dispatch_disabled', 'receipt_conflict', 'response_not_verified', 'unknown_held']) {
    assert.equal(modelTestSettled({...original, status}), false);
  }
});

test('distinct one-shot preview is exact-decimal capped and submits only the server-bound grant flag, not cost', () => {
  const id = 'a0000000-0000-4000-8000-000000000001';
  const base = {operation_id: id, slot: 'secondary', model: 'gemini-3.6-flash', effort: 'high', mode: 'standard', transport: 'gemini', funding: 'google_project', region: 'global', selection_revision: '1', preference_revision: 'p1', budget_commitment: 'a'.repeat(64), scope_commitment: 'b'.repeat(64), maximum_reviewed_liability_usd: '1.58', maximum_test_liability_usd: '1.58', total_token_bound: 1049088, output_token_bound: 512, execution_available: true, status: 'ready', one_shot: true};
  const ready = modelTestPreviewValue(base, 'secondary', id);
  assert.equal(modelTestCanExecute(ready), true);
  assert.equal(modelTestPreviewMatches(ready, setupInventory, 'secondary', setupCatalog), true);
  assert.equal(modelTestCanExecute({...ready, maximum_reviewed_liability_usd: '1.576704'}), true);
  for (const amount of ['1.580001', '1.58000000000000000000000000001', '0']) {
    assert.equal(modelTestCanExecute({...ready, maximum_reviewed_liability_usd: amount}), false);
    assert.throws(() => modelTestPreviewValue({...ready, maximum_reviewed_liability_usd: amount}, 'secondary', id));
  }
  for (const one_shot of [undefined, false, 'true']) {
    assert.equal(modelTestCanExecute({...ready, one_shot}), false);
    assert.throws(() => modelTestPreviewValue({...ready, one_shot}, 'secondary', id));
  }
  assert.equal(modelTestCanExecute({...ready, maximum_test_liability_usd: '1.580001'}), false);
  assert.equal(modelTestCanExecute({...ready, client_execution_attempted: true}), false);
  const consent = modelTestConsentBody(ready);
  assert.equal(consent.consented, true);
  assert.equal(consent.one_shot, true);
  assert.equal('authorization_mode' in consent, false);
  assert.equal('maximum_test_liability_usd' in consent, false);
  assert.equal('maximum_reviewed_liability_usd' in consent, false);
  const used = modelTestPreviewValue({...ready, status: 'one_shot_used', execution_available: false}, 'secondary', id);
  assert.equal(modelTestCanExecute(used), false);
  assert.match(modelTestBlockedMessage(used), /Model response not verified/);
  assert.throws(() => modelTestPreviewValue({...used, execution_available: true}, 'secondary', id));
  const ordinary = {...base, one_shot: false, maximum_reviewed_liability_usd: '0.01', maximum_test_liability_usd: '0.01'};
  assert.equal(modelTestCanExecute(modelTestPreviewValue(ordinary, 'secondary', id)), true);
  assert.equal(modelTestConsentBody(ordinary).one_shot, false);
  assert.equal(modelTestCanExecute({...ordinary, maximum_reviewed_liability_usd: '0.010001'}), false);
});

// Combined direct-key and Gemini diagnostic contract: the new direct-key
// connection method is not authority to spend the exceptional Gemini grant.
test('one-shot model test cannot match a direct-key ChatGPT saved connection', () => {
  const inventory = {...setupInventory, connections: setupInventory.connections.map(c => c.connection_id === 'c2' ? {...c, provider: 'chatgpt', method: 'api_key'} : c)};
  const preview = {slot: 'secondary', selection_revision: inventory.revision, preference_revision: setupCatalog.revision, model: setupCatalog.selected_model_id, effort: setupCatalog.selected_thinking_id, mode: 'standard', one_shot: true};
  assert.equal(modelTestPreviewMatches(preview, inventory, 'secondary', setupCatalog), false);
});

import { nativePersonalPreviewValue, nativePersonalPreviewMatches, nativePersonalStatusValue,
  modelTestFunding } from '../src/provider-ui-contract.ts';
const nativeId = 'a0000000-0000-4000-8000-000000000002';
const nativePreview = {operation_id: nativeId, slot: 'primary', model: 'gpt-6.1-sol', effort: 'medium',
  mode: 'standard', transport: 'chatgpt', funding: 'personal', budget_kind: 'native_subscription_allowance',
  region: null, selection_revision: 'r1', preference_revision: 'p1',
  budget_commitment: 'a'.repeat(64), scope_commitment: 'b'.repeat(64),
  maximum_reviewed_liability_usd: null, maximum_test_liability_usd: null, total_token_bound: null,
  output_token_bound: null, call_limit: 1, one_shot: false, execution_available: true,
  status: 'ready', message: 'No model request was sent. Uses ordinary Personal subscription allowance; upstream output and dollar limits are not verified.'};
test('approved Personal Sol Medium preview allows one native consent with null unverified bounds', () => {
  const result = modelTestPreviewValue(nativePreview, 'primary', nativeId);
  assert.equal(result.execution_available, true);
  assert.equal(modelTestCanExecute(result), true);
  const body = modelTestConsentBody(result);
  assert.deepEqual(Object.keys(body).sort(), ['operation_id', 'slot', 'model', 'effort', 'mode', 'transport', 'funding', 'budget_kind', 'region', 'selection_revision', 'preference_revision', 'budget_commitment', 'scope_commitment', 'consented', 'one_shot'].sort());
  assert.equal(body.budget_kind, 'native_subscription_allowance');
  assert.equal(body.consented, true);
  assert.equal(body.one_shot, false);
  assert.equal(body.region, null);
  assert.equal(modelTestCanExecute({...result, client_execution_attempted: true}), false);
  assert.equal(modelTestCanExecute({...result, call_limit: 2}), false);
  const blocked = nativePersonalPreviewValue({...nativePreview, execution_available: false, status: 'approval_required'}, 'primary', nativeId);
  assert.equal(modelTestCanExecute(blocked), false);
  assert.throws(() => modelTestConsentBody(blocked));
  for (const patch of [{execution_available: false}, {status: 'approval_required'}, {one_shot: true},
    {maximum_reviewed_liability_usd: '0'}, {maximum_test_liability_usd: '0.01'},
    {output_token_bound: 512}, {total_token_bound: 512}, {call_limit: 2}, {mode: 'pro'},
    {funding: 'api_key'}, {transport: 'api_key'}, {region: 'global'},
    {operation_id: 'other'}, {slot: 'secondary'}, {secret: 'not allowed'}]) {
    assert.throws(() => nativePersonalPreviewValue({...nativePreview, ...patch}, 'primary', nativeId));
  }
});
test('native preview matches only the exact saved Personal account slot and pair', () => {
  const inventory = {revision: 'r1', mode: 'explicit', requested_connection_id: 'c1',
    effective_connection_id: 'c1', connections: [personal, gemini]};
  const catalog = {connection_id: 'c1', revision: 'p1', selected_model_id: 'gpt-6.1-sol',
    selected_thinking_id: 'medium', selected_mode_id: 'standard',
    models: [{id: 'gpt-6.1-sol', label: 'Sol', availability: 'available',
      efforts: [{id: 'medium', label: 'Medium'}]}]};
  const result = nativePersonalPreviewValue(nativePreview, 'primary', nativeId);
  assert.equal(nativePersonalPreviewMatches(result, inventory, 'primary', catalog), true);
  assert.equal(modelTestPreviewMatches(result, inventory, 'primary', catalog), true);
  assert.equal(modelTestFunding(inventory, 'primary'), 'personal');
  const secondary = {...inventory, requested_connection_id: 'c2', effective_connection_id: 'c2',
    secondary: {configured: true, requested_connection_id: 'c1', effective_connection_id: 'c1', unavailable_reason: null}};
  const secondPreview = modelTestPreviewValue({...nativePreview, slot: 'secondary'}, 'secondary', nativeId);
  assert.equal(modelTestPreviewMatches(secondPreview, secondary, 'secondary', catalog), true);
  assert.equal(modelTestFunding(secondary, 'primary'), 'google_project');
  assert.equal(modelTestFunding(secondary, 'secondary'), 'personal');
  assert.equal(modelTestPreviewMatches(secondPreview, secondary, 'primary', catalog), false);
  for (const patch of [{revision: 'r2'}, {effective_connection_id: 'c2'},
    {connections: [{...personal, connection_method: 'api_key'}]},
    {connections: [{...personal, sponsored: true}]},
    {connections: [{...personal, provider: 'chatgpt_sponsored'}]}]) {
    assert.equal(nativePersonalPreviewMatches(result, {...inventory, ...patch}, 'primary', catalog), false);
  }
  for (const patch of [{revision: 'p2'}, {selected_thinking_id: 'high'}, {selected_mode_id: 'pro'}]) {
    assert.equal(nativePersonalPreviewMatches(result, inventory, 'primary', {...catalog, ...patch}), false);
  }
  assert.equal(nativePersonalPreviewMatches(result, inventory, 'secondary', catalog), false);
});
test('native read-only original status rejects false proof or a different operation', () => {
  const result = {operation_id: nativeId, slot: 'primary', funding: 'personal',
    budget_kind: 'native_subscription_allowance', status: 'model_responded',
    http_status: 200, physical_receipt_verified: true};
  assert.deepEqual(nativePersonalStatusValue(result, 'primary', nativeId), result);
  assert.deepEqual(modelTestStatusValue(result, 'primary', nativeId, 'personal'), result);
  assert.throws(() => modelTestStatusValue(result, 'primary', nativeId, 'google_project'));
  assert.throws(() => modelTestStatusValue({slot: 'primary', status: 'model_responded', http_status: 200, physical_receipt_verified: true, execution_available: false}, 'primary', nativeId, 'personal'));
  assert.equal(modelTestSettled(result), true);
  assert.equal(modelTestOutcome(result).succeeded, true);
  for (const status of ['unknown', 'not_dispatched', 'response_not_verified']) {
    assert.equal(nativePersonalStatusValue({...result, status, http_status: null,
      physical_receipt_verified: false}, 'primary', nativeId).status, status);
    const original = modelTestStatusValue({...result, status, http_status: null,
      physical_receipt_verified: false}, 'primary', nativeId, 'personal');
    assert.equal(modelTestOutcome(original).succeeded, false);
    assert.equal(modelTestSettled(original), status !== 'unknown');
    assert.throws(() => nativePersonalStatusValue({...result, status}, 'primary', nativeId));
  }
  for (const patch of [{operation_id: 'other'}, {slot: 'secondary'}, {http_status: null},
    {physical_receipt_verified: false}, {funding: 'sponsored'}, {execution_available: true}]) {
    assert.throws(() => nativePersonalStatusValue({...result, ...patch}, 'primary', nativeId));
  }
});

test('native usage-limit rejection explains the failure without releasing the original hold', () => {
  const result = {operation_id: nativeId, slot: 'primary', funding: 'personal',
    budget_kind: 'native_subscription_allowance', status: 'unknown',
    http_status: null, physical_receipt_verified: false,
    provider_error_code: 'subscription_sharing_usage_limit_exceeded'};
  assert.deepEqual(nativePersonalStatusValue(result, 'primary', nativeId), result);
  assert.equal(modelTestSettled(result), false);
  const outcome = modelTestOutcome(result);
  assert.equal(outcome.succeeded, false);
  assert.match(outcome.message, /usage limit has been reached/);
  assert.match(outcome.message, /no new model request will be sent/);
  for (const patch of [{provider_error_code: 'untrusted-text'}, {status: 'not_dispatched'},
    {status: 'model_responded', http_status: 200, physical_receipt_verified: true},
    {extra: true}, {slot: 'secondary'}]) {
    assert.throws(() => nativePersonalStatusValue({...result, ...patch}, 'primary', nativeId));
  }
});

import { personalAuthorizationMessage } from '../src/provider-ui-contract.ts';
test('ChatGPT sign-in reports policy and grant failures without exposing provider text', () => {
  assert.match(personalAuthorizationMessage('failed', 'organization_policy_denied'), /organization.*External access/);
  assert.match(personalAuthorizationMessage('failed', 'existing_grant'), /existing account authorization/);
  assert.match(personalAuthorizationMessage('plan_not_permitted'), /permission.*not granted/);
  assert.match(personalAuthorizationMessage('expired'), /expired/);
  assert.match(personalAuthorizationMessage('timeout'), /Cancel the pending sign-in/);
  assert.doesNotMatch(personalAuthorizationMessage('synthetic-secret', 'synthetic-secret'), /synthetic-secret/);
});

test('absent model defaults to cheapest eligible model and lowest advertised thinking', () => {
  const expensive = { id: 'expensive', label: 'Expensive', availability: 'available', relative_cost: '$$$', efforts: [{id: 'high', label: 'High'}] };
  const cheap = { ...expensive, id: 'cheap', relative_cost: '$', efforts: [{id: 'high', label: 'High'}, {id: 'medium', label: 'Medium'}, {id: 'minimal', label: 'Minimal'}] };
  const blocked = { ...cheap, id: 'blocked', availability: 'unavailable' };
  const catalog = { connection_id: 'c', revision: '1', models: [blocked, expensive, cheap], selected_model_id: null, selected_thinking_id: null };
  assert.deepEqual(missingModelDefaults(catalog), {model: cheap, thinking: 'minimal'});
  assert.deepEqual(missingModelDefaults({...catalog, selected_model_id: expensive.id}), {model: expensive, thinking: 'high'});
  assert.equal(missingModelDefaults({...catalog, selected_model_id: 'blocked'}), null);
  assert.equal(missingModelDefaults({...catalog, selected_model_id: cheap.id, selected_thinking_id: 'high'}), null);
});

test('Sponsored native preview and original receipt cannot match a Personal payer', () => {
  const preview = modelTestPreviewValue({...nativePreview, funding: 'sponsored'}, 'primary', nativeId);
  const inventory = {revision: 'r1', mode: 'explicit', requested_connection_id: 'c1',
    effective_connection_id: 'c1', connections: [{...personal, provider: 'chatgpt_sponsored', sponsored: true}]};
  const catalog = {connection_id: 'c1', revision: 'p1', selected_model_id: 'gpt-6.1-sol',
    selected_thinking_id: 'medium', selected_mode_id: 'standard',
    models: [{id: 'gpt-6.1-sol', label: 'Sol', availability: 'available',
      efforts: [{id: 'medium', label: 'Medium'}]}]};
  assert.equal(modelTestFunding(inventory, 'primary'), 'sponsored');
  assert.equal(modelTestCanExecute(preview), true);
  assert.equal(modelTestPreviewMatches(preview, inventory, 'primary', catalog), true);
  assert.equal(modelTestPreviewMatches(preview, {...inventory, connections: [personal]}, 'primary', catalog), false);
  assert.equal(modelTestConsentBody(preview).funding, 'sponsored');
  const result = {operation_id: nativeId, slot: 'primary', funding: 'sponsored',
    budget_kind: 'native_subscription_allowance', status: 'model_responded',
    http_status: 200, physical_receipt_verified: true};
  assert.deepEqual(modelTestStatusValue(result, 'primary', nativeId, 'sponsored'), result);
  assert.throws(() => modelTestStatusValue(result, 'primary', nativeId, 'personal'));
  assert.equal(modelTestOutcome(result).succeeded, true);
});

test('account adapters select exact provider transport and validate handoff targets', async () => {
  const trace = [];
  const local = {attempt_id:'p1', authorization_url:'/api/ai/personal/stage/open/p1'};
  const google = {attempt_id:'g1', authorization_url:'https://accounts.google.com/o/oauth2/v2/auth?state=test'};
  const discovery = {pending_id:'g2', account_label:'Google', projects:[], discovery_status:'empty', manual_allowed:false};
  const account = {pending_id:'p2', account_label:'Personal'};
  const transport = {
    beginPersonal: async signal => { trace.push(['personal', signal]); return local; },
    waitPersonal: async (id, signal, pending) => { trace.push(['wait-personal', id, signal]); pending('p2'); return account; },
    cancelPersonal: async (id, kind) => { trace.push(['cancel-personal', id, kind]); },
    commitPersonal: async (...args) => { trace.push(['commit-personal', ...args]); return {}; },
    beginGemini: async signal => { trace.push(['gemini', signal]); return google; },
    waitGemini: async (id, signal, pending, resumed) => { trace.push(['wait-gemini', id, signal, resumed]); pending('g2'); return discovery; },
    cancelGemini: async (id, kind) => { trace.push(['cancel-gemini', id, kind]); },
    commitGemini: async (...args) => { trace.push(['commit-gemini', ...args]); return {}; },
  };
  const signal = new AbortController().signal;
  const personalAdapter = accountAdapterFor('chatgpt', transport);
  const projectAdapter = accountAdapterFor('gemini', transport);
  assert.equal(accountAdapterFor('chatgpt_sponsored', transport), null);
  assert.equal(accountAdapterFor('claude', transport), null);
  assert.equal(accountAdapterFor('chatgpt', {...transport, commitPersonal:undefined}), null);
  assert.equal(personalAdapter.available({personalSupported:true, method:'account', methodReady:true}), true);
  assert.equal(personalAdapter.available({personalSupported:true, method:'api_key', methodReady:true}), false);
  assert.equal(personalAdapter.available({personalSupported:false, method:'account', methodReady:true}), false);
  assert.equal(projectAdapter.available({allowGemini:false}), false);
  const origin = 'http://127.0.0.1:5173';
  const scope = path => path + '?sigma_window=test';
  assert.equal(personalAdapter.handoff(await personalAdapter.begin(signal), origin, scope), local.authorization_url + '?sigma_window=test');
  for (const authorization_url of ['https://evil.example/api/ai/personal/stage/open/p1', local.authorization_url + '?leak=yes', '/api/ai/personal/stage/open/other']) {
    assert.equal(personalAdapter.handoff({...local, authorization_url}, origin, scope), null);
  }
  assert.equal(projectAdapter.handoff(await projectAdapter.begin(signal), origin, scope), google.authorization_url);
  assert.equal(projectAdapter.handoff({...google, resumed:true}, origin, scope), null);
  assert.equal(projectAdapter.handoff({...google, authorization_url:'https://accounts.google.com.evil.example/o/oauth2/v2/auth'}, origin, scope), null);
  assert.deepEqual(await personalAdapter.wait(local, signal, id => trace.push(['pending', id])), {stage:'account', value:account});
  assert.deepEqual(await projectAdapter.wait({...google, resumed:true}, signal, id => trace.push(['pending', id])), {stage:'project', value:discovery});
  assert.deepEqual(trace, [
    ['personal', signal], ['gemini', signal], ['wait-personal', 'p1', signal], ['pending','p2'],
    ['wait-gemini', 'g1', signal, true], ['pending','g2'],
  ]);
  await cancelStagedAttempt(transport, {provider:'chatgpt', id:'p1', kind:'attempt'});
  await cancelStagedAttempt(transport, {provider:'gemini', id:'g2', kind:'pending'});
  await assert.rejects(cancelStagedAttempt({...transport, cancelPersonal:undefined}, {provider:'chatgpt', id:'p2', kind:'pending'}));
  await assert.rejects(cancelStagedAttempt(transport, {provider:'chatgpt_sponsored', id:'x', kind:'pending'}));
  assert.deepEqual(trace.slice(-2), [['cancel-personal','p1','attempt'], ['cancel-gemini','g2','pending']]);
});

test('account adapters prepare only the staged identity and verified project/model pair', async () => {
  const trace = [];
  const transport = {
    beginPersonal: async () => ({}), waitPersonal: async () => ({}), cancelPersonal: async () => {},
    commitPersonal: async (...args) => { trace.push(['personal', ...args]); return {}; },
    catalogGemini: async () => [], verifyGemini: async () => true,
    commitGemini: async (...args) => { trace.push(['gemini', ...args]); return {}; },
  };
  const signal = new AbortController().signal;
  const account = accountAdapterFor('chatgpt', transport);
  const project = accountAdapterFor('gemini', transport);
  const draft = {changing:true, personal:{pending_id:'p1'}, discovery:{pending_id:'g1'}, project:'authorized-project',
    verified:'authorized-project', stagedModels:[{id:'m', efforts:[{id:'low'}]}], stagedModel:'m', stagedThinking:'low'};
  assert.equal(account.prepare({...draft, changing:false}), null);
  assert.equal(account.prepare({...draft, personal:null}), null);
  assert.equal(project.prepare({...draft, verified:'other-project'}), null);
  assert.equal(project.prepare({...draft, stagedThinking:'high'}), null);
  assert.equal(project.prepare({...draft, stagedModel:'other-model'}), null);
  assert.equal(project.prepare({...draft, discovery:null}), null);
  const personalCommit = account.prepare(draft);
  const projectCommit = project.prepare(draft);
  assert.equal(personalCommit.key, 'chatgpt:p1:');
  assert.equal(projectCommit.key, 'gemini:g1:authorized-project');
  await personalCommit.apply('r', signal, 'secondary');
  await projectCommit.apply('r', signal, 'primary');
  assert.deepEqual(trace, [
    ['personal','p1','r',signal,'secondary'],
    ['gemini','g1','authorized-project','r',signal,'primary',{model_id:'m',thinking_id:'low'}],
  ]);
});

test('Pro preference is independent of the currently supported physical mode', () => {
  const standard = {id: 'standard', label: 'Standard'};
  const pro = {id: 'pro', label: 'Pro'};
  const model = {id: 'm', availability: 'available', modes: [standard, pro]};
  assert.equal(preferredMode(model, true), 'pro');
  assert.equal(preferredMode({...model, modes: [standard]}, true), 'standard');
  assert.equal(preferredMode({...model, modes: undefined}, true), 'standard');
  assert.equal(preferredMode(model, false), 'standard');
  assert.equal(preferredMode({...model, availability: 'unavailable'}, true), 'standard');
});

import {geminiConnectionCheckValue, geminiConnectionCheckMatches, geminiConnectionCheckOutcome} from '../src/provider-ui-contract.ts';
test('Gemini metadata fallback is repeatable, exact-scope and never claims a model response', () => {
  const id = 'a0000000-0000-4000-8000-000000000001';
  const raw = {operation_id: id, slot: 'secondary', transport: 'gemini', funding: 'google_project',
    model: 'gemini-3.6-flash', effort: 'high', mode: 'standard', selection_revision: '1', preference_revision: 'p1',
    project_access: {iam: 'verified', vertex_api: 'unknown', billing: 'unknown'}, generation_verified: false};
  const check = geminiConnectionCheckValue(raw, 'secondary', id);
  assert.equal(geminiConnectionCheckMatches(check, setupInventory, 'secondary', setupCatalog), true);
  assert.equal(geminiConnectionCheckMatches(check, {...setupInventory, revision: '2'}, 'secondary', setupCatalog), false);
  assert.equal(geminiConnectionCheckMatches(check, setupInventory, 'secondary', {...setupCatalog, selected_thinking_id: 'low'}), false);
  assert.deepEqual(geminiConnectionCheckOutcome(check), {succeeded: true, message: 'Project access verified. Model response not tested.'});
  for (const project_access of [
    {...raw.project_access, iam: 'denied'}, {...raw.project_access, iam: 'unverified'},
    {...raw.project_access, billing: 'disabled'}, {...raw.project_access, vertex_api: 'disabled'}]) {
    assert.equal(geminiConnectionCheckOutcome(geminiConnectionCheckValue({...raw, project_access}, 'secondary', id)).succeeded, false);
  }
  assert.throws(() => geminiConnectionCheckValue({...raw, generation_verified: true}, 'secondary', id));
  assert.throws(() => geminiConnectionCheckValue(raw, 'primary', id));
  assert.throws(() => geminiConnectionCheckValue(raw, 'secondary', 'other'));
});

test('routine Gemini diagnostic accepts the server-reviewed ordinary envelope, never a one-shot grant', () => {
  const id = '11111111-1111-4111-8111-111111111111';
  const preview = {operation_id: id, slot: 'primary', model: 'gemini-3.6-flash',
    effort: 'low', mode: 'standard', transport: 'gemini', funding: 'google_project',
    region: 'global', selection_revision: '1', preference_revision: 'p1',
    budget_commitment: 'a'.repeat(64), scope_commitment: 'b'.repeat(64),
    maximum_reviewed_liability_usd: '1.603584', maximum_test_liability_usd: '1.603584',
    total_token_bound: 1052672, output_token_bound: 4096, execution_available: true,
    status: 'ready', one_shot: false, routine: true};
  const ready = modelTestPreviewValue(preview, 'primary', id);
  assert.equal(modelTestCanExecute(ready), true);
  const body = modelTestConsentBody(ready);
  assert.equal(body.routine, true);
  assert.equal(body.one_shot, false);
  assert.equal('maximum_reviewed_liability_usd' in body, false);
  for (const patch of [{one_shot:true}, {routine: undefined}, {maximum_test_liability_usd:'1.58'}]) {
    assert.throws(() => modelTestPreviewValue({...preview, ...patch}, 'primary', id));
  }
});

test('confirmed routine 404 allows a fresh explicit test without claiming settlement', () => {
  const rejection = {slot: 'primary', status: 'provider_rejected', http_status: 404,
    physical_receipt_verified: false, execution_available: false};
  const status = modelTestStatusValue(rejection, 'primary');
  assert.equal(modelTestRejected(status), true);
  assert.equal(modelTestSettled(status), false);
  assert.equal(modelTestOutcome(status).succeeded, false);
  assert.doesNotMatch(modelTestOutcome(status).message, /no new model request/);
  assert.equal(modelTestRejected({...status, status: 'unknown_held'}), false);
  for (const patch of [{http_status: 200}, {physical_receipt_verified: true}, {execution_available: true}]) {
    assert.throws(() => modelTestStatusValue({...rejection, ...patch}, 'primary'));
  }
});

test('Gemini discovery tries only compatible project candidates and stops at verified generation', async () => {
  const { geminiRecoveryCandidates, discoverGeminiModel } = await import('../src/provider-ui-contract.ts');
  const model = (id, cost, efforts = ['low'], availability = 'available') => ({
    id, label: id, relative_cost: cost, availability, efforts: efforts.map(id => ({id, label: id})),
  });
  const catalog = {connection_id: 'project', revision: '1', selected_model_id: 'missing', selected_thinking_id: 'high',
    models: [model('missing', '$'), model('expensive', '$$$'), model('cheap', '$'), model('middle', '$$', ['low','high']), model('disabled', '$', ['low'], 'unavailable')]};
  assert.deepEqual(geminiRecoveryCandidates(catalog).map(({model, thinking}) => [model.id, thinking]), [
    ['cheap','low'], ['middle','high'], ['expensive','low'],
  ]);
  const rejected = {slot:'primary', status:'provider_rejected', http_status:404, physical_receipt_verified:false, execution_available:false};
  const success = {...rejected, status:'model_responded', http_status:200, physical_receipt_verified:true};
  const unknown = {...rejected, status:'unknown_held', http_status:null};
  const attempts = [];
  assert.equal(await discoverGeminiModel(catalog, async (model, thinking) => {
    attempts.push([model.id, thinking]); return model.id === 'middle' ? success : rejected;
  }), success);
  assert.deepEqual(attempts, [['cheap','low'], ['middle','high']]);
  attempts.length = 0;
  assert.equal(await discoverGeminiModel(catalog, async model => {attempts.push(model.id); return unknown;}), unknown);
  assert.deepEqual(attempts, ['cheap']);
  attempts.length = 0;
  assert.equal(await discoverGeminiModel(catalog, async model => {attempts.push(model.id); return rejected;}), null);
  assert.deepEqual(attempts, ['cheap','middle','expensive']);
});
