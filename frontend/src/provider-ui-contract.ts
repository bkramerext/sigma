/** UI-facing logical contract; HTTP adapter belongs at the agreed API boundary. */
export type PMTSlot = 'primary' | 'secondary';
export type SecondarySelection = {
  configured: boolean; requested_connection_id: string | null; effective_connection_id: string | null;
  unavailable_reason: string | null;
};
export type PMTSwap = {
  expected_revision: string; primary_connection_id: string; secondary_connection_id: string;
  primary_preference_revision: string; secondary_preference_revision: string;
};
export const explicitProviderKinds = ['chatgpt', 'gemini', 'chatgpt_sponsored'] as const;
export type ProviderKind = typeof explicitProviderKinds[number];
export type ConnectionMethod = 'account' | 'api_key';
export type ApiKeyStatus = { configured: boolean; revision: string; key_length?: number };
export type Connection = {
  connection_id: string; provider: ProviderKind; account_label?: string; project_id?: string; sponsored?: boolean;
  connection_method?: ConnectionMethod;
  availability: 'available' | 'unavailable' | 'temporarily_throttled';
};
export type Inventory = {
  provider_ui_version?: 1; revision: string; mode: 'auto' | 'explicit' | 'browse';
  explicit_selection?: true; model_selection_enabled?: boolean; personal_staging_available?: boolean;
  api_key_configuration_available?: boolean; api_key_revision?: string | null;
  requested_connection_id: string | null; effective_connection_id: string | null;
  unavailable_reason?: string; connections: Connection[]; secondary?: SecondarySelection;
};
export const providerKinds = ['chatgpt', 'claude', 'gemini', 'chatgpt_sponsored'] as const;
export const providerLabels = { chatgpt: 'ChatGPT', chatgpt_sponsored: 'Sponsored', gemini: 'Gemini', claude: 'Claude' } as const;
export function effectiveConnection(inventory: Inventory): Connection | undefined {
  // The server is the only authority for effective selection. Do not resolve
  // auto precedence here, and never turn unavailable explicit into auto.
  if (inventory.mode === 'browse' || inventory.model_selection_enabled === false) return undefined;
  if ((inventory.mode === 'explicit' || inventory.explicit_selection) && inventory.requested_connection_id !== inventory.effective_connection_id) return undefined;
  return inventory.connections.find(c => c.connection_id === inventory.effective_connection_id && c.availability === 'available');
}
/** The header only shows a real, available saved Secondary provider.
 * Catalog state is intentionally irrelevant; the dialog remains accessible. */
export function secondaryPillVisible(inventory: Inventory): boolean {
  const secondary = inventory.secondary;
  if (inventory.mode === 'browse' || inventory.model_selection_enabled === false
    || !secondary?.configured || !secondary.effective_connection_id
    || secondary.requested_connection_id !== secondary.effective_connection_id) return false;
  return inventory.connections.some(c => c.connection_id === secondary.effective_connection_id && c.availability === 'available');
}
/** A dialog draft is not a persisted browse-only choice. Preserve a server
 * resolved automatic selection, and permit explicit None from unchosen or
 * unresolved states without ever inferring a fallback connection. */
export function dialogInitialConnection(inventory: Inventory, slot: PMTSlot = 'primary'): Connection | undefined {
  if (inventory.mode === 'browse' || inventory.model_selection_enabled === false) return undefined;
  if (slot === 'secondary') return inventory.connections.find(c => c.connection_id === inventory.secondary?.requested_connection_id);
  if (inventory.mode === 'auto' && inventory.requested_connection_id === null) return effectiveConnection(inventory);
  return inventory.connections.find(c => c.connection_id === inventory.requested_connection_id);
}
/** Legacy ChatGPT rows are account sign-in; never choose a key implicitly. */
export function connectionMethod(connection?: Connection): ConnectionMethod {
  return connection?.connection_method === 'api_key' ? 'api_key' : 'account';
}
export function connectionForMethod(inventory: Inventory, kind: ProviderKind, method: ConnectionMethod, slot: PMTSlot): Connection | undefined {
  const initial = dialogInitialConnection(inventory, slot);
  const matches = (c: Connection) => c.provider === kind && (kind !== 'chatgpt' || connectionMethod(c) === method);
  return initial && matches(initial) ? initial : inventory.connections.find(c => matches(c) && c.availability === 'available')
    ?? (kind === 'chatgpt' && method === 'api_key' ? inventory.connections.find(matches) : undefined);
}
export function isUnchangedProviderDraft(inventory: Inventory, enabled: boolean, kind: ProviderKind, next: ProviderKind, active: boolean): boolean {
  return active ? enabled && next === kind : !enabled && inventory.mode === 'browse';
}
/** Registered disconnects are selection-revision fenced; legacy setup is not.
 * The operation ID is added once by the existing durable journal. */
