import test from 'node:test';
import assert from 'node:assert/strict';
import { projectKeyDraft, originalKeyDraftResult, projectDraftCatalog, projectDraftPreview } from '../src/provider-key-draft-projection.ts';
import { openDraft, draftActions, automaticDraftAction, beginDraftAction, acceptDraftView } from '../src/provider-draft-flow.ts';

// Exact safe fields emitted by C provider_key_draft._project at f1174711.
const raw = {
  draft_id: 'draft-id', revision: 'revision-1', slot: 'secondary',
  connection_id: 'direct-key-connection', operation_id: 'original-operation',
  step: 'model_selection', actions: ['choose_model', 'cancel'],
  credential_configured: true, generation_verified: false, committed: false,
  execution_available: false, recovery: null, commit_policy: 'none', publication_receipt: null, expires_at: 2000000000, model: null, effort: null, mode: 'standard',
  maximum_reviewed_liability_usd: null,
};
const unavailable = {
  ...raw, revision: 'revision-2', step: 'test_unavailable',
  actions: ['back', 'cancel'], model: 'gpt-6-luna', effort: 'medium',
  maximum_reviewed_liability_usd: '0.001792',
};

test('actual staged key model selection projects only choose and cancel', () => {
  const projection = projectKeyDraft(raw);
  const flow = openDraft(projection.view);
  assert.equal(flow.view.slot, 'secondary');
  assert.equal(projection.credentialConfigured, true);
  assert.equal(flow.view.test, 'not_tested');
  assert.deepEqual(draftActions(flow), ['choose', 'cancel']);
  assert.equal(automaticDraftAction(flow), null);
  assert.equal(beginDraftAction(flow, 'test'), flow);
});

test('Luna cost bound is not execution eligibility, receipt, or publication', () => {
  const projection = projectKeyDraft(unavailable);
  const flow = openDraft(projection.view);
  assert.equal(flow.view.test, 'unavailable');
  assert.deepEqual(draftActions(flow), ['back', 'cancel']);
  assert.equal(automaticDraftAction(flow), null);
  assert.equal(beginDraftAction(flow, 'commit'), flow);
  assert.equal(beginDraftAction(flow, 'test'), flow);
  const back = beginDraftAction(flow, 'back');
  const newView = projectKeyDraft({...raw, revision: 'revision-3'}).view;
  const next = acceptDraftView(back, back.pending, newView);
  assert.equal(next.view.step, 'model');
  assert.equal(next.view.original, flow.view.original);
  assert.equal(next.view.published, false);
});

test('retirement never drops original identity or fabricates a new selection', () => {
  for (const step of ['cancelled', 'expired', 'stale']) {
    const projection = projectKeyDraft({
      ...unavailable, step, actions: [], credential_configured: false,
    });
    const flow = openDraft(projection.view);
    assert.equal(flow.view.step, 'retired');
    assert.equal(flow.view.original, raw.operation_id);
    assert.equal(flow.view.expired, step === 'expired');
    assert.deepEqual(draftActions(flow), []);
    assert.equal(automaticDraftAction(flow), null);
  }
});

test('future receipt states, extra secret fields and inconsistent flags fail closed', () => {
  for (const patch of [
    {execution_available: true}, {generation_verified: true}, {committed: true},
    {actions: ['back', 'test']}, {step: 'verified'}, {step: 'constructor'},
    {recovery: {action: 'test', original: raw.operation_id}},
    {commit_policy: 'automatic'}, {recovery: undefined},
    {token: 'never-accept-or-return-this'},
    {credential_configured: false}, {slot: 'invalid'}, {mode: 'pro'},
  ]) {
    assert.throws(() => projectKeyDraft({...unavailable, ...patch}), /provider draft/);
  }
});

