import { getHoverText } from './sessionHoverText';
import { useRef, useState, useEffect, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import DialogDismissButton from './DialogDismissButton';
import SigmaSelect from './SigmaSelect';
import './session-settings.css';

export type SupervisorMode = 'none' | 'light' | 'medium' | 'heavy';
export type SessionSettings = {
  name: string;
  supervisor_mode: SupervisorMode;
  supervisor_steering_policy_version?: 'steering-v2';
  unlimited_turns: boolean;
  brainstorm_mode: boolean;
  turn_limit: number;
};

export function defaultSessionSettings(limits?: { research_rounds: number; turns_per_round: number } | null): SessionSettings {
  return {
    name: '',
    supervisor_mode: 'none',
    unlimited_turns: false,
    brainstorm_mode: false,
    turn_limit: limits ? limits.research_rounds * limits.turns_per_round : 20,
  };
}

/** Shared native modal shell: the browser supplies the backdrop and focus trap. */
export function SettingsDialogShell({ title, titleId, onClose, children, className = '' }: {
  title: string; titleId: string; onClose: () => void; children: ReactNode; className?: string;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    const opener = document.activeElement;
    element.showModal();
    return () => {
      if (element.open) element.close();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, []);
  return createPortal(<dialog ref={dialog} className={`project-settings-dialog session-settings-dialog ${className}`}
    aria-labelledby={titleId} onCancel={event => { event.preventDefault(); onClose(); }}>
    <form onSubmit={event => event.preventDefault()}>
      <header className="settings-header session-settings-header">
        <h2 id={titleId}>{title}</h2>
        <DialogDismissButton label={`Close ${title}`} onClick={onClose}/>
      </header>
      <div className="session-settings-body">{children}</div>
    </form>
  </dialog>, document.body);
}

/** Save valid edits as they are made; the X also flushes the last pending change. */
export default function SessionSettingsDialog({ settings, mode, onClose, onApply }: {
  settings: SessionSettings;
  mode: 'start' | 'edit';
  onClose: (next: SessionSettings) => void;
  onApply: (next: SessionSettings) => void | Promise<void>;
}) {
  const [draft, setDraft] = useState<SessionSettings>({ ...settings });
  const [turns, setTurns] = useState(String(settings.turn_limit));
  const lastSubmitted = useRef(JSON.stringify({ ...settings, name: settings.name.trim() }));
  const onApplyRef = useRef(onApply);
  onApplyRef.current = onApply;
  const closing = useRef(false);
  const latest = useRef(draft);
  latest.current = draft;

  useEffect(() => {
    const next = { ...draft, name: draft.name.trim() };
    const serialized = JSON.stringify(next);
    if (serialized === lastSubmitted.current) return;
    const timer = window.setTimeout(() => {
      lastSubmitted.current = serialized;
      if (!closing.current) void onApplyRef.current(next);
    }, mode === 'edit' ? 500 : 150);
    return () => window.clearTimeout(timer);
  }, [draft, mode]);

  const close = () => {
    if (closing.current) return;
    closing.current = true;
    const next = { ...latest.current, name: latest.current.name.trim() };
    const serialized = JSON.stringify(next);
    // The parent owns the pending save after dismissal, including retries.
    // Flush only the final unsent edit; never wait for the network here.
    if (serialized !== lastSubmitted.current) {
      lastSubmitted.current = serialized;
      void onApplyRef.current(next);
    }
    onClose(next);
  };
  const minAllowedTurns = 1;
  const updateTurns = (value: string) => {
    setTurns(value);
    const parsed = Number(value);
    if (value.trim() && Number.isInteger(parsed) && parsed >= minAllowedTurns && parsed <= 1200)
      setDraft(current => ({ ...current, turn_limit: parsed }));
  };
  // Session pages hide the underlying Project panes. Mount the modal in the
  // document top layer, not inside a display:none Session pane.
  return <SettingsDialogShell title="Session Settings" titleId="session-settings-title" onClose={close}>
        <label className="session-settings-field" htmlFor="session-settings-name">
          <span>Session name (optional)</span>
          <input id="session-settings-name" type="text" maxLength={200} value={draft.name}
            onChange={event => setDraft(current => ({ ...current, name: event.target.value }))}/>
        </label>
        <div className="session-settings-turn-row">
          <label className="session-settings-field session-settings-turn-limit" htmlFor="session-settings-turns">
            <span tabIndex={0} data-tooltip={getHoverText('turnLimit')}>Turns</span>
            <input id="session-settings-turns" data-tooltip={getHoverText('turnLimit')} type="number" min={minAllowedTurns} max={1200} step={1}
              disabled={draft.unlimited_turns} value={turns}
              onChange={event => updateTurns(event.target.value)}
              onBlur={() => setTurns(String(draft.turn_limit))}/>
          </label>
          <label className="session-settings-check session-settings-unlimited" data-tooltip={getHoverText('unlimitedTurns')}>
            <input type="checkbox" data-tooltip={getHoverText('unlimitedTurns')} checked={draft.unlimited_turns}
              onChange={event => setDraft(current => ({ ...current, unlimited_turns: event.target.checked }))}/>
            Unlimited
          </label>
        </div>
        <div className="session-settings-field session-settings-supervisor">
          <label htmlFor="session-settings-supervisor" tabIndex={0} data-tooltip={getHoverText('steeringLevel')}>Supervisor steering level</label>
          <SigmaSelect id="session-settings-supervisor" ariaLabel="Supervisor steering level"
            value={draft.supervisor_mode}
            options={[{ value: 'none', label: 'None' }, { value: 'light', label: 'Light' }, { value: 'medium', label: 'Medium' }, { value: 'heavy', label: 'Heavy' }]}
            onChange={value => setDraft(current => ({ ...current, supervisor_mode: value as SupervisorMode }))}/>
          <small className="session-settings-supervisor-help">None observes. Light gently prompts clarity. Medium offers earlier, evidence-qualified nudges; Heavy actively examines progress.</small>
        </div>
        <label className="session-settings-check session-settings-brainstorm">
          <span data-tooltip={getHoverText('brainstormMode')}><input type="checkbox" data-tooltip={getHoverText('brainstormMode')} checked={draft.brainstorm_mode}
            onChange={event => setDraft(current => ({ ...current, brainstorm_mode: event.target.checked }))}/>
            Brainstorm mode</span>
          <small>Two investigators instead of an investigator/skeptic pair.</small>
        </label>
  </SettingsDialogShell>;
}