export function geminiDisconnectBody(connectionId: string, revision: string, registered: boolean): { connection_id: string; expected_revision?: string } {
  if (registered && !revision) throw new Error('Current provider inventory revision is required');
  return registered ? { connection_id: connectionId, expected_revision: revision } : { connection_id: connectionId };
}
export type ProjectDiscovery = {
  pending_id: string; account_label: string; projects: { project_id: string; label: string }[];
  discovery_status: 'ready' | 'empty' | 'discovery_denied' | 'truncated' | 'error';
  manual_allowed: boolean;
};
/** Normalize the provider's project-discovery response once for every connection surface.
 * A successful list request is not evidence that the project can run inference. */
export function parseProjectDiscovery(pendingId: string, accountLabel: string, value: unknown): ProjectDiscovery {
  const record = (item: unknown): item is Record<string, unknown> => !!item && typeof item === 'object' && !Array.isArray(item);
  if (!record(value) || value.confirmation_required !== true || typeof value.manual_allowed !== 'boolean'
    || !['complete', 'unavailable', 'truncated'].includes(String(value.discovery_status))
    || !Array.isArray(value.projects)
    || !value.projects.every(row => record(row) && typeof row.project_id === 'string' && typeof row.display_name === 'string')) {
    throw new Error('Invalid Google Cloud project list.');
  }
  const projects = value.projects.map(row => ({project_id: row.project_id as string, label: row.display_name as string}));
  const discoveryStatus: ProjectDiscovery['discovery_status'] = value.discovery_status === 'complete'
    ? (projects.length ? 'ready' : 'empty') : value.discovery_status === 'truncated' ? 'truncated' : 'discovery_denied';
  return {pending_id: pendingId, account_label: accountLabel, projects, discovery_status: discoveryStatus, manual_allowed: value.manual_allowed};
}
/** Empty discovery is a settled failure to provide selectable projects, not
 * authorization failure or proof that no manually authorized project exists. */
export function projectDiscoveryIssue(discovery: ProjectDiscovery): string | null {
  if (discovery.projects.length) return null;
  const reason = discovery.discovery_status === 'empty'
    ? 'No accessible Google Cloud projects were found for this account.'
    : 'Google Cloud projects could not be listed for this account.';
  return reason + (discovery.manual_allowed
    ? ' Choose another account or enter an authorized project ID manually.'
    : ' Choose another account with an authorized project.');
}
export function preselectedProject(discovery: ProjectDiscovery): string {
  return discovery.discovery_status === 'ready' && discovery.projects.length === 1 ? discovery.projects[0].project_id : '';
}
export function canConfirmProject(discovery: ProjectDiscovery, project: string, manual: boolean): boolean {
  if (manual) return discovery.manual_allowed && /^[a-z][a-z0-9-]{4,28}[a-z0-9]$/.test(project);
  return (discovery.discovery_status === 'ready' || discovery.discovery_status === 'truncated') && discovery.projects.some(p => p.project_id === project);
}
export type Effort = { id: string; label: string };
export type ReasoningMode = 'standard' | 'pro';
export type ModeChoice = { id: ReasoningMode; label: string };
export type Model = {
  id: string; label: string; efforts: Effort[]; relative_cost?: string; modes?: ModeChoice[];
  generation_verified?: boolean;
  availability: 'available' | 'advertised' | 'unavailable' | 'temporarily_throttled';
};
export type Catalog = {
  connection_id: string; revision: string; models: Model[];
  selected_model_id: string | null; selected_thinking_id: string | null; selected_mode_id?: ReasoningMode; prefer_pro?: boolean;
};
export function eligibleModels(catalog: Catalog): Model[] {
  return catalog.models.filter(m => m.availability === 'available' && m.efforts.length > 0);
}
function lowestEffort(model: Model): string | null {
  // Provider catalogs need not list reasoning efforts from lowest to highest.
  const order = ['none', 'instant', 'minimal', 'low', 'medium', 'high', 'xhigh', 'extra_high', 'max', 'pro'];
  const rank = (effort: Effort) => {
    const index = order.indexOf(effort.id.toLowerCase().replaceAll('-', '_'));
    return index < 0 ? order.length : index;
  };
  return [...model.efforts].sort((a, b) => rank(a) - rank(b))[0]?.id ?? null;
}
export function compatibleEffort(model: Model, current: string | null): string | null {
  return model.efforts.find(e => e.id === current)?.id ?? lowestEffort(model);
}
/** Project catalog metadata is only a candidate list, not proof of generation.
 * Try the cheapest reviewed compatible alternatives, retaining Thinking where possible. */
export function geminiRecoveryCandidates(catalog: Catalog): {model: Model; thinking: string}[] {
  const price = (model: Model) => model.relative_cost && /^[$]{1,3}$/.test(model.relative_cost) ? model.relative_cost.length : Infinity;
  return eligibleModels(catalog)
    .filter(model => model.id !== catalog.selected_model_id && modeCompatible(model, catalog.selected_mode_id))
    .sort((a, b) => Number(b.generation_verified === true) - Number(a.generation_verified === true)
      || price(a) - price(b) || a.label.localeCompare(b.label))
    .flatMap(model => {
      const thinking = compatibleEffort(model, catalog.selected_thinking_id);
      return thinking ? [{model, thinking}] : [];
    });
}

