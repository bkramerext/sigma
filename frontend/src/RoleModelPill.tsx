import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { ProviderUiTransport } from './ProviderUi';
import { compatibleEffort, eligibleModels, isHigherCost, providerLabels, modeCompatible, modeForSave, modeLabel,
  type Catalog, type Inventory, type Model, type PMTSlot } from './provider-ui-contract';
import { nextLowerCostModel } from './model-cycle';
import { shortModelPillLine, pillWidthCandidates } from './model-pill-label';

export function RoleModelPill({ slot, rightmost, inventory, transport, runMutation, onOpen, disabled, stale,
  sponsorAllowance, onTrigger }: {
  slot: PMTSlot; rightmost: boolean; inventory: Inventory; transport: ProviderUiTransport;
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
  const keyRevision = connection?.connection_method === 'api_key' ? inventory.api_key_revision : undefined;
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [catalogKeyRevision, setCatalogKeyRevision] = useState<string | null | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [pending, setPending] = useState<Model | null>(null);
  const trigger = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    // Preserve the last confirmed model/Thinking display on routine refresh.
    // A disconnect or changed effective connection still clears stale data.
    setCatalog(previous => available && previous?.connection_id === effectiveId && catalogKeyRevision === keyRevision ? previous : null);
    setError(''); setPending(null);
    if (available && effectiveId) {
      void transport.catalog(effectiveId, controller.signal, slot).then(result => {
        if (!controller.signal.aborted && result.connection_id === effectiveId) { setCatalog(result); setCatalogKeyRevision(keyRevision); }
      }).catch(() => {
        if (!controller.signal.aborted) setError('Model catalog unavailable; reconnect or retry.');
      });
    }
    return () => controller.abort();
  }, [available, effectiveId, inventory.revision, keyRevision, slot, transport]);
  const current = catalog?.connection_id === effectiveId && catalogKeyRevision === keyRevision ? catalog : null;
  const model = current?.models.find(item => item.id === current.selected_model_id);
  const effort = model?.efforts.find(item => item.id === current?.selected_thinking_id);
  const usable = available && !error && model?.availability === 'available' && !!effort && modeCompatible(model, current?.selected_mode_id);
  // Move down in cost; only the lowest-to-highest wrap needs confirmation.
  const next = usable && current ? nextLowerCostModel(eligibleModels(current).filter(choice => modeCompatible(choice, current.selected_mode_id)), model?.id ?? null) : null;
  const nextEffort = next ? compatibleEffort(next, current?.selected_thinking_id ?? null) : null;
  const provider = connection ? providerLabels[connection.provider] : 'No provider';
  const mode = current?.selected_mode_id;
  const line = usable ? shortModelPillLine(model!, effort!.label, mode) : available && !current && !error
    ? 'Checking models…' : 'Model unavailable';
  const widthCandidates = current ? pillWidthCandidates(eligibleModels(current), mode === 'pro') : [];
  // A role pill's intrinsic width remains fixed across every eligible model.
  // The Google sign-in pill follows the rightmost role pill's measured width.
  useLayoutEffect(() => {
    const element = trigger.current;
    const column = element?.closest<HTMLElement>('.sigma-header-account-column');
    if (!element || !column || !rightmost) return;
    const sync = () => column.style.setProperty(
      '--sigma-right-role-pill-width', Math.ceil(element.getBoundingClientRect().width) + 'px');
    const observer = new ResizeObserver(sync);
    observer.observe(element);
    sync();
    return () => {
      observer.disconnect();
      column.style.removeProperty('--sigma-right-role-pill-width');
    };
  }, [rightmost]);
  const allowance = connection?.provider === 'chatgpt_sponsored' && sponsorAllowance
    && sponsorAllowance !== 'Allowance unavailable' ? '; Allowance: ' + sponsorAllowance : '';
  const tooltip = role + ' · ' + provider + '; ' + (usable
    ? 'Model: ' + model!.label + '; Thinking: ' + effort!.label + (modeLabel(model, mode) ? '; Mode: ' + modeLabel(model, mode) : '')
    : 'No verified Model/Thinking; open configuration')
    + (connection?.project_id ? '; Project: ' + connection.project_id : '')
    + allowance + (error ? '; ' + error : '')
    + '. Select the upper line for settings; select the lower line to cycle from higher to lower cost (wrapping to the top requires confirmation).';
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
        <span>{provider}</span>
      </span>
      <span className="provider-role-pill-bottom" aria-live="polite">{line}
        {next && <span aria-hidden="true" className="provider-role-pill-cycle"> ↻</span>}
      </span>
      <span className="provider-role-pill-width-reserve" aria-hidden="true">
        {widthCandidates.map((candidate, index) =>
          <span key={index}>{candidate}{next ? ' ↻' : ''}</span>)}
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