test('real possible-send recovery permits only original status, including retired draft', () => {
  const recovery = {operation_id: raw.operation_id, phase: 'test', revision: raw.revision};
  for (const step of ['test_unavailable', 'cancelled', 'expired', 'stale']) {
    const active = step === 'test_unavailable';
    const projected = projectKeyDraft({
      ...unavailable, step, revision: 'later-revision', recovery,
      actions: active ? ['cancel'] : [], credential_configured: active,
    });
    const flow = openDraft(projected.view);
    assert.equal(flow.view.test, 'unknown');
    assert.deepEqual(draftActions(flow), ['status']);
    assert.equal(automaticDraftAction(flow), null);
    assert.equal(beginDraftAction(flow, 'test'), flow);
    assert.equal(beginDraftAction(flow, 'back'), flow);
    assert.equal(beginDraftAction(flow, 'cancel'), flow);
    const status = beginDraftAction(flow, 'status');
    assert.equal(status.pending.original, raw.operation_id);
    assert.equal(status.pending.revision, raw.revision);
    const unchanged = acceptDraftView(status, status.pending, projected.view);
    assert.deepEqual(draftActions(unchanged), ['status']);
  }
});

test('recovery cannot carry a different operation or permit a new send', () => {
  const recovery = {operation_id: raw.operation_id, phase: 'test', revision: raw.revision};
  const active = {...unavailable, actions: ['cancel'], recovery};
  for (const patch of [
    {actions: ['back', 'cancel']},
    {recovery: {...recovery, operation_id: 'wrong'}},
    {recovery: {...recovery, phase: 'commit'}},
    {recovery: {...recovery, revision: ''}},
    {recovery: {...recovery, secret: 'unknown-field'}},
  ]) assert.throws(() => projectKeyDraft({...active, ...patch}), /provider draft/);
});

const committed = {
  ...unavailable, step: 'committed', revision: 'draft-r3', actions: [],
  credential_configured: false, generation_verified: true, committed: true,
  publication_receipt: {operation_id: raw.operation_id, status: 'applied',
    revision: 'settings-r3', connection_id: raw.connection_id},
};
test('committed status requires exact original applied settings receipt', () => {
  const projection = projectKeyDraft(committed);
  const flow = openDraft(projection.view);
  assert.equal(flow.view.published, true);
  assert.equal(flow.view.test, 'verified');
  assert.equal(flow.view.step, 'complete');
  assert.equal(projection.publication, 'applied');
  assert.deepEqual(draftActions(flow), []);
  assert.equal(automaticDraftAction(flow), null);
  for (const patch of [
    {publication_receipt: null}, {publication_receipt: undefined},
    {publication_receipt: {...committed.publication_receipt, operation_id: 'wrong'}},
    {publication_receipt: {...committed.publication_receipt, connection_id: 'wrong'}},
    {publication_receipt: {...committed.publication_receipt, revision: ''}},
    {publication_receipt: {...committed.publication_receipt, status: 'unknown'}},
    {generation_verified: false}, {committed: false}, {execution_available: true},
  ]) assert.throws(() => projectKeyDraft({...committed, ...patch}), /provider draft/);
});
test('unknown and rejected publication receipts never authorize new commit', () => {
  const recovery = {operation_id: raw.operation_id, phase: 'test', revision: raw.revision};
  for (const status of ['unknown', 'rejected']) {
    const projected = projectKeyDraft({...unavailable, recovery, actions: ['cancel'],
      publication_receipt: {operation_id: raw.operation_id, status},
    });
    assert.equal(projected.publication, status);
    assert.equal(projected.view.published, false);
    const flow = openDraft(projected.view);
    assert.deepEqual(draftActions(flow), ['status']);
    assert.equal(automaticDraftAction(flow), null);
  }
});
test('original physical response proof is read-only, not publication authorization', () => {
  const observed = {operation_id: raw.operation_id, status: 'model_responded',
    physical_receipt_verified: true};
  assert.equal(originalKeyDraftResult(observed, raw.operation_id), 'model_responded');
  assert.equal(originalKeyDraftResult({operation_id: raw.operation_id, status: 'unknown'}, raw.operation_id), 'unknown');
  for (const patch of [{operation_id: 'wrong'}, {physical_receipt_verified: false},
    {physical_receipt_verified: undefined}, {commit_policy: 'automatic'}]) {
    assert.throws(() => originalKeyDraftResult({...observed, ...patch}, raw.operation_id), /provider draft/);
  }
  const flow = openDraft(projectKeyDraft(unavailable).view);
  assert.equal(automaticDraftAction(flow), null);
  assert.equal(flow.view.published, false);
});

const proof = {operation_id: raw.operation_id, status: 'model_responded', physical_receipt_verified: true};
const commitReady = {...unavailable, step: 'commit_ready', revision: 'ready-r3',
  actions: ['commit', 'cancel'], generation_verified: true, commit_policy: 'automatic',
  original_status: proof};