/** Only a definite provider rejection authorizes trying another model.
 * The caller owns the exact-scope CAS and ordinary diagnostic admission. */
export async function discoverGeminiModel(
  catalog: Catalog,
  probe: (model: Model, thinking: string) => Promise<ModelTestStatus>,
): Promise<ModelTestStatus | null> {
  for (const {model, thinking} of geminiRecoveryCandidates(catalog)) {
    const result = await probe(model, thinking);
    if (!modelTestRejected(result)) return result;
  }
  return null;
}

/** Fill absent preferences only; never replace an explicit unavailable choice. */
export function missingModelDefaults(catalog: Catalog): {model: Model; thinking: string} | null {
  if (catalog.selected_model_id && catalog.selected_thinking_id) return null;
  const price = (model: Model) => model.relative_cost && /^[$]{1,3}$/.test(model.relative_cost) ? model.relative_cost.length : Infinity;
  const choices = eligibleModels(catalog).filter(model => catalog.prefer_pro !== undefined || modeCompatible(model, catalog.selected_mode_id));
  const model = catalog.selected_model_id
    ? choices.find(candidate => candidate.id === catalog.selected_model_id)
    : [...choices].sort((a, b) => price(a) - price(b) || a.label.localeCompare(b.label))[0];
  if (!model) return null;
  const thinking = lowestEffort(model);
  return thinking ? {model, thinking} : null;
}
export function catalogMatches(catalog: Catalog, connection: Connection): boolean {
  return catalog.connection_id === connection.connection_id;
}
export function isHigherCost(current: Model | undefined, next: Model): boolean {
  const tier = (m?: Model) => m?.relative_cost && /^[$]{1,3}$/.test(m.relative_cost) ? m.relative_cost.length : null;
  const before = tier(current), after = tier(next);
  return before !== null && after !== null && after > before;
}

/** The credential-fenced server catalog alone advertises Mode. Never infer it
 * from a provider/model name. Standard-only legacy catalogs remain unchanged. */
export function availableModes(model: Model | undefined): ModeChoice[] {
  return model?.availability === 'available' ? model.modes ?? [] : [];
}
/** Preserve Pro on every edit, or block the edit until the user explicitly
 * selects Standard. Undefined means an older/standard-only catalog. */
export function modeCompatible(model: Model, mode: ReasoningMode | undefined): boolean {
  const options = availableModes(model);
  return mode !== 'pro' || (options.some(option => option.id === 'pro') && options.some(option => option.id === 'standard'));
}
export function modeForSave(model: Model, mode: ReasoningMode | undefined): ReasoningMode | undefined {
  if (!modeCompatible(model, mode)) throw new Error('Saved Pro is unavailable for this model.');
  return availableModes(model).some(option => option.id === mode) ? mode : undefined;
}
/** Current physical mode for an explicitly saved opportunistic preference. */
export function preferredMode(model: Model | undefined, preferPro: boolean): ReasoningMode {
  return preferPro && !!model && modeCompatible(model, 'pro') ? 'pro' : 'standard';
}
export function modeLabel(model: Model | undefined, mode: ReasoningMode | undefined): string | undefined {
  return availableModes(model).find(option => option.id === mode)?.label;
}

/** Swap must use fresh slot-specific catalog revisions. The backend moves the
 * complete selection atomically; the frontend must never synthesize a mode. */
export function catalogSelectionUsable(catalog: Catalog): boolean {
  return eligibleModels(catalog).some(model => model.id === catalog.selected_model_id
    && modeCompatible(model, catalog.selected_mode_id)
    && model.efforts.some(effort => effort.id === catalog.selected_thinking_id));
}

/** Only compare committed selection, never infer Secondary from Primary. */
export function setupConnectionId(inventory: Inventory, slot: PMTSlot): string | null {
  if (inventory.mode === 'browse' || inventory.model_selection_enabled === false) return null;
  if (slot === 'secondary') return inventory.secondary?.configured ? inventory.secondary.requested_connection_id : null;
  return inventory.requested_connection_id ?? effectiveConnection(inventory)?.connection_id ?? null;
}

export type SetupCheck = {
  provider: string; payer: string; model: string; effort: string; mode: string;
  available: boolean; generationPreviouslyVerified: boolean; cutoffWarning: boolean;
};
type SetupReads = {
  catalog: (id: string, signal: AbortSignal, slot: PMTSlot) => Promise<Catalog>;
};

/** Check the dialog's frozen selection against its slot-specific catalog only.
 * Inventory GET can initialize/promote selections; never call it here.
 * This does not independently verify the current committed slot or generation. */
