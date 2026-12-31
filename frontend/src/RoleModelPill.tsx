import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { ProviderUiTransport } from './ProviderUi';
import { compatibleEffort, eligibleModels, providerLabels, modeCompatible, modeForSave, modeLabel,
  type Catalog, type Inventory, type Model, type PMTSlot } from './provider-ui-contract';
import { nextHigherCostModel, nextHigherThinking } from './model-cycle';
import { shortModelPillModel, pillWidthCandidates } from './model-pill-label';

export function RoleModelPill({ slot, rightmost, inventory, transport, runMutation, onOpen, disabled, stale,
  sponsorAllowance, onTrigger }: {
  slot: PMTSlot; rightmost: boolean; inventory: Inventory; transport: ProviderUiTransport;
  runMutation: (action: (signal: AbortSignal) => Promise<unknown>) => Promise<void>;
  onOpen: (slot: PMTSlot, element: HTMLButtonElement) => void; disabled: boolean; stale: boolean;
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
  const [rotation, setRotation] = useState<{part: 'model' | 'thinking'; from: string; to: string; serial: number} | null>(null);
  const rotationSerial = useRef(0);
  const [error, setError] = useState('');
  const surface = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    // Preserve the last confirmed model/Thinking display on routine refresh.
    // A disconnect or changed effective connection still clears stale data.
    setCatalog(previous => available && previous?.connection_id === effectiveId && catalogKeyRevision === keyRevision ? previous : null);
    setError('');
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
  // Cycle only options supported by the selected connection and saved mode.
  const next = usable && current ? nextHigherCostModel(eligibleModels(current).filter(choice => current.prefer_pro !== undefined || modeCompatible(choice, current.selected_mode_id)), model?.id ?? null) : null;
  const nextEffort = next ? compatibleEffort(next, current?.selected_thinking_id ?? null) : null;
  const nextThinking = usable && model ? nextHigherThinking(model.efforts, current?.selected_thinking_id ?? null) : null;
  const provider = connection ? providerLabels[connection.provider] : 'No provider';
  const mode = current?.selected_mode_id;
  const modelText = usable ? shortModelPillModel(model!) : '';
  const thinkingText = usable ? effort!.label + (mode === 'pro' ? ' · Pro' : '') : '';
  const line = available && !current && !error
    ? 'Checking models…' : 'Model unavailable';
  const widthCandidates = current ? pillWidthCandidates(eligibleModels(current), mode === 'pro' || current.prefer_pro === true) : [];
  // A role pill's intrinsic width remains fixed across every eligible model.
  // The Google sign-in pill follows the rightmost role pill's measured width.
  useLayoutEffect(() => {
    const element = surface.current;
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
    + '.';
  async function save(choice: Model, requestedThinking?: string) {
    if (!current || !effectiveId || !usable || busy || disabled || stale) return;
    const thinking = requestedThinking ?? compatibleEffort(choice, current.selected_thinking_id);
    if (!thinking || !choice.efforts.some(item => item.id === thinking) || (current.prefer_pro === undefined && !modeCompatible(choice, current.selected_mode_id))) return;
    setBusy(true); setError('');
    const part = requestedThinking === undefined ? 'model' : 'thinking';
    const from = part === 'model' ? modelText : thinkingText;
    try {
      await runMutation(async signal => {
        await transport.saveModel(effectiveId, current.revision, choice.id, thinking, signal, slot, inventory.revision, current.prefer_pro === undefined ? modeForSave(choice, current.selected_mode_id) : undefined, current.prefer_pro);
        await transport.inventory(signal);
      });
      // Always re-read the saved catalog after the server confirms the change.
      const controller = new AbortController();
      const updated = await transport.catalog(effectiveId, controller.signal, slot);
      if (updated.connection_id === effectiveId) {
        const savedModel = updated.models.find(item => item.id === updated.selected_model_id);
        const savedEffort = savedModel?.efforts.find(item => item.id === updated.selected_thinking_id);
        const to = part === 'model' && savedModel ? shortModelPillModel(savedModel)
          : part === 'thinking' && savedEffort ? savedEffort.label + (updated.selected_mode_id === 'pro' ? ' · Pro' : '') : '';
        if (to && to !== from) setRotation({part, from, to, serial: ++rotationSerial.current});
        setCatalog(updated);
      }
    } catch {
      setError('Model change could not be confirmed. Open settings to retry.');
      setCatalog(null);
    } finally { setBusy(false); }
  }
  const blocked = disabled || stale || busy;
  function rotatingLabel(part: 'model' | 'thinking', value: string) {
    const active = rotation?.part === part && rotation.to === value ? rotation : null;
    return <span className="provider-role-pill-label" data-previous={active?.from}
      data-part={part} onAnimationEnd={() => {
        if (active) setRotation(previous => previous?.serial === active.serial ? null : previous);
      }}><span key={active?.serial ?? 'static'}>{value}</span></span>;
  }
  return <div className="provider-role-pill">
    <div ref={surface} className="provider-role-pill-surface" role="group" aria-label={tooltip}
      aria-disabled={blocked}>
      <span className="provider-role-pill-top">
        <button type="button" ref={onTrigger} className="provider-role-pill-hit provider-role-pill-settings"
          aria-haspopup="dialog" aria-label={'Open ' + role + ' model provider'}
          data-tooltip={tooltip + ' Open model provider.'} disabled={blocked}
          onClick={event => onOpen(slot, event.currentTarget)}/>
        <span className={`connection-dot connection-${usable ? 'connected' : 'disconnected'}`} aria-hidden="true"/>
        <span>{provider}</span>
      </span>
      <span className="provider-role-pill-bottom" aria-live="polite">
        {usable ? <>
          {rotatingLabel('model', modelText)}{' · '}{rotatingLabel('thinking', thinkingText)}
          {next && <span aria-hidden="true" className="provider-role-pill-cycle"> ↻</span>}
          <span className="provider-role-pill-cycle-targets">
            <button type="button" className="provider-role-pill-hit provider-role-pill-model"
              aria-label={'Cycle ' + role + ' model'} data-width-label={modelText}
              data-tooltip={next && nextEffort ? 'Click to rotate to a higher model' : 'No other model'}
              disabled={blocked || !next || !nextEffort}
              onClick={() => { if (next && nextEffort) void save(next); }}/>
            <button type="button" className="provider-role-pill-hit provider-role-pill-thinking"
              aria-label={'Cycle ' + role + ' thinking'}
              data-tooltip={nextThinking ? 'Click to rotate to higher thinking' : 'No other level'}
              disabled={blocked || !nextThinking}
              onClick={() => { if (model && nextThinking) void save(model, nextThinking.id); }}/>
          </span>
        </> : line}
      </span>
      <span className="provider-role-pill-width-reserve" aria-hidden="true">
        {widthCandidates.map((candidate, index) =>
          <span key={index}>{candidate}{next ? ' ↻' : ''}</span>)}
      </span>
    </div>
    {error && <span className="provider-role-pill-error" role="alert">{error}</span>}
  </div>;
}
