import { useEffect, useRef, useState } from 'react';
import type { ProviderUiTransport } from './ProviderUi';
import { compatibleEffort, eligibleModels, isHigherCost, providerLabels, modeCompatible, modeForSave, modeLabel,
  type Catalog, type Inventory, type Model, type PMTSlot } from './provider-ui-contract';

const costTier = (model: Model) => /^[$]{1,3}$/.test(model.relative_cost ?? '')
  ? (model.relative_cost?.length ?? 0) : Number.POSITIVE_INFINITY;

export function RoleModelPill({ slot, inventory, transport, runMutation, onOpen, disabled, stale,
  sponsorAllowance, onTrigger }: {
  slot: PMTSlot; inventory: Inventory; transport: ProviderUiTransport;
  runMutation: (action: (signal: AbortSignal) => Promise<unknown>) => Promise<void>;
  onOpen: (slot: PMTSlot) => void; disabled: boolean; stale: boolean;
  sponsorAllowance?: string; onTrigger?: (element: HTMLElement | null) => void;
}) {
  const role = slot === 'primary' ? 'Primary' : 'Secondary';
  const savedId = slot === 'primary' ? inventory.requested_connection_id
    : inventory.secondary?.requested_connection_id ?? null;
  const effectiveId = slot === 'primary' ? inventory.effective_connection_id
    : inventory.secondary?.effective_connection_id ?? null;
  const connection = inventory.connections.find(c => c.connection_id === (savedId ?? effectiveId));
  const available = !stale && inventory.mode !== 'browse' && inventory.model_selection_enabled !== false
    && !!effectiveId && !!connection && connection.connection_id === effectiveId
    && connection.availability === 'available';
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [pending, setPending] = useState<Model | null>(null);
  const trigger = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    setCatalog(null); setError(''); setPending(null);
    if (available && effectiveId) {
      void transport.catalog(effectiveId, controller.signal, slot).then(result => {
        if (!controller.signal.aborted && result.connection_id === effectiveId) setCatalog(result);
      }).catch(() => {
        if (!controller.signal.aborted) setError('Model catalog unavailable; reconnect or retry.');
      });
    }
    return () => controller.abort();
  }, [available, effectiveId, inventory.revision, slot, transport]);
  const current = catalog?.connection_id === effectiveId ? catalog : null;
  const model = current?.models.find(item => item.id === current.selected_model_id);
  const effort = model?.efforts.find(item => item.id === current?.selected_thinking_id);
  const usable = available && model?.availability === 'available' && !!effort && modeCompatible(model, current?.selected_mode_id);
  const choices = current ? eligibleModels(current).filter(choice => modeCompatible(choice, current.selected_mode_id)).sort((a, b) =>
    costTier(a) - costTier(b) || a.label.localeCompare(b.label)) : [];
  const index = choices.findIndex(choice => choice.id === model?.id);
  const next = usable && choices.length > 1 ? choices[(index - 1 + choices.length) % choices.length] : null;
  const nextEffort = next ? compatibleEffort(next, current?.selected_thinking_id ?? null) : null;
  const provider = connection ? providerLabels[connection.provider] : 'No provider';
  const line = usable ? model!.label + ' · ' + effort!.label + (current?.selected_mode_id === 'pro' ? ' · Pro' : '') : available && !current && !error
    ? 'Checking models…' : 'Model unavailable';
  const allowance = connection?.provider === 'chatgpt_sponsored' && sponsorAllowance
    && sponsorAllowance !== 'Allowance unavailable' ? '; Allowance: ' + sponsorAllowance : '';
  const tooltip = role + ' · ' + provider + '; ' + (usable
    ? 'Model: ' + model!.label + '; Thinking: ' + effort!.label + (modeLabel(model, current?.selected_mode_id) ? '; Mode: ' + modeLabel(model, current?.selected_mode_id) : '')
    : 'No verified Model/Thinking; open configuration')
    + (connection?.project_id ? '; Project: ' + connection.project_id : '')
    + allowance + (error ? '; ' + error : '')
    + '. Select the upper line for settings; select the lower line to rotate the model.';
  async function save(choice: Model) {
    if (!current || !effectiveId || !usable || busy || disabled || stale) return;
    const thinking = compatibleEffort(choice, current.selected_thinking_id);
    if (!thinking || !choice.efforts.some(item => item.id === thinking) || !modeCompatible(choice, current.selected_mode_id)) return;
    if (isHigherCost(model, choice) && pending !== choice) { setPending(choice); return; }
    setPending(null); setBusy(true); setError('');
    try {
      await runMutation(async signal => {
        await transport.saveModel(effectiveId, current.revision, choice.id, thinking, signal, slot, inventory.revision, modeForSave(choice, current.selected_mode_id));
        await transport.inventory(signal);
      });
      // Always re-read the saved catalog after the server confirms the change.
      const controller = new AbortController();
      const updated = await transport.catalog(effectiveId, controller.signal, slot);
      if (updated.connection_id === effectiveId) setCatalog(updated);
    } catch {
      setError('Model change could not be confirmed. Open settings to retry.');
      setCatalog(null);
    } finally { setBusy(false); }
  }
  const cycle = () => { if (next && nextEffort) void save(next); else onOpen(slot); };
  return <div className="provider-role-pill">
    <details><summary ref={element => { trigger.current = element; onTrigger?.(element); }}
      role="combobox" aria-haspopup="dialog" aria-label={tooltip}
      aria-disabled={disabled || stale || busy} data-tooltip={tooltip}
      onClick={event => {
        event.preventDefault();
        if (disabled || stale || busy) return;
        const rect = event.currentTarget.getBoundingClientRect();
        if (event.detail !== 0 && event.clientY >= rect.top + rect.height / 2) cycle();
        else onOpen(slot);
      }}
      onKeyDown={event => {
        if (event.key === 'ArrowDown') { event.preventDefault(); if (!disabled && !stale && !busy) cycle(); }
      }}>
      <span className="provider-role-pill-top">
        <span className={`connection-dot connection-${usable ? 'connected' : 'disconnected'}`} aria-hidden="true"/>
        <span>{role} · {provider}</span>
      </span>
      <span className="provider-role-pill-bottom" aria-live="polite">{line}
        {next && <span aria-hidden="true" className="provider-role-pill-cycle"> ↻</span>}
      </span>
    </summary></details>
    {pending && <div className="project-model-confirm-popover provider-role-pill-confirm" role="group" aria-label="Confirm higher model cost">
      <p>Switch {role} to {pending.label} at the higher API cost tier ({pending.relative_cost} vs. {model?.relative_cost ?? 'unknown'})?</p>
      <div className="project-model-confirm-actions">
        <button type="button" onClick={() => void save(pending)}>Confirm</button>
        <button type="button" onClick={() => { setPending(null); trigger.current?.focus(); }}>Cancel</button>
      </div>
    </div>}
    {error && <span className="provider-role-pill-error" role="alert">{error}</span>}
  </div>;
}