export async function checkProviderSetup(
  reads: SetupReads, expected: Inventory, slot: PMTSlot, expectedCatalog: Catalog | undefined, signal: AbortSignal,
): Promise<SetupCheck> {
  const id = setupConnectionId(expected, slot);
  if (!id) throw new Error('No committed provider for this slot.');
  if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
  const connection = expected.connections.find(row => row.connection_id === id);
  if (!connection) throw new Error('Saved connection unavailable.');
  const effective = slot === 'secondary' ? expected.secondary?.effective_connection_id : expected.effective_connection_id;
  const payer = connection.provider === 'gemini' ? 'Google Cloud project' : connection.provider === 'chatgpt_sponsored' ? 'Sponsored allowance' : connectionMethod(connection) === 'api_key' ? 'User-funded OpenAI API' : 'Personal allowance';
  const unavailable = { provider: providerLabels[connection.provider], payer, model: 'Unavailable', effort: 'Unavailable', mode: 'Unavailable',
    available: false, generationPreviouslyVerified: false, cutoffWarning: false };
  if (connection.availability !== 'available' || effective !== id) return unavailable;
  if (!expectedCatalog || expectedCatalog.connection_id !== id)
    throw new Error('Saved model settings changed. Reopen the dialog to check setup.');
  const catalog = await reads.catalog(id, signal, slot);
  if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
  if (catalog.connection_id !== id
    || catalog.revision !== expectedCatalog.revision || catalog.selected_model_id !== expectedCatalog.selected_model_id
    || catalog.selected_thinking_id !== expectedCatalog.selected_thinking_id || catalog.selected_mode_id !== expectedCatalog.selected_mode_id)
    throw new Error('Saved model settings changed. Reopen the dialog to check setup.');
  const model = catalog.models.find(row => row.id === catalog.selected_model_id);
  const effort = model?.efforts.find(row => row.id === catalog.selected_thinking_id);
  return { ...unavailable, model: model?.label ?? 'Not selected', effort: effort?.label ?? 'Not selected',
    mode: catalog.selected_mode_id ?? 'Not reported', available: catalogSelectionUsable(catalog),
    generationPreviouslyVerified: model?.generation_verified === true,
    cutoffWarning: connection.provider === 'gemini' && model?.id === 'gemini-3.6-flash' && model.generation_verified !== true };
}

/** Preview is metadata only; no catalog response can authorize execution. */
export type GeminiModelTestPreview = {
  operation_id: string; slot: PMTSlot; model: string; effort: string; mode: ReasoningMode;
  transport: 'gemini'; funding: 'google_project'; region: 'global';
  selection_revision: string; preference_revision: string;
  budget_commitment: string; scope_commitment: string;
  maximum_reviewed_liability_usd: string; maximum_test_liability_usd: string;
  total_token_bound: number; output_token_bound: number; execution_available: boolean;
  one_shot?: boolean; routine?: true;
  status: 'cost_bound_unavailable' | 'dispatch_disabled' | 'ready' | 'one_shot_used';
  client_execution_attempted?: boolean;
};
export type GeminiConnectionCheck = {
  operation_id: string; slot: PMTSlot; transport: 'gemini'; funding: 'google_project';
  model: string; effort: string; mode: ReasoningMode;
  selection_revision: string; preference_revision: string;
  project_access: {iam: 'verified' | 'denied' | 'unverified'; vertex_api: 'enabled' | 'disabled' | 'unknown'; billing: 'enabled' | 'disabled' | 'unknown'};
  generation_verified: false;
};
export function geminiConnectionCheckValue(value: unknown, slot: PMTSlot, id: string): GeminiConnectionCheck {
  if (!modelTestRecord(value) || value.operation_id !== id || value.slot !== slot
    || value.transport !== 'gemini' || value.funding !== 'google_project' || value.generation_verified !== false
    || !['model', 'effort', 'selection_revision', 'preference_revision'].every(k => typeof value[k] === 'string' && !!value[k])
    || !['standard', 'pro'].includes(String(value.mode)) || !modelTestRecord(value.project_access)
    || !['verified', 'denied', 'unverified'].includes(String(value.project_access.iam))
    || !['enabled', 'disabled', 'unknown'].includes(String(value.project_access.vertex_api))
    || !['enabled', 'disabled', 'unknown'].includes(String(value.project_access.billing))) {
    throw new Error('Connection check unavailable.');
  }
  return value as unknown as GeminiConnectionCheck;
}
export function geminiConnectionCheckMatches(check: GeminiConnectionCheck, inventory: Inventory, slot: PMTSlot, catalog: Catalog): boolean {
  const id = setupConnectionId(inventory, slot);
  return !!id && id === (slot === 'secondary' ? inventory.secondary?.effective_connection_id : inventory.effective_connection_id)
    && inventory.connections.some(c => c.connection_id === id && c.provider === 'gemini' && c.availability === 'available')
    && check.slot === slot && check.selection_revision === inventory.revision && catalog.connection_id === id
    && check.preference_revision === catalog.revision && check.model === catalog.selected_model_id
    && check.effort === catalog.selected_thinking_id && check.mode === (catalog.selected_mode_id ?? 'standard');
}
export function geminiConnectionCheckOutcome(check: GeminiConnectionCheck): { succeeded: boolean; message: string } {
  const access = check.project_access;
  if (access.vertex_api === 'disabled') return {succeeded: false, message: 'Vertex AI is disabled for this Google Cloud project.'};
  if (access.billing === 'disabled') return {succeeded: false, message: 'Billing is disabled for this Google Cloud project.'};
  if (access.iam === 'denied') return {succeeded: false, message: 'Google denied access to this project.'};
  if (access.iam !== 'verified') return {succeeded: false, message: 'Google project access could not be verified.'};
  return {succeeded: true, message: 'Project access verified. Model response not tested.'};
}
export type GeminiModelTestStatus = {
  slot: PMTSlot; status: string; http_status: number | null;
  physical_receipt_verified: boolean; execution_available: boolean;
};
const modelTestRecord = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value);
const decimalUsd = (value: unknown): value is string =>
  typeof value === 'string' && /^\d+(\.\d+)?$/.test(value) && value.length <= 32;
