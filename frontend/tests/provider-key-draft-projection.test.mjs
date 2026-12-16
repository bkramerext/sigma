import test from 'node:test';
import assert from 'node:assert/strict';
import { projectKeyDraft } from '../src/provider-key-draft-projection.ts';
import { openDraft, draftActions, automaticDraftAction, beginDraftAction, acceptDraftView } from '../src/provider-draft-flow.ts';

// Exact safe fields emitted by C provider_key_draft._project at e196383f.
const raw = {
  draft_id: 'draft-id', revision: 'revision-1', slot: 'secondary',
  connection_id: 'direct-key-connection', operation_id: 'original-operation',
  step: 'model_selection', actions: ['choose_model', 'cancel'],
  credential_configured: true, generation_verified: false, committed: false,
  execution_available: false, recovery: null, commit_policy: 'none', model: null, effort: null, mode: 'standard',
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
