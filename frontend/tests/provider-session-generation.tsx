/** Browser-only regression: real React provider context, deferred mock HTTP,
 * no inference, no authentication service, and no product UI changes. */
import { useLayoutEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { flushSync } from 'react-dom';
import { ProviderUiProvider, useProviderUI } from '../src/provider-ui-transport';
import { effectiveConnection, type Inventory, type Catalog } from '../src/provider-ui-contract';
import { ModelProviderDialog, ConnectionModelSelector } from '../src/ProviderUi';

type Context = NonNullable<ReturnType<typeof useProviderUI>>;
type Pending = {
  path: string; method: string; signal: AbortSignal | null; body: Record<string, unknown>;
  respond: (body: unknown, status?: number) => void;
};
const requests: Pending[] = [];
const originalFetch = window.fetch;
const originalOpen = window.open;
const journalKey = (generation: string) => 'sigma.provider-operation.' + generation;
const prefix = 'provider-session-regression-';
const generations = ['a', 'b', 'c', 'd', 'setup', 'registered'].map(x => prefix + x);
const [a, b, c, d, legacySetup, registered] = generations;
const inventory = (label: string): Inventory => ({
  provider_ui_version: 1, revision: 'same-revision', mode: 'explicit', explicit_selection: true,
  model_selection_enabled: true, requested_connection_id: 'same-connection',
  effective_connection_id: 'same-connection',
  connections: [{ connection_id: 'same-connection', provider: 'gemini', availability: 'available', account_label: label }],
});
const browse = (label: string): Inventory => ({
  ...inventory(label), mode: 'browse', model_selection_enabled: false,
  requested_connection_id: null, effective_connection_id: null,
});
function assert(value: unknown, message: string): asserts value {
  if (!value) throw new Error(message);
}
const tick = () => new Promise<void>(resolve => window.setTimeout(resolve, 0));
async function until(predicate: () => boolean, message: string) {
  const deadline = performance.now() + 5000;
  while (!predicate()) {
    assert(performance.now() < deadline, message);
    await tick();
  }
}
async function next(path: string, method = 'GET'): Promise<Pending> {
  await until(() => requests.length > 0, 'No request: ' + method + ' ' + path);
  const request = requests.shift()!;
  assert(request.path === path && request.method === method, 'Unexpected request: ' + request.method + ' ' + request.path + '; expected ' + method + ' ' + path);
  return request;
}
const result = document.getElementById('result')!;
let current: Context | null = null;
let mounts = 0;
const observations: { generation: string; inventory: Inventory | null; stale: boolean; busy: boolean; uncertain: boolean }[] = [];
function context(): Context {
  assert(current, 'Provider context missing');
  return current;
}
function Probe({ generation }: { generation: string }) {
  const value = useProviderUI();
  assert(value, 'Provider context missing');
  useLayoutEffect(() => { mounts += 1; }, []);
  useLayoutEffect(() => {
    current = value;
    observations.push({ generation, inventory: value.inventory, stale: value.stale, busy: value.busy, uncertain: value.uncertain });
  });
  return null;
}
const root = createRoot(document.getElementById('root')!);
function DialogFixture() {
  const value = useProviderUI();
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" onClick={() => setOpen(true)}>Open provider fixture</button>
    {open && value?.inventory && <ModelProviderDialog inventory={value.inventory} transport={value.transport}
      runMutation={value.mutate} stale={value.stale} onClose={() => setOpen(false)}/>}
  </>;
}
function ModelFixture() {
  const value = useProviderUI();
  const connection = value?.inventory && !value.stale ? effectiveConnection(value.inventory) : undefined;
  return connection && value ? <ConnectionModelSelector key={connection.connection_id + ':' + value.inventory?.revision}
    connection={connection} transport={value.transport} runMutation={value.mutate} blocked={value.busy}/> : null;
}
function render(generation: string, controls?: 'dialog' | 'model', ready = true) {
  flushSync(() => root.render(<ProviderUiProvider enabled capability={ready ? 2 : undefined}
    sessionGeneration={generation} legacyRevision="unchanged"
    connectorAvailable registrationReady={ready}>
    <Probe generation={generation}/>
    {controls === 'dialog' && <DialogFixture/>}
    {controls === 'model' && <ModelFixture/>}
  </ProviderUiProvider>));
}
function verifyNewGeneration(generation: string, previous: Pending) {
  const first = observations.find(row => row.generation === generation);
  assert(first && first.inventory === null && first.stale && !first.busy && !first.uncertain,
    'Old inventory or mutation state exposed on first render of ' + generation);
  assert(previous.signal?.aborted, 'Previous generation request was not aborted');
  assert(mounts === 1, 'Provider change remounted the application child');
}
async function acceptInventory(label: string) {
  const request = await next('/api/ai/providers');
  request.respond(inventory(label));
  await until(() => context().inventory?.connections[0]?.account_label === label && !context().stale, 'New inventory not published');
}
const select = (value: Context, connection: string | null, enabled = true) =>
  value.mutate(signal => value.transport.select(connection, 'same-revision', signal, enabled))
    .then(() => 'resolved', () => 'rejected');
function operationId(request: Pending, generation: string): string {
  const id = request.body.operation_id;
  assert(typeof id === 'string' && id.length > 0, 'Operation not journaled');
  assert(JSON.parse(sessionStorage.getItem(journalKey(generation)) ?? 'null')?.id === id, 'Wrong session journal');
  return id;
}
async function run() {
  for (const generation of generations) sessionStorage.removeItem(journalKey(generation));
  window.open = () => null; // No real OAuth navigation in this fixture.
  window.fetch = (input, init) => {
    const path = typeof input === 'string' ? input : input instanceof URL ? input.pathname : new URL(input.url).pathname;
    assert(path.startsWith('/api/ai/'), 'Unexpected network request: ' + path);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : {};
    // Intentionally ignore abort here: the delayed response may already
    // exist on the wire. The production client must independently fence it.
    return new Promise<Response>(resolve => requests.push({
      path, method: init?.method ?? 'GET', signal: init?.signal ?? null, body,
      respond: (value, status = 200) => resolve(new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })),
    }));
  };
  render(a);
  const oldGet = await next('/api/ai/providers');
  const oldA = context();
  render(b);
  verifyNewGeneration(b, oldGet);
  await acceptInventory('B');
  oldGet.respond(inventory('A'));
  await tick();
  assert(context().inventory?.connections[0]?.account_label === 'B', 'Delayed GET restored old inventory');
  await oldA.refresh();
  assert(await select(oldA, 'same-connection') === 'rejected', 'Old mutation closure accepted');
  let oldCleanupRejected = false;
  try { await oldA.transport.cancelGemini('old-attempt', 'attempt'); } catch { oldCleanupRejected = true; }
  assert(oldCleanupRejected && requests.length === 0, 'Old closure or cleanup dispatched after replacement');

  // Retire B before its write response: it must never fetch a receipt
  // using C's browser session or clear B's pending operation.
  const oldB = context();
  const bWrite = select(oldB, 'same-connection');
  const bPost = await next('/api/ai/providers/select', 'POST');
  const bId = operationId(bPost, b);
  await until(() => context().busy, 'Mutation did not expose busy state');
  render(c);
  verifyNewGeneration(c, bPost);
  await acceptInventory('C');
  bPost.respond({});
  assert(await bWrite === 'rejected', 'Retired write appeared successful');
  assert(requests.length === 0, 'Retired write read a receipt in replacement session');
  assert(JSON.parse(sessionStorage.getItem(journalKey(b)) ?? 'null')?.id === bId, 'Retired write lost its journal');

  // Retire C during an outstanding receipt read, then perform an actual
  // explicit None write under D with the exact same connection/revision.
  const cWrite = select(context(), 'same-connection');
  const cPost = await next('/api/ai/providers/select', 'POST');
  const cId = operationId(cPost, c);
  cPost.respond({});
  const cReceipt = await next('/api/ai/providers/operations/' + cId);
  render(d);
  verifyNewGeneration(d, cReceipt);
  await acceptInventory('D');
  const dWrite = select(context(), null, false);
  const dPost = await next('/api/ai/providers/select', 'POST');
  const dId = operationId(dPost, d);
  assert(dPost.body.connection_id === null && dPost.body.model_selection_enabled === false
    && dPost.body.expected_revision === 'same-revision', 'Explicit None write not preserved');
  cReceipt.respond({ operation_id: cId, status: 'applied' });
  assert(await cWrite === 'rejected', 'Retired receipt appeared successful');
  assert(JSON.parse(sessionStorage.getItem(journalKey(c)) ?? 'null')?.id === cId, 'Retired receipt cleared its journal');
  assert(JSON.parse(sessionStorage.getItem(journalKey(d)) ?? 'null')?.id === dId, 'Old receipt touched replacement journal');
  await until(() => context().busy, 'Retired receipt cleared replacement busy state');
  assert(context().inventory?.connections[0]?.account_label === 'D', 'Retired receipt replaced new inventory');

  dPost.respond({});
  (await next('/api/ai/providers/operations/' + dId)).respond({ operation_id: dId, status: 'applied' });
  (await next('/api/ai/providers')).respond(browse('D'));
  (await next('/api/ai/providers')).respond(browse('D'));
  assert(await dWrite === 'resolved', 'Replacement None write failed');
  await until(() => !context().busy && context().inventory?.mode === 'browse' && !context().stale, 'None state not published');
  assert(sessionStorage.getItem(journalKey(d)) === null, 'Confirmed replacement receipt not cleared');
  assert(JSON.parse(sessionStorage.getItem(journalKey(b)) ?? 'null')?.id === bId, 'Old B journal lost');
  assert(JSON.parse(sessionStorage.getItem(journalKey(c)) ?? 'null')?.id === cId, 'Old C journal lost');
  // Reconnect from explicit None, then reject a stale disconnect without
  // changing selection. The server's durable receipt, not 409 alone, settles it.
  const reconnected = { ...inventory('D reconnected'), revision: 'inventory-r2' };
  const disconnected = { ...reconnected, effective_connection_id: null,
    connections: [{ ...reconnected.connections[0], availability: 'unavailable' as const }] };
  const mutate = (action: (signal: AbortSignal) => Promise<unknown>) =>
    context().mutate(action).then(() => 'resolved', () => 'rejected');
  const reconnect = mutate(signal => context().transport.commitGemini!('verified-pending', 'fixture-project', 'same-revision', signal));
  const reconnectPost = await next('/api/ai/gemini/commit-selection', 'POST');
  const reconnectId = operationId(reconnectPost, d);
  assert(reconnectPost.body.expected_revision === 'same-revision', 'Reconnect lost selection revision');
  reconnectPost.respond({});
  (await next('/api/ai/providers/operations/' + reconnectId)).respond({ operation_id: reconnectId, status: 'applied', connection_id: 'same-connection' });
  (await next('/api/ai/providers')).respond(reconnected);
  (await next('/api/ai/providers')).respond(reconnected);
  assert(await reconnect === 'resolved', 'Reconnect failed');
  await until(() => context().inventory?.revision === 'inventory-r2', 'Reconnect revision not published');

  const staleDisconnect = mutate(signal => context().transport.disconnectGemini('same-connection', 'same-revision', signal));
  const stalePost = await next('/api/ai/gemini/disconnect', 'POST');
  const staleId = operationId(stalePost, d);
  assert(stalePost.body.expected_revision === 'same-revision' && stalePost.body.connection_id === 'same-connection', 'Disconnect did not preserve confirmed revision');
  stalePost.respond({ operation_id: staleId, status: 'rejected', error_code: 'stale_revision' }, 409);
  (await next('/api/ai/gemini/operations/' + staleId)).respond({ operation_id: staleId, status: 'rejected', error_code: 'stale_revision' });
  (await next('/api/ai/providers')).respond(reconnected);
  assert(await staleDisconnect === 'rejected', 'Stale disconnect was accepted');
  assert(sessionStorage.getItem(journalKey(d)) === null, 'Terminal rejected receipt did not settle journal');
  assert(context().inventory?.effective_connection_id === 'same-connection', 'Stale disconnect changed selection');

  const disconnect = mutate(signal => context().transport.disconnectGemini('same-connection', 'inventory-r2', signal));
  const disconnectPost = await next('/api/ai/gemini/disconnect', 'POST');
  const disconnectId = operationId(disconnectPost, d);
  assert(disconnectPost.body.expected_revision === 'inventory-r2', 'Current inventory revision missing');
  disconnectPost.respond({});
  (await next('/api/ai/gemini/operations/' + disconnectId)).respond({ operation_id: disconnectId, status: 'applied', connection_id: 'same-connection' });
  (await next('/api/ai/providers')).respond(disconnected);
  (await next('/api/ai/providers')).respond(disconnected);
  assert(await disconnect === 'resolved', 'Current disconnect failed');
  await until(() => context().inventory?.effective_connection_id === null && !context().busy, 'Disconnected state not published');
  assert(context().inventory?.requested_connection_id === 'same-connection', 'Disconnect silently selected a replacement');

  // A legacy pre-upgrade journal contains only the opaque operation ID and
  // route kind. Reconcile it by GET; never replay or upgrade its POST body.
  const legacyOperation = '12345678-1234-4123-8123-123456789abc';
  sessionStorage.setItem(journalKey(d), JSON.stringify({ id: legacyOperation, kind: 'gemini' }));
  const refresh = context().refresh();
  (await next('/api/ai/gemini/operations/' + legacyOperation)).respond({ operation_id: legacyOperation, status: 'applied' });
  (await next('/api/ai/providers')).respond(disconnected);
  await refresh;
  assert(sessionStorage.getItem(journalKey(d)) === null, 'Old receipt not reconciled');
  // Red's registered unknown-connection contract: the first POST and
  // exact retry return 404 with the same terminal rejected receipt. We
  // never issue that retry; read the original receipt and refresh instead.
  const missing = mutate(signal => context().transport.disconnectGemini('missing-connection', 'inventory-r2', signal));
  const missingPost = await next('/api/ai/gemini/disconnect', 'POST');
  const missingId = operationId(missingPost, d);
  const rejectedReceipt = { operation_id: missingId, status: 'rejected', error_code: 'connection_unknown' };
  missingPost.respond(rejectedReceipt, 404);
  (await next('/api/ai/gemini/operations/' + missingId)).respond(rejectedReceipt);
  (await next('/api/ai/providers')).respond(disconnected);
  assert(await missing === 'rejected', 'Unknown connection appeared disconnected successfully');
  await until(() => !context().busy && !context().stale && !context().uncertain, 'Terminal 404 did not reconcile');
  assert(sessionStorage.getItem(journalKey(d)) === null && requests.length === 0, 'Terminal 404 replayed or retained a settled operation');

  // A missing/unknown receipt is not proof of rejection. Never retry a write.
  const unknown = mutate(signal => context().transport.disconnectGemini('same-connection', 'inventory-r2', signal));
  const unknownPost = await next('/api/ai/gemini/disconnect', 'POST');
  const unknownId = operationId(unknownPost, d);
  unknownPost.respond({}, 404);
  (await next('/api/ai/gemini/operations/' + unknownId)).respond({ operation_id: unknownId, status: 'unknown' });
  assert(await unknown === 'rejected', 'Unknown receipt appeared successful');
  await until(() => context().uncertain && context().stale && !context().busy, 'Unknown outcome not locked');
  assert(JSON.parse(sessionStorage.getItem(journalKey(d)) ?? 'null')?.id === unknownId, 'Unknown outcome lost journal');
  assert(await mutate(signal => context().transport.disconnectGemini('same-connection', 'inventory-r2', signal)) === 'rejected', 'Unknown receipt allowed retry');
  assert(requests.length === 0, 'Unknown outcome caused another write');
  const terminal = context().refresh();
  (await next('/api/ai/gemini/operations/' + unknownId)).respond({ operation_id: unknownId, status: 'rejected', error_code: 'connection_unknown' });
  (await next('/api/ai/providers')).respond(reconnected);
  await terminal;
  await until(() => !context().uncertain && !context().stale && context().inventory?.effective_connection_id === 'same-connection', 'Terminal rejection not reconciled');
  assert(sessionStorage.getItem(journalKey(d)) === null, 'Terminal rejection journal not cleared');

  render(d, 'dialog');
  const parent = () => document.querySelector<HTMLDialogElement>('dialog.model-provider-dialog[open]');
  const confirmation = () => document.querySelector<HTMLDialogElement>('dialog.google-account-dialog[open]');
  result.dataset.phase = 'dialog-escape';
  await until(() => !!confirmation(), 'Confirmation did not open');
  result.dataset.phase = 'escape-confirmation';
  await until(() => !confirmation(), 'Escape did not close confirmation');
  assert(parent(), 'Escape also closed parent dialog');
  await until(() => document.activeElement?.textContent === 'Disconnect Gemini', 'Focus not restored');
  result.dataset.phase = 'dialog-stale';
  await until(() => !!confirmation(), 'Second confirmation did not open');
  const newer = { ...reconnected, revision: 'inventory-r3' };
  const competing = context().refresh();
  (await next('/api/ai/providers')).respond(newer);
  await competing;
  await until(() => !!confirmation()?.querySelector('button:disabled'), 'Stale confirmation not disabled');
  assert(requests.length === 0, 'Stale confirmation wrote without approval');
  result.dataset.phase = 'close-stale';
  await until(() => !parent(), 'Stale parent did not close');

  result.dataset.phase = 'dialog-disconnect';
  const clicked = await next('/api/ai/gemini/disconnect', 'POST');
  assert(clicked.body.expected_revision === 'inventory-r3', 'Dialog used stale revision');
  const clickedId = operationId(clicked, d);
  const removed = { ...newer, effective_connection_id: null, connections: [] };
  clicked.respond({});
  (await next('/api/ai/gemini/operations/' + clickedId)).respond({ operation_id: clickedId, status: 'applied', connection_id: 'same-connection' });
  (await next('/api/ai/providers')).respond(removed);
  (await next('/api/ai/providers')).respond(removed);
  await until(() => !parent() && !context().busy && context().inventory?.effective_connection_id === null, 'Disconnect dialog did not finish');
  assert(context().inventory?.requested_connection_id === 'same-connection', 'Dialog disconnect changed selection');

  result.dataset.phase = 'dialog-reconnect';
  (await next('/api/ai/gemini/start', 'POST')).respond({ attempt_id: 'fixture-attempt', authorization_url: 'https://accounts.google.com/o/oauth2/v2/auth?fixture=1' });
  (await next('/api/ai/gemini/status', 'POST')).respond({ status: 'project_selection', pending_id: 'fixture-pending', account_label: 'D reconnected again' });
  (await next('/api/ai/gemini/projects', 'POST')).respond({ confirmation_required: true, manual_allowed: false, discovery_status: 'complete',
    projects: [{ project_id: 'fixture-project', display_name: 'Fixture project' }] });
  (await next('/api/ai/gemini/verify', 'POST')).respond({ project_id: 'fixture-project', location: 'global',
    validation: { iam: 'verified', inference: 'unverified', vertex_api: 'enabled', billing: 'unknown' } });
  const confirmed = await next('/api/ai/gemini/commit-selection', 'POST');
  assert(confirmed.body.expected_revision === 'inventory-r3' && confirmed.body.pending_id === 'fixture-pending', 'Reconnect lost revision or identity');
  const confirmedId = operationId(confirmed, d);
  const again = { ...inventory('D reconnected again'), revision: 'inventory-r4' };
  confirmed.respond({});
  (await next('/api/ai/providers/operations/' + confirmedId)).respond({ operation_id: confirmedId, status: 'applied', connection_id: 'same-connection' });
  (await next('/api/ai/providers')).respond(again);
  (await next('/api/ai/providers')).respond(again);
  await until(() => context().inventory?.revision === 'inventory-r4' && !context().busy, 'Reconnect not published');

  render(d, 'model');
  const models: Catalog['models'] = [
    { id: 'fixture-a', label: 'Fixture A', availability: 'available', relative_cost: '
}
void run().then(() => {
  result.textContent = 'PASS: generation replacement, stale GET/write/receipt, exact same revision, journal isolation, explicit None, reconnect, stale/current disconnect, legacy/unknown receipt reconciliation, dialog lifecycle and Minimal';
  result.dataset.status = 'pass';
}).catch(error => {
  result.textContent = 'FAIL: ' + String(error);
  result.dataset.status = 'fail';
}).finally(() => {
  root.unmount();
  window.fetch = originalFetch;
  window.open = originalOpen;
  for (const generation of generations) sessionStorage.removeItem(journalKey(generation));
});
,
      efforts: [{ id: 'high', label: 'High' }, { id: 'minimal', label: 'Minimal' }] },
    { id: 'fixture-b', label: 'Fixture B', availability: 'available', relative_cost: '
}
void run().then(() => {
  result.textContent = 'PASS: generation replacement, stale GET/write/receipt, exact same revision, journal isolation, explicit None, reconnect, stale/current disconnect, rejected/unknown receipts, dialog lifecycle, Minimal and legacy setup isolation';
  result.dataset.status = 'pass';
}).catch(error => {
  result.textContent = 'FAIL: ' + String(error);
  result.dataset.status = 'fail';
}).finally(() => {
  root.unmount();
  window.fetch = originalFetch;
  window.open = originalOpen;
  for (const generation of generations) sessionStorage.removeItem(journalKey(generation));
});
,
      efforts: [{ id: 'minimal', label: 'Minimal' }, { id: 'high', label: 'High' }] },
  ];
  const catalog: Catalog = { connection_id: 'same-connection', revision: 'pref-r1', models,
    selected_model_id: 'fixture-a', selected_thinking_id: 'high' };
  (await next('/api/ai/providers/same-connection/models')).respond(catalog);
  result.dataset.phase = 'model-minimal';
  const pref = await next('/api/ai/providers/same-connection/preferences', 'PUT');
  assert(pref.body.expected_revision === 'pref-r1' && pref.body.thinking_id === 'minimal', 'Keyboard cycle lost Minimal or preference revision');
  const prefId = operationId(pref, d);
  const minimalCatalog = { ...catalog, revision: 'pref-r2', selected_thinking_id: 'minimal' };
  pref.respond({});
  (await next('/api/ai/providers/operations/' + prefId)).respond({ operation_id: prefId, status: 'applied' });
  (await next('/api/ai/providers/same-connection/models')).respond(minimalCatalog);
  (await next('/api/ai/providers')).respond(again);
  await until(() => !!document.querySelector('button[aria-label*="Minimal"]:not(:disabled)'), 'Minimal not displayed');
  result.dataset.phase = 'model-switch';
  const modelWrite = await next('/api/ai/providers/same-connection/preferences', 'PUT');
  assert(modelWrite.body.expected_revision === 'pref-r2' && modelWrite.body.model_id === 'fixture-b' && modelWrite.body.thinking_id === 'minimal', 'Model switch lost Minimal or used inventory revision');
  const modelId = operationId(modelWrite, d);
  modelWrite.respond({});
  (await next('/api/ai/providers/operations/' + modelId)).respond({ operation_id: modelId, status: 'applied' });
  (await next('/api/ai/providers/same-connection/models')).respond({ ...minimalCatalog, revision: 'pref-r3', selected_model_id: 'fixture-b' });
  (await next('/api/ai/providers')).respond(again);
  await until(() => !!document.querySelector('button[aria-label*="Fixture B"][aria-label*="Minimal"]:not(:disabled)'), 'Model switch did not retain Minimal');
  // The separate credential-setup transport must also retire across a
  // legacy-to-registered transition. Do not dispatch old cleanup in the
  // new registered browser, or change the registered selection.
  render(legacySetup, undefined, false);
  const oldSetup = context().geminiSetupTransport?.setupGeminiRequest;
  assert(oldSetup, 'Legacy setup transport missing');
  const setupStart = oldSetup('start', {}).then(() => 'resolved', () => 'rejected');
  const setupPost = await next('/api/ai/gemini/start', 'POST');
  render(registered);
  verifyNewGeneration(registered, setupPost);
  await acceptInventory('Registered');
  assert(!context().geminiSetupTransport, 'Registered context exposed legacy setup transport');
  setupPost.respond({ attempt_id: 'old-setup-attempt' });
  assert(await setupStart === 'rejected', 'Old setup start appeared successful');
  assert(await oldSetup('cancel', { attempt_id: 'old-setup-attempt' }).then(() => false, () => true), 'Old setup cleanup dispatched');
  assert(context().inventory?.connections[0]?.account_label === 'Registered', 'Setup changed registered selection');
  assert(requests.length === 0 && mounts === 1, 'Unexpected request or application remount');
}
void run().then(() => {
  result.textContent = 'PASS: generation replacement, stale GET/write/receipt, exact same revision, journal isolation, explicit None, reconnect, stale/current disconnect and legacy receipt reconciliation';
  result.dataset.status = 'pass';
}).catch(error => {
  result.textContent = 'FAIL: ' + String(error);
  result.dataset.status = 'fail';
}).finally(() => {
  root.unmount();
  window.fetch = originalFetch;
  window.open = originalOpen;
  for (const generation of generations) sessionStorage.removeItem(journalKey(generation));
});