/** Compare bounded decimal strings exactly, without binary float rounding at the cap. */
function usdKey(value: string): string {
  const [whole, fraction = ''] = value.split('.');
  return whole.padStart(32, '0') + fraction.padEnd(32, '0');
}
function modelTestBudgetWithin(preview: Pick<GeminiModelTestPreview, 'one_shot' | 'routine' | 'maximum_reviewed_liability_usd' | 'maximum_test_liability_usd'>): boolean {
  const oneShot = preview.one_shot;
  const amount = preview.maximum_reviewed_liability_usd;
  const ceiling = preview.maximum_test_liability_usd;
  if ((oneShot !== undefined && typeof oneShot !== 'boolean')
    || !decimalUsd(amount) || !decimalUsd(ceiling)) return false;
  if (preview.routine === true) return oneShot === false && usdKey(amount) > usdKey('0') && usdKey(amount) === usdKey(ceiling);
  return usdKey(amount) > usdKey('0') && usdKey(amount) <= usdKey(ceiling)
    && usdKey(ceiling) <= usdKey(oneShot === true ? '1.58' : '0.01');
}
export const ONE_SHOT_USED_MESSAGE = 'Model response not verified.';
export function modelTestBlockedMessage(preview: ModelTestPreview): string {
  if (preview.transport === 'chatgpt') return 'ChatGPT model test unavailable. No model request was sent.';
  if (preview.status === 'one_shot_used') return ONE_SHOT_USED_MESSAGE;
  if (preview.routine) return 'Model test unavailable under the current inference budget.';
  if (preview.status === 'cost_bound_unavailable') return preview.one_shot === true
    ? 'Model test unavailable: cannot safely run within the one-time $1.58 cost limit.'
    : 'Model test unavailable: cannot safely run within the $0.01 cost limit.';
  return 'Model test unavailable for this saved model. No model request was sent.';
}
export function modelTestPreviewValue(value: unknown, slot: PMTSlot, id: string): ModelTestPreview {
  if (modelTestRecord(value) && value.transport === 'chatgpt') return nativePersonalPreviewValue(value, slot, id);
  if (!modelTestRecord(value) || value.operation_id !== id || value.slot !== slot
    || value.transport !== 'gemini' || value.funding !== 'google_project' || value.region !== 'global'
    || value.budget_kind !== undefined
    || (value.routine !== undefined && (value.routine !== true || value.one_shot !== false))
    || !['standard', 'pro'].includes(String(value.mode))
    || (value.one_shot !== undefined && typeof value.one_shot !== 'boolean')
    || !['cost_bound_unavailable', 'dispatch_disabled', 'ready', 'one_shot_used'].includes(String(value.status))
    || typeof value.execution_available !== 'boolean'
    || !decimalUsd(value.maximum_reviewed_liability_usd) || !decimalUsd(value.maximum_test_liability_usd)
    || !['model', 'effort', 'selection_revision', 'preference_revision'].every(k => typeof value[k] === 'string' && !!value[k])
    || !['budget_commitment', 'scope_commitment'].every(k => typeof value[k] === 'string' && /^[a-f0-9]{64}$/.test(value[k] as string))
    || !Number.isSafeInteger(value.total_token_bound) || !Number.isSafeInteger(value.output_token_bound)
    || Number(value.output_token_bound) < 1 || Number(value.total_token_bound) < Number(value.output_token_bound)
    || (value.execution_available && (value.status !== 'ready'
      || !modelTestBudgetWithin(value as unknown as GeminiModelTestPreview)))) {
    throw new Error('Model test preview unavailable.');
  }
  return value as unknown as GeminiModelTestPreview;
}
export function modelTestPreviewMatches(preview: ModelTestPreview, inventory: Inventory, slot: PMTSlot, catalog: Catalog | undefined): boolean {
  if (preview.transport === 'chatgpt') return nativePersonalPreviewMatches(preview, inventory, slot, catalog);
  if (preview.transport !== 'gemini' || preview.funding !== 'google_project') return false;
  const id = setupConnectionId(inventory, slot);
  const effective = slot === 'secondary' ? inventory.secondary?.effective_connection_id : inventory.effective_connection_id;
  return !!id && id === effective && inventory.connections.some(c => c.connection_id === id && c.provider === 'gemini' && c.availability === 'available')
    && preview.slot === slot && preview.selection_revision === inventory.revision && !!catalog && catalog.connection_id === id
    && preview.preference_revision === catalog.revision && preview.model === catalog.selected_model_id
    && preview.effort === catalog.selected_thinking_id && preview.mode === (catalog.selected_mode_id ?? 'standard');
}
/** Explicit routine diagnostics use the server-reviewed ordinary inference envelope.
 * Historical preview limits remain unchanged; the client never submits a cap. */