test('exact server commit_ready status authorizes automatic publication only on canonical proof', () => {
  const ready = projectKeyDraft(commitReady);
  assert.equal(automaticDraftAction(openDraft(ready.view)), 'commit');
  const recovery = {operation_id: raw.operation_id, phase: 'test', revision: raw.revision};
  const waiting = openDraft(projectKeyDraft({...unavailable, recovery, actions: ['cancel']}).view);
  const status = beginDraftAction(waiting, 'status');
  const next = acceptDraftView(status, status.pending, ready.view);
  assert.equal(automaticDraftAction(next), 'commit');
  for (const patch of [
    {original_status: undefined}, {original_status: {...proof, physical_receipt_verified: false}},
    {original_status: {...proof, operation_id: 'wrong'}}, {generation_verified: false},
    {commit_policy: 'none'}, {commit_policy: 'retry_only'}, {actions: ['commit']},
    {recovery}, {publication_receipt: {operation_id: raw.operation_id, status: 'unknown'}},
  ]) assert.throws(() => projectKeyDraft({...commitReady, ...patch}), /provider draft/);
});
test('server retry_only requires exact unknown publication receipt and never auto commits', () => {
  const retry = projectKeyDraft({...commitReady, commit_policy: 'retry_only',
    publication_receipt: {operation_id: raw.operation_id, status: 'unknown'}});
  const reopened = openDraft(retry.view);
  assert.equal(automaticDraftAction(reopened), null);
  assert.equal(reopened.error.retry, 'commit');
  const committing = beginDraftAction(reopened, 'commit');
  const applied = acceptDraftView(committing, committing.pending, projectKeyDraft(committed).view);
  assert.equal(applied.view.published, true);
});
test('actual catalog and preview validate shape, identity and disabled execution', () => {
  const catalog = {revision: 'catalog-r1', saved_preference: null, models: [{id: 'gpt-6-luna', label: 'Luna',
    efforts: [{id: 'medium', label: 'Medium'}], availability: 'available'}]};
  assert.deepEqual(projectDraftCatalog(catalog), catalog);
  assert.throws(() => projectDraftCatalog({...catalog, models: [...catalog.models, ...catalog.models]}), /provider draft/);
  assert.throws(() => projectDraftCatalog({...catalog, models: [{...catalog.models[0], availability: 'verified'}]}), /provider draft/);
  const preview = {revision: 'preview-r1', operation_id: raw.operation_id,
    catalog_revision: catalog.revision, scope_commitment: 'scope-digest',
    maximum_reviewed_liability_usd: '0.001792', execution_available: false};
  assert.equal(projectDraftPreview(preview, raw.operation_id, catalog.revision).executionAvailable, false);
  for (const patch of [{execution_available: true}, {operation_id: 'wrong'},
    {catalog_revision: 'wrong'}, {scope_commitment: ''}])
    assert.throws(() => projectDraftPreview({...preview, ...patch}, raw.operation_id, catalog.revision), /provider draft/);
  for (const status of ['not_dispatched', 'unknown_held', 'response_not_verified'])
    assert.equal(originalKeyDraftResult({operation_id: raw.operation_id, status}, raw.operation_id), status);
});

test('saved preference metadata preserves incompatible history without substituting it', () => {
  const catalog = {revision: 'r', models: [{id: 'gpt-6-luna', label: 'Luna',
    efforts: [{id: 'medium', label: 'Medium'}], availability: 'available'}]};
  const saved_preference = {model_id: 'gpt-6-luna', thinking_id: 'medium', mode_id: 'standard', compatible: true};
  assert.deepEqual(projectDraftCatalog({...catalog, saved_preference}).saved_preference, saved_preference);
  const incompatible = {...saved_preference, thinking_id: 'high', compatible: false};
  assert.deepEqual(projectDraftCatalog({...catalog, saved_preference: incompatible}).saved_preference, incompatible);
  assert.throws(() => projectDraftCatalog({...catalog, saved_preference: {...incompatible, compatible: true}}), /provider draft/);
  assert.throws(() => projectDraftCatalog({...catalog, saved_preference: {...saved_preference, mode_id: 'pro'}}), /provider draft/);
});
