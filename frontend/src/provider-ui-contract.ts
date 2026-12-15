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
export type ProviderKind = 'chatgpt' | 'chatgpt_sponsored' | 'gemini';
export type Connection = {
  connection_id: string; provider: ProviderKind; account_label?: string; project_id?: string; sponsored?: boolean;
  availability: 'available' | 'unavailable' | 'temporarily_throttled';
};
export type Inventory = {
  provider_ui_version?: 1; revision: string; mode: 'auto' | 'explicit' | 'browse';
  explicit_selection?: true; model_selection_enabled?: boolean; personal_staging_available?: boolean;
  requested_connection_id: string | null; effective_connection_id: string | null;
  unavailable_reason?: string; connections: Connection[]; secondary?: SecondarySelection;
};
export const explicitProviderKinds = ['chatgpt_sponsored', 'chatgpt', 'gemini'] as const;
export const providerKinds = ['chatgpt_sponsored', 'chatgpt', 'gemini', 'claude'] as const;
export const providerLabels = { chatgpt: 'ChatGPT', chatgpt_sponsored: 'ChatGPT Sponsored', gemini: 'Gemini', claude: 'Claude' } as const;
export function effectiveConnection(inventory: Inventory): Connection | undefined {
  // The server is the only authority for effective selection. Do not resolve
  // auto precedence here, and never turn unavailable explicit into auto.
  if (inventory.mode === 'browse' || inventory.model_selection_enabled === false) return undefined;
  if ((inventory.mode === 'explicit' || inventory.explicit_selection) && inventory.requested_connection_id !== inventory.effective_connection_id) return undefined;
  return inventory.connections.find(c => c.connection_id === inventory.effective_connection_id && c.availability === 'available');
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
  availability: 'available' | 'advertised' | 'unavailable' | 'temporarily_throttled';
};
export type Catalog = {
  connection_id: string; revision: string; models: Model[];
  selected_model_id: string | null; selected_thinking_id: string | null; selected_mode_id?: ReasoningMode;
};
export function eligibleModels(catalog: Catalog): Model[] {
  return catalog.models.filter(m => m.availability === 'available' && m.efforts.length > 0);
}
export function compatibleEffort(model: Model, current: string | null): string | null {
  return model.efforts.find(e => e.id === current)?.id ?? model.efforts[0]?.id ?? null;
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