export function modelTestCanExecute(preview: ModelTestPreview): boolean {
  if (preview.execution_available !== true || preview.status !== 'ready' || preview.client_execution_attempted) return false;
  if (preview.transport === 'chatgpt') return nativePersonalBudgetValid(preview);
  return preview.transport === 'gemini' && preview.funding === 'google_project' && modelTestBudgetWithin(preview);
}
export function modelTestConsentBody(preview: ModelTestPreview) {
  if (!modelTestCanExecute(preview)) throw new Error('Model test execution unavailable.');
  const { operation_id, slot, model, effort, mode, transport, funding, region, selection_revision,
    preference_revision, budget_commitment, scope_commitment } = preview;
  return { operation_id, slot, model, effort, mode, transport, funding, region, selection_revision,
    preference_revision, budget_commitment, scope_commitment,
    ...(preview.transport === 'chatgpt' ? { budget_kind: preview.budget_kind } : preview.routine ? {routine: true} : {}),
    ...(preview.one_shot === undefined ? {} : { one_shot: preview.one_shot }), consented: true as const };
}
export function modelTestStatusValue(value: unknown, slot: PMTSlot, id?: string, funding: ModelTestFunding = 'google_project'): ModelTestStatus {
  if (funding === 'personal' || funding === 'sponsored') return nativePersonalStatusValue(value, slot, id ?? '', funding);
  if (!modelTestRecord(value) || value.slot !== slot || value.funding !== undefined || value.budget_kind !== undefined
    || !['dispatch_disabled', 'not_dispatched', 'settled_response_not_verified', 'receipt_conflict', 'response_not_verified', 'model_responded', 'response_not_accepted', 'incomplete', 'unknown_held', 'provider_rejected'].includes(String(value.status))
    || typeof value.physical_receipt_verified !== 'boolean' || typeof value.execution_available !== 'boolean'
    || (value.http_status !== null && (!Number.isInteger(value.http_status) || Number(value.http_status) < 100 || Number(value.http_status) > 599))
    || (value.status === 'provider_rejected' && (value.http_status !== 404 || value.physical_receipt_verified || value.execution_available))
    || (value.status === 'model_responded' && (!value.physical_receipt_verified || value.http_status !== 200))) {
    throw new Error('Original model test status unavailable.');
  }
  return value as unknown as GeminiModelTestStatus;
}

/** Only a proven settled original receipt permits a future explicit new test.
 * HTTP denial observations can still have an unknown hold; never clear those. */
export function modelTestSettled(status: ModelTestStatus): boolean {
  if ('budget_kind' in status) {
    // These two original native states are returned only for a closed claim.
    // They are settlement, never generation success.
    return status.status === 'not_dispatched' || status.status === 'response_not_verified'
      ? status.http_status === null && !status.physical_receipt_verified
      : status.status === 'model_responded' && status.http_status === 200 && status.physical_receipt_verified;
  }
  if (status.status === 'not_dispatched') return status.http_status === null && !status.physical_receipt_verified;
  if (status.status === 'settled_response_not_verified') return !status.physical_receipt_verified;
  return status.physical_receipt_verified === true && status.http_status === 200
    && ['model_responded', 'response_not_accepted', 'incomplete'].includes(status.status);
}

/** A rejected routine operation can retire the browser journal, not the
 * server's historical accounting hold. Never classify it as settlement. */
export function modelTestRejected(status: ModelTestStatus): boolean {
  return !('budget_kind' in status) && status.status === 'provider_rejected'
    && status.http_status === 404 && !status.physical_receipt_verified && !status.execution_available;
}

/** Only original physical receipt evidence can make the entitlement test succeed. */
export function modelTestOutcome(status: ModelTestStatus): { succeeded: boolean; message: string } {
  if (status.status === 'model_responded' && status.http_status === 200 && status.physical_receipt_verified) {
    return { succeeded: true, message: 'Succeeded' };
  }
  if ('budget_kind' in status) {
    const payer = status.funding === 'sponsored' ? 'Sponsored' : 'Personal';
    const message = status.provider_error_code === 'subscription_sharing_usage_limit_exceeded'
      ? status.funding === 'sponsored'
        ? 'ChatGPT reported that the Sponsored account plan or app usage limit has been reached. The original test was rejected; no new model request will be sent.'
        : 'ChatGPT reported that your plan or app usage limit has been reached. Check your ChatGPT usage settings at https://chatgpt.com/settings/usage. The original test was rejected; no new model request will be sent.'
      : status.status === 'not_dispatched' ? 'No model request was sent.'
      : status.status === 'response_not_verified' ? 'The original ' + payer + ' model response could not be verified.'
      : 'The ' + payer + ' model test outcome is unknown. Click Test model to check the original result; no new model request will be sent.';
    return { succeeded: false, message };
  }
  let message: string;
  if (status.status === 'receipt_conflict') message = 'The model test has conflicting receipts. Do not retry.';
  else if (status.http_status === 403) message = 'Gemini denied access to the configured Google Cloud project (403).';
  else if (status.http_status === 404) message = 'The saved Gemini model is not available to the configured Google Cloud project (404).';
  else if (status.http_status === 429) message = 'Gemini rejected the test because of a rate or quota limit (429).';
  else if (status.status === 'unknown_held') message = 'The model test timed out or its outcome is unknown.';
  else if (status.status === 'not_dispatched' || status.status === 'dispatch_disabled') message = 'Model test unavailable: no model request was sent.';
  else if (status.status === 'incomplete') message = 'The model did not finish the test response.';
  else if (status.status === 'response_not_accepted') message = 'The model returned an unexpected test response.';
  else if (status.status === 'settled_response_not_verified') message = 'The model response could not be validated. Try testing again.';
  else message = 'The original model response could not be verified. Do not retry.';
  if (status.status === 'unknown_held') {
    message += ' Click Test model to check the original result; no new model request will be sent.';
  }
  return { succeeded: false, message };
}

/** Approved native Personal allowance is distinct from metered Gemini: null is
 * unverified, not zero, and does not represent an upstream cap. */
export type NativePersonalTestPreview = {
  operation_id: string; slot: PMTSlot; model: string; effort: string; mode: 'standard';
  transport: 'chatgpt'; funding: 'personal' | 'sponsored'; budget_kind: 'native_subscription_allowance';
  region: null; selection_revision: string; preference_revision: string;
  budget_commitment: string; scope_commitment: string;
  maximum_reviewed_liability_usd: null; maximum_test_liability_usd: null;
  total_token_bound: null; output_token_bound: null;
  call_limit: 1; one_shot: false; execution_available: boolean; status: 'ready' | 'approval_required';
  client_execution_attempted?: boolean;
  message: string;
};
const nativePreviewFields = new Set([
  'operation_id', 'slot', 'model', 'effort', 'mode', 'transport', 'funding', 'budget_kind',
  'region', 'selection_revision', 'preference_revision', 'budget_commitment', 'scope_commitment',
  'maximum_reviewed_liability_usd', 'maximum_test_liability_usd', 'total_token_bound',
  'output_token_bound', 'call_limit', 'one_shot', 'execution_available', 'status', 'message',
]);
export function nativePersonalPreviewValue(value: unknown, slot: PMTSlot, id: string): NativePersonalTestPreview {
  if (!modelTestRecord(value) || !id || value.operation_id !== id || value.slot !== slot
    || Object.keys(value).some(k => !nativePreviewFields.has(k))
    || value.transport !== 'chatgpt' || (value.funding !== 'personal' && value.funding !== 'sponsored')
    || value.budget_kind !== 'native_subscription_allowance' || value.mode !== 'standard'
    || value.region !== null || value.one_shot !== false || value.call_limit !== 1
    || !((value.execution_available === true && value.status === 'ready')
      || (value.execution_available === false && value.status === 'approval_required'))
    || !['maximum_reviewed_liability_usd', 'maximum_test_liability_usd', 'total_token_bound', 'output_token_bound'].every(k => value[k] === null)
    || !['model', 'effort', 'selection_revision', 'preference_revision', 'message'].every(k => typeof value[k] === 'string' && !!value[k])
    || !['budget_commitment', 'scope_commitment'].every(k => typeof value[k] === 'string' && /^[a-f0-9]{64}$/.test(value[k] as string))) {
    throw new Error('Personal model test preview unavailable.');
  }
  return value as unknown as NativePersonalTestPreview;
}
export function nativePersonalPreviewMatches(preview: NativePersonalTestPreview, inventory: Inventory, slot: PMTSlot, catalog: Catalog | undefined): boolean {
  const id = setupConnectionId(inventory, slot);
  const effective = slot === 'secondary' ? inventory.secondary?.effective_connection_id : inventory.effective_connection_id;
  return !!id && id === effective && inventory.connections.some(c =>
    c.connection_id === id && c.availability === 'available'
    && (preview.funding === 'personal' ? c.provider === 'chatgpt' && !c.sponsored && connectionMethod(c) === 'account'
      : preview.funding === 'sponsored' && c.provider === 'chatgpt_sponsored'))
    && preview.slot === slot && preview.selection_revision === inventory.revision
    && !!catalog && catalog.connection_id === id && catalogSelectionUsable(catalog)
    && preview.preference_revision === catalog.revision && preview.model === catalog.selected_model_id
    && preview.effort === catalog.selected_thinking_id && (catalog.selected_mode_id ?? 'standard') === 'standard';
}
function nativePersonalBudgetValid(preview: NativePersonalTestPreview): boolean {
  return preview.transport === 'chatgpt' && (preview.funding === 'personal' || preview.funding === 'sponsored')
    && preview.budget_kind === 'native_subscription_allowance' && preview.mode === 'standard'
    && preview.region === null && preview.call_limit === 1 && preview.one_shot === false
    && preview.maximum_reviewed_liability_usd === null && preview.maximum_test_liability_usd === null
    && preview.total_token_bound === null && preview.output_token_bound === null;
}
export type ModelTestFunding = 'personal' | 'sponsored' | 'google_project';
export type ModelTestPreview = GeminiModelTestPreview | NativePersonalTestPreview;
export type ModelTestStatus = GeminiModelTestStatus | NativePersonalTestStatus;
/** Only the selected/effective saved provider can match a diagnostic receipt. */
export function modelTestFunding(inventory: Inventory, slot: PMTSlot): ModelTestFunding | null {
  const id = setupConnectionId(inventory, slot);
  const effective = slot === 'secondary' ? inventory.secondary?.effective_connection_id : inventory.effective_connection_id;
  if (!id || id !== effective) return null;
  const connection = inventory.connections.find(c => c.connection_id === id && c.availability === 'available');
  if (connection?.provider === 'gemini') return 'google_project';
  if (connection?.provider === 'chatgpt_sponsored') return 'sponsored';
  return connection?.provider === 'chatgpt' && !connection.sponsored && connectionMethod(connection) === 'account' ? 'personal' : null;
}
export type NativePersonalTestStatus = {
  operation_id: string; slot: PMTSlot; funding: 'personal' | 'sponsored'; budget_kind: 'native_subscription_allowance';
  status: 'unknown' | 'not_dispatched' | 'response_not_verified' | 'model_responded';
  http_status: null | 200; physical_receipt_verified: boolean;
  provider_error_code?: 'subscription_sharing_usage_limit_exceeded';
};
export function nativePersonalStatusValue(value: unknown, slot: PMTSlot, id: string, funding: 'personal' | 'sponsored' = 'personal'): NativePersonalTestStatus {
  if (!modelTestRecord(value) || !id || value.operation_id !== id || value.slot !== slot
    || Object.keys(value).length !== (value.provider_error_code === undefined ? 7 : 8)
    || Object.keys(value).some(k => !['operation_id', 'slot', 'funding', 'budget_kind', 'status', 'http_status', 'physical_receipt_verified', 'provider_error_code'].includes(k))
    || (value.provider_error_code !== undefined && (value.status !== 'unknown'
      || value.provider_error_code !== 'subscription_sharing_usage_limit_exceeded'))
    || value.funding !== funding
    || value.budget_kind !== 'native_subscription_allowance'
    || !['unknown', 'not_dispatched', 'response_not_verified', 'model_responded'].includes(String(value.status))
    || (value.status === 'model_responded'
      ? value.http_status !== 200 || value.physical_receipt_verified !== true
      : value.http_status !== null || value.physical_receipt_verified !== false)) {
    throw new Error('Original Personal model test status unavailable.');
  }
  return value as unknown as NativePersonalTestStatus;
}

/** Render only locally reviewed sign-in outcomes, never raw provider messages. */
export function personalAuthorizationMessage(status: unknown, diagnosticCode?: unknown): string {
  if (diagnosticCode === 'organization_policy_denied') return 'Your ChatGPT organization does not allow this app to use its plan. Check External access at the organization and workspace levels.';
  if (diagnosticCode === 'existing_grant') return 'ChatGPT returned an existing account authorization instead of a separate new grant. Your saved account was not changed.';
  if (diagnosticCode === 'credential_state_changed') return 'SIGMA could not confirm the saved credentials were unchanged during sign-in. Reopen the dialog before trying again.';
  if (diagnosticCode === 'code_exchange_failed') return 'OpenAI did not complete the sign-in code exchange. Your saved connection was retained. Try connecting again.';
  if (diagnosticCode === 'token_validation_failed') return 'SIGMA could not verify the ChatGPT authorization returned by OpenAI. Your saved connection was retained.';
  if (diagnosticCode === 'callback_invalid') return 'SIGMA could not validate the ChatGPT sign-in callback. Your saved connection was retained.';
  if (status === 'plan_not_permitted') return 'ChatGPT sign-in completed, but permission to use the selected ChatGPT plan was not granted.';
  if (status === 'declined') return 'ChatGPT sign-in was declined. Your saved connection was retained.';
  if (status === 'cancelled' || status === 'expired') return 'ChatGPT sign-in expired or was cancelled. Connect again when ready.';
  if (status === 'timeout') return 'SIGMA could not confirm the ChatGPT sign-in status. Cancel the pending sign-in before trying again.';
  return 'ChatGPT account authorization could not be verified. Your saved connection was retained.';
}
