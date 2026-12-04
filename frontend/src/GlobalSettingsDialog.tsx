import { createElement, useCallback, useEffect, useRef, useState, type ReactNode, type InputHTMLAttributes } from 'react';
import DialogDismissButton from './DialogDismissButton';
import ProjectTypesDialog, { type ProjectTypeRecord, type ProjectTypesSaveState } from './ProjectTypesDialog';
import RenderedMarkdown from './RenderedMarkdown';
import UserScratchpad, { type ScratchpadEntry } from './UserScratchpad';
import SigmaSelect from './SigmaSelect';
import { modelDisplayLabel } from './model-display';
import './global-settings.css';

type Tab = 'types' | 'model' | 'limits' | 'preferences' | 'ethos' | 'scratchpad';
type ModelOption = { id: string; label: string; efforts: string[]; relative_cost: string; availability?: string };
const effortTitles: Record<string, string> = { low: 'Low', medium: 'Medium', high: 'High', xhigh: 'Extra High' };
type DurationUnit = 'minutes' | 'hours' | 'days' | 'unlimited';
const unitMinutes: Record<Exclude<DurationUnit, 'unlimited'>, number> = { minutes: 1, hours: 60, days: 1440 };
type LimitSettings = {
  session_duration_minutes: number | null;
  output_tokens_per_call: number;
  maximum_estimated_cost_usd: number | null;
  maximum_input_tokens_per_session: number | null;
  max_concurrent_sessions: number;
};
type ResearchConfig = {
  limits: LimitSettings;
  default_turn_limit: number;
  ai_model: string;
  reasoning_effort: string;
  show_advanced_outcome_details: boolean;
};
type EthosConfig = { markdown: string; is_override: boolean; version: string; sha256: string };
type Preference = { allow_unattended_background_execution: boolean; expand_one_project_section_at_a_time: boolean; progress_email: boolean; short_login_idle: boolean };
const tabs: { id: Tab; title: string }[] = [
  { id: 'types', title: 'Project Types' },
  { id: 'model', title: 'Model' },
  { id: 'limits', title: 'Limits' },
  { id: 'preferences', title: 'Preferences' },
  { id: 'ethos', title: 'Research Ethos' },
  { id: 'scratchpad', title: 'Scratchpad' },
];
const headers = { 'Content-Type': 'application/json', 'X-Sigma-Error-Handled': 'true' };
const settingsTabStorageKey = 'sigma-settings-current-tab';
function initialSettingsTab(): Tab {
  try {
    const saved = window.sessionStorage.getItem(settingsTabStorageKey);
    const matching = tabs.find(item => item.id === saved);
    return matching?.id ?? 'types';
  } catch {
    return 'types';
  }
}

async function readJson(url: string, signal?: AbortSignal): Promise<any> {
  // One stalled endpoint must never leave unrelated Settings tabs spinning.
  const controller = new AbortController();
  let timedOut = false;
  const abort = () => controller.abort();
  if (signal?.aborted) controller.abort();
  signal?.addEventListener('abort', abort, { once: true });
  const timeout = window.setTimeout(() => { timedOut = true; controller.abort(); }, 8000);
  try {
    const response = await fetch(url, {
      cache: 'no-store', signal: controller.signal,
      headers: { 'X-Sigma-Error-Handled': 'true' },
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail ?? result.error ?? 'Settings could not be loaded');
    return result;
  } catch (cause) {
    if (timedOut) throw new Error('Settings request timed out.');
    throw cause;
  } finally {
    window.clearTimeout(timeout);
    signal?.removeEventListener('abort', abort);
  }
}
async function putJson(url: string, payload: unknown): Promise<any> {
  const response = await fetch(url, { method: 'PUT', headers, body: JSON.stringify(payload) });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail ?? result.error ?? 'Settings could not be saved');
  return result;
}
const textValue = (value: number | null | undefined) => value == null ? '' : String(value);

// An input's in-progress text is never part of the settings payload. A
// complete, valid value commits on blur/Enter; a bad edit simply disappears.
// Optional ceilings explicitly use an empty value to mean Unlimited.
type QuietNumberProps = Omit<InputHTMLAttributes<HTMLInputElement>, 'type' | 'value' | 'onChange' | 'onBlur'> & {
  value: number | null;
  onCommit: (value: number | null) => void;
  allowUnlimited?: boolean;
};
function QuietNumberInput({ value, onCommit, allowUnlimited = false, ...props }: QuietNumberProps) {
  const [draft, setDraft] = useState<{ text: string; badInput: boolean } | null>(null);
  return <input {...props} type="number" value={draft?.text ?? textValue(value)}
    onChange={event => setDraft({
      text: event.currentTarget.value,
      badInput: event.currentTarget.validity.badInput,
    })}
    onBlur={event => {
      const input = event.currentTarget;
      // Some browsers expose malformed number text as an empty string. Do
      // not mistake that for an explicit request to remove a safety ceiling.
      if (draft !== null && !draft.badInput && !input.validity.badInput) {
        if (draft.text === '' && allowUnlimited) onCommit(null);
        else if (draft.text !== '' && input.validity.valid && Number.isFinite(Number(draft.text))) onCommit(Number(draft.text));
      }
      setDraft(null);
    }}
    onKeyDown={event => {
      if (event.key === 'Enter') { event.preventDefault(); event.currentTarget.blur(); }
    }}/>;
}

/** Render persisted project-type icon definitions exactly as New Project does. */
function ProjectTypeIcon({ item }: { item: ProjectTypeRecord }) {
  if (item.icon.kind === 'data' && item.icon.data_uri) {
    return <img className="research-type-icon research-type-icon-custom" src={item.icon.data_uri} alt=""/>;
  }
  if (item.icon.kind !== 'builtin' || !Array.isArray(item.icon.elements)) return null;
  type IconNode = NonNullable<ProjectTypeRecord['icon']['elements']>[number];
  const render = (node: IconNode, key: string): ReactNode => {
    if (!['path', 'circle', 'ellipse', 'text', 'g'].includes(node.tag)) return null;
    const content = node.text ?? node.children?.map((child, index) => render(child, key + '-' + index));
    return createElement(node.tag, { key, ...(node.attrs ?? {}) }, content);
  };
  return <svg className="research-type-icon" viewBox={item.icon.view_box ?? '0 0 24 24'}
    aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.6"
    strokeLinecap="round" strokeLinejoin="round">
    {item.icon.elements.map((node, index) => render(node, item.id + '-' + index))}
  </svg>;
}

export default function GlobalSettingsDialog({ onClose }: { onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [tab, setTab] = useState<Tab>(initialSettingsTab);
  const [config, setConfig] = useState<ResearchConfig | null>(null);
  const [models, setModels] = useState<ModelOption[]>([]);
  const [modelsUnavailable, setModelsUnavailable] = useState(false);
  const [durationUnit, setDurationUnit] = useState<DurationUnit>('minutes');
  const [prefs, setPrefs] = useState<Preference>({
    allow_unattended_background_execution: false,
    expand_one_project_section_at_a_time: false,
    progress_email: false,
    short_login_idle: false,
  });
  const [progressAvailable, setProgressAvailable] = useState(false);
  const [inactivityAvailable, setInactivityAvailable] = useState(false);
  const [unattendedAvailable, setUnattendedAvailable] = useState(false);
  const [layoutAvailable, setLayoutAvailable] = useState(false);
  const [prefsLoaded, setPrefsLoaded] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [ethos, setEthos] = useState<EthosConfig | null>(null);
  const [ethosDraft, setEthosDraft] = useState('');
  const [ethosEditing, setEthosEditing] = useState(false);
  const [ethosBusy, setEthosBusy] = useState(false);
  const [ethosError, setEthosError] = useState('');
  const [ethosCopied, setEthosCopied] = useState(false);
  const [scratchpad, setScratchpad] = useState<ScratchpadEntry[]>([]);
  const [scratchpadLoaded, setScratchpadLoaded] = useState(false);
  const [scratchpadBusy, setScratchpadBusy] = useState(false);
  const [scratchpadError, setScratchpadError] = useState('');
  const savedScratchpad = useRef<ScratchpadEntry[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [closeRequested, setCloseRequested] = useState(false);
  const closing = useRef(false);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  const [typesSaveState, setTypesSaveState] = useState<ProjectTypesSaveState>({ dirty: false, valid: false, busy: false });
  const typesSaveRef = useRef<(() => Promise<boolean>) | null>(null);
  const savedConfigSnapshot = useRef<string | null>(null);
  const savedPrefsSnapshot = useRef<string | null>(null);
  // Keep only the selected tab across dialog closes/reopens (and refreshes).
  // Unsaved Settings fields remain local drafts and are discarded on Close.
  useEffect(() => {
    try { window.sessionStorage.setItem(settingsTabStorageKey, tab); } catch { /* Storage may be disabled. */ }
  }, [tab]);
  const onTypesSaveStateChange = useCallback((next: ProjectTypesSaveState) => {
    setTypesSaveState(previous =>
      previous.dirty === next.dirty && previous.valid === next.valid && previous.busy === next.busy ? previous : next);
  }, []);
  useEffect(() => {
    dialog.current?.showModal();
    // Native cancel must be prevented before any parent Escape handling.
    const preventCancel = (event: Event) => { event.preventDefault(); event.stopPropagation(); };
    const element = dialog.current;
    element?.addEventListener("cancel", preventCancel);
    const controller = new AbortController();
    // Model and Limits depend only on the research config; do not make them
    // wait for optional preferences, which can be slow or unavailable.
    void readJson('/api/user-preferences/research-settings', controller.signal)
      .then((research: ResearchConfig) => {
        if (controller.signal.aborted) return;
        savedConfigSnapshot.current = JSON.stringify(research);
        setConfig(research);
        const minutes = research.limits.session_duration_minutes;
        setDurationUnit(minutes === null ? 'unlimited'
          : minutes % 1440 === 0 ? 'days' : minutes % 60 === 0 ? 'hours' : 'minutes');
        setLoaded(true);
      }).catch(cause => { if (!controller.signal.aborted) setError(String(cause)); });
    void Promise.allSettled([
      readJson('/api/user-preferences/unattended-execution', controller.signal),
      readJson('/api/user-preferences/section-layout', controller.signal),
      readJson('/api/user-preferences/progress-email', controller.signal),
      readJson('/api/user-preferences/login-inactivity', controller.signal),
    ]).then(results => {
      if (controller.signal.aborted) return;
      const unattended = results[0].status === 'fulfilled' ? results[0].value : null;
      const layout = results[1].status === 'fulfilled' ? results[1].value : null;
      const progress = results[2].status === 'fulfilled' ? results[2].value : null;
      const inactivity = results[3].status === 'fulfilled' ? results[3].value : null;
      const next: Preference = {
        allow_unattended_background_execution: !!unattended?.allow_unattended_background_execution,
        expand_one_project_section_at_a_time: !!layout?.expand_one_project_section_at_a_time,
        progress_email: !!progress?.enabled,
        short_login_idle: !!inactivity?.enabled,
      };
      savedPrefsSnapshot.current = JSON.stringify(next);
      setPrefs(next);
      setUnattendedAvailable(!!unattended);
      setLayoutAvailable(!!layout);
      setProgressAvailable(!!progress?.available);
      setInactivityAvailable(!!inactivity?.available);
      setPrefsLoaded(true);
    });
    void readJson('/api/ai/models')
      .then((value: { models?: ModelOption[] }) => {
        if (!controller.signal.aborted) { setModels(Array.isArray(value.models) ? value.models : []); setModelsUnavailable(false); }
      }).catch(() => { if (!controller.signal.aborted) setModelsUnavailable(true); });
    void readJson('/api/user-preferences/scratchpad', controller.signal)
      .then((value: { entries: ScratchpadEntry[] }) => {
        if (controller.signal.aborted) return;
        setScratchpad(value.entries);
        savedScratchpad.current = value.entries;
        setScratchpadLoaded(true);
        setScratchpadError('');
      })
      .catch(cause => { if (!controller.signal.aborted) setScratchpadError(String(cause)); });
    // Ethos is optional to the other tabs. Its read failure must not make
    // unrelated model/limits/preferences unavailable.
    void readJson('/api/user-preferences/research-ethos')
      .then((value: EthosConfig) => {
        if (controller.signal.aborted) return;
        setEthos(value);
        setEthosDraft(value.markdown);
        setEthosError('');
      })
      .catch(cause => { if (!controller.signal.aborted) setEthosError(String(cause)); });
    return () => { controller.abort(); element?.removeEventListener("cancel", preventCancel); };
  }, []);
  const setLimit = (key: keyof LimitSettings, value: number | null) => {
    setError(''); setSaved(false);
    setConfig(current => {
      if (!current) return current;
      const limits = { ...current.limits, [key]: value };
      // A finite input-token ceiling requires a finite cost ceiling. Reject
      // either edit that would break this backend invariant, not the whole save.
      if (limits.maximum_input_tokens_per_session !== null && limits.maximum_estimated_cost_usd === null) return current;
      return { ...current, limits };
    });
  };
  const setResearch = (patch: Partial<ResearchConfig>) => {
    setError(''); setSaved(false);
    setConfig(current => current ? { ...current, ...patch } : current);
  };
  const setPref = (patch: Partial<Preference>) => { setError(''); setSaved(false); setPrefs(current => ({ ...current, ...patch })); };
  const selectedModel = models.find(item => item.id === config?.ai_model);
  const modelEfforts = selectedModel?.efforts ?? [];
  const hasConfigChanges = loaded && !!config && savedConfigSnapshot.current !== JSON.stringify(config);
  const hasPrefChanges = prefsLoaded && savedPrefsSnapshot.current !== JSON.stringify(prefs);
  const hasOtherChanges = hasConfigChanges || hasPrefChanges;
  const scratchpadChanged = scratchpadLoaded && JSON.stringify(scratchpad) !== JSON.stringify(savedScratchpad.current);
  // An incomplete Project Types transaction must not block other settings.
  const typesCanSave = typesSaveState.dirty && typesSaveState.valid;
  const canSave = (typesCanSave || hasOtherChanges) && !busy && !typesSaveState.busy && !ethosBusy;
  async function save(): Promise<boolean> {
    if (!canSave) return false;
    setBusy(true); setError(''); setSaved(false);
    const completed: string[] = [];
    try {
      let typesFailed = false;
      if (typesCanSave) {
        const didSave = await typesSaveRef.current?.();
        if (didSave) completed.push('Project Types');
        else typesFailed = true;
      }
      if (!hasOtherChanges) {
        if (typesFailed) { setError('Project Types could not be saved.'); return false; }
        setSaved(true);
        return true;
      }
      if (hasConfigChanges && config) {
        const next = await putJson('/api/user-preferences/research-settings', {
          limits: config.limits, default_turn_limit: config.default_turn_limit,
          ai_model: config.ai_model, reasoning_effort: config.reasoning_effort,
          show_advanced_outcome_details: config.show_advanced_outcome_details,
        }) as ResearchConfig;
        setConfig(next);
        savedConfigSnapshot.current = JSON.stringify(next);
        completed.push('Model, Limits and Outcome preference');
      }
      if (hasPrefChanges) {
        const prior = JSON.parse(savedPrefsSnapshot.current ?? '{}') as Preference;
        if (unattendedAvailable &&
            prefs.allow_unattended_background_execution !== prior.allow_unattended_background_execution) {
          await putJson('/api/user-preferences/unattended-execution', {
            allow_unattended_background_execution: prefs.allow_unattended_background_execution,
          });
          completed.push('Unattended execution');
        }
        if (layoutAvailable &&
            prefs.expand_one_project_section_at_a_time !== prior.expand_one_project_section_at_a_time) {
          await putJson('/api/user-preferences/section-layout', {
            expand_one_project_section_at_a_time: prefs.expand_one_project_section_at_a_time,
          });
          window.dispatchEvent(new CustomEvent('sigma-section-layout-preference-changed', {
            detail: prefs.expand_one_project_section_at_a_time,
          }));
          completed.push('Section layout');
        }
        if (progressAvailable && prefs.progress_email !== prior.progress_email) {
          await putJson('/api/user-preferences/progress-email', { enabled: prefs.progress_email });
          completed.push('Progress email');
        }
        if (inactivityAvailable && prefs.short_login_idle !== prior.short_login_idle) {
          const result = await putJson('/api/user-preferences/login-inactivity', { enabled: prefs.short_login_idle });
          if (result.enabled !== prefs.short_login_idle) throw new Error('Login inactivity preference was not saved.');
          completed.push('Login inactivity');
        }
        savedPrefsSnapshot.current = JSON.stringify(prefs);
      }
      setSaved(!typesFailed);
      window.dispatchEvent(new Event('sigma-global-settings-saved'));
      if (typesFailed) setError('Project Types could not be saved. Other settings were saved.');
      return !typesFailed;
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : String(cause);
      // Never claim atomicity across independent settings endpoints. The
      // unsaved edits stay on screen, and retry replays idempotent PUTs.
      setError(completed.length
        ? message + '. Partially saved: ' + completed.join(', ') + '. Other edits remain unsaved; correct the setting to retry.'
        : message);
      return false;
    }
    finally { setBusy(false); }
  }
  // Commit validated changes automatically, including embedded Project Types.
  useEffect(() => {
    if (!canSave || closeRequested || error) return;
    const handle = window.setTimeout(() => { void save(); }, 650);
    return () => window.clearTimeout(handle);
  }, [canSave, closeRequested, config, prefs, typesSaveState, error]);
  async function saveScratchpad(): Promise<boolean> {
    if (!scratchpadLoaded || scratchpadBusy || savedScratchpad.current === null) return false;
    setScratchpadBusy(true);
    setScratchpadError('');
    try {
      const result = await putJson('/api/user-preferences/scratchpad', {
        entries: scratchpad, expected: savedScratchpad.current,
      }) as { entries: ScratchpadEntry[] };
      savedScratchpad.current = result.entries;
      return true;
    } catch (cause) {
      setScratchpadError(cause instanceof Error ? cause.message : String(cause));
      return false;
    } finally { setScratchpadBusy(false); }
  }
  useEffect(() => {
    if (!scratchpadChanged || scratchpadBusy || scratchpadError || closeRequested) return;
    const timer = window.setTimeout(() => { void saveScratchpad(); }, 650);
    return () => window.clearTimeout(timer);
  }, [scratchpad, scratchpadChanged, scratchpadBusy, scratchpadError, closeRequested]);
  async function saveEthos(markdown: string | null) {
    if (ethosBusy) return;
    setEthosBusy(true); setEthosError('');
    try {
      const next = await putJson('/api/user-preferences/research-ethos', { markdown }) as EthosConfig;
      setEthos(next);
      setEthosDraft(next.markdown);
      setEthosEditing(false);
    } catch (cause) {
      setEthosError(cause instanceof Error ? cause.message : String(cause));
    } finally { setEthosBusy(false); }
  }
  const changeTab = (next: Tab) => { setTab(next); setError(''); };
  // Blur first (including Escape), then flush from the next render so a
  // newly committed valid value cannot be lost to a stale event closure.
  const cancelAndClose = () => {
    const active = document.activeElement;
    if (active instanceof HTMLElement && dialog.current?.contains(active)) active.blur();
    setCloseRequested(true);
  };
  useEffect(() => {
    if (!closeRequested || closing.current || busy || typesSaveState.busy || ethosBusy || scratchpadBusy) return;
    closing.current = true;
    void (async () => {
      if (scratchpadChanged) await saveScratchpad();
      if (canSave) await save();
      // Incomplete/invalid drafts are local and are discarded on unmount.
      onClose();
    })();
  });
  async function copyEthos() {
    if (!ethos || ethosEditing) return;
    try {
      await navigator.clipboard.writeText(ethos.markdown);
      setEthosCopied(true);
      setEthosError('');
    } catch {
      setEthosError('Could not copy Research Ethos. Check clipboard permissions and try again.');
    }
  }
  return <dialog ref={dialog} className={`project-settings-dialog sigma-global-settings sigma-global-settings--${tab}`} aria-labelledby="sigma-global-settings-title"
    onCancel={event => { event.preventDefault(); event.stopPropagation(); void cancelAndClose(); }}
    onKeyDown={event => { if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); cancelAndClose(); } }}>
    <div className="sigma-global-settings-content">
      <header className="settings-header">
        <h2 id="sigma-global-settings-title">User Settings</h2>
        <div className="settings-actions">
          <DialogDismissButton label="Close Settings" onClick={cancelAndClose}/>
        </div>
      </header>
      <nav className="settings-tabs" role="tablist" aria-label="Settings">
        {tabs.map(item => <button type="button" key={item.id} role="tab" aria-selected={tab === item.id}
          onClick={() => changeTab(item.id)}>{item.title}</button>)}

      </nav>
      <section role="tabpanel" hidden={tab !== 'types'}>
        <ProjectTypesDialog embedded onClose={() => {}} onSaveStateChange={onTypesSaveStateChange} saveHandleRef={typesSaveRef} renderIcon={(item: ProjectTypeRecord) => <ProjectTypeIcon item={item}/>} />
      </section>
      {tab !== 'types' && <div className="settings-body">
        {!loaded && !error && tab !== 'scratchpad' && <p role="status">Loading your settings…</p>}
        {tab === 'scratchpad' && <UserScratchpad entries={scratchpad} onChange={setScratchpad} disabled={!scratchpadLoaded || scratchpadBusy}/>}
        {tab === 'scratchpad' && scratchpadError && <p role="alert" className="error">{scratchpadError}</p>}
        {config && tab === 'model' && <fieldset disabled={busy} className="sigma-global-model-thinking">
          <div className="settings-model-row">
            <div>
              <label htmlFor="sigma-user-model">Model</label>
              <SigmaSelect id="sigma-user-model" ariaLabel="Model" className="sigma-model-select"
                value={config.ai_model} disabled={!models.length || modelsUnavailable}
                options={[
                  ...(!models.some(item => item.id === config.ai_model)
                    ? [{ value: config.ai_model, label: config.ai_model + ' · previously selected' }] : []),
                  ...[...models].filter(item => item.availability !== 'unavailable' && item.efforts.length)
                    .sort((a, b) => a.relative_cost.length - b.relative_cost.length || a.label.localeCompare(b.label))
                    .map(item => ({ value: item.id, label: modelDisplayLabel(item) })),
                ]}
                onChange={model => {
                  const option = models.find(item => item.id === model);
                  const effort = option?.efforts.includes(config.reasoning_effort)
                    ? config.reasoning_effort : option?.efforts[0] ?? config.reasoning_effort;
                  setResearch({ ai_model: model, reasoning_effort: effort });
                }}/>
            </div>
            <div>
              <label htmlFor="sigma-user-thinking">Thinking</label>
              <SigmaSelect id="sigma-user-thinking" ariaLabel="Thinking" className="sigma-effort-select"
                value={config.reasoning_effort} disabled={!selectedModel || !modelEfforts.length}
                options={[
                  ...(!modelEfforts.includes(config.reasoning_effort)
                    ? [{ value: config.reasoning_effort, label: (effortTitles[config.reasoning_effort] ?? config.reasoning_effort) + ' · previously selected' }] : []),
                  ...modelEfforts.map(effort => ({ value: effort, label: effortTitles[effort] ?? effort })),
                ]}
                onChange={reasoning_effort => setResearch({ reasoning_effort })}/>
            </div>
          </div>
          {modelsUnavailable && <p className="settings-hint">Model choices are unavailable; your saved settings remain unchanged.</p>}
          <p className="settings-hint">Model and Thinking belong to your account, even in a shared project. Other collaborators cannot change your choices. Existing work keeps its recorded model.</p>
        </fieldset>}
        {config && tab === 'limits' && <fieldset disabled={busy} className="sigma-global-limits">
          <div className="sigma-global-limit-row">
            <div className="sigma-global-limit-field">
              <label htmlFor="sigma-global-concurrent">Max concurrent sessions</label>
              <QuietNumberInput id="sigma-global-concurrent" min={1} max={4} step={1} value={config.limits.max_concurrent_sessions}
                onCommit={value => { if (value !== null) setLimit('max_concurrent_sessions', value); }}/>
            </div>
            <div className="sigma-global-limit-field">
              <label htmlFor="sigma-global-default-turns">Turns</label>
              <QuietNumberInput id="sigma-global-default-turns" min={1} max={1200} step={1}
                value={config.default_turn_limit}
                onCommit={value => { if (value !== null) setResearch({ default_turn_limit: value }); }}/>
              <p className="settings-hint">Default turns per strategy in new sessions.</p>
            </div>
          </div>
          <div className="sigma-global-limit-row sigma-global-limit-row--ceilings">
            <div className="sigma-global-limit-field">
              <label htmlFor="sigma-global-duration">Max session duration</label>
              <div className="sigma-global-duration-controls">
                <QuietNumberInput id="sigma-global-duration" min={1} step={1}
                  max={durationUnit === 'unlimited' ? undefined : Math.floor(10080 / unitMinutes[durationUnit])}
                  readOnly={durationUnit === 'unlimited'}
                  value={durationUnit === 'unlimited' ? null : Number(config.limits.session_duration_minutes || 0) / unitMinutes[durationUnit]}
                  onCommit={value => {
                    if (value !== null && durationUnit !== 'unlimited') setLimit('session_duration_minutes', value * unitMinutes[durationUnit]);
                  }}/>
                <SigmaSelect className="sigma-duration-unit-select" ariaLabel="Maximum session duration unit"
                  value={durationUnit} options={[
                    { value: 'minutes', label: 'Minutes' }, { value: 'hours', label: 'Hours' },
                    { value: 'days', label: 'Days' }, { value: 'unlimited', label: 'Unlimited' },
                  ]} onChange={value => {
                    const next = value as DurationUnit;
                    setDurationUnit(next);
                    if (next === 'unlimited') setLimit('session_duration_minutes', null);
                    else if (durationUnit === 'unlimited') setLimit('session_duration_minutes', unitMinutes[next]);
                  }}/>
              </div>
              <p className="settings-hint sigma-duration-help"><span>1 minute to 7 days, or Unlimited.</span><span>Call and usage limits still apply.</span></p>
            </div>
            <div className="sigma-global-limit-field">
              <label htmlFor="sigma-global-input">Max input tokens per session</label>
              <QuietNumberInput id="sigma-global-input" min={4096} max={1000000} step={1} placeholder="Unlimited" allowUnlimited
                value={config.limits.maximum_input_tokens_per_session}
                onCommit={value => setLimit('maximum_input_tokens_per_session', value)}/>
              <p className="settings-hint">A finite input limit requires a cost limit.</p>
            </div>
            <div className="sigma-global-limit-field">
              <label htmlFor="sigma-global-cost">Max estimated cost (USD)</label>
              <QuietNumberInput id="sigma-global-cost" min={0.01} max={100} step={0.01} placeholder="Unlimited" allowUnlimited
                value={config.limits.maximum_estimated_cost_usd}
                onCommit={value => setLimit('maximum_estimated_cost_usd', value)}/>
            </div>
          </div>
          <p className="settings-hint sigma-global-limit-footer">Limits apply to new sessions across all your projects. Existing session history is unchanged.</p>
        </fieldset>}
        {config && tab === 'preferences' && <fieldset disabled={busy}>
          <label className="project-preference-checkbox"><input type="checkbox" checked={config.show_advanced_outcome_details}
            onChange={e => setResearch({ show_advanced_outcome_details: e.target.checked })}/>Show advanced Outcome details</label>
          <label className="project-preference-checkbox"><input type="checkbox"
            checked={prefs.expand_one_project_section_at_a_time} disabled={!prefsLoaded || !layoutAvailable}
            onChange={e => setPref({ expand_one_project_section_at_a_time: e.target.checked })}/>Expand one project section at a time</label>
          <label className="project-preference-checkbox"><input type="checkbox" checked={prefs.progress_email}
            disabled={!prefsLoaded || !progressAvailable}
            onChange={e => setPref({ progress_email: e.target.checked })}/>Notify me by email on progress</label>
          <label className="project-preference-checkbox"><input type="checkbox"
            checked={prefs.allow_unattended_background_execution} disabled={!prefsLoaded || !unattendedAvailable}
            onChange={e => setPref({ allow_unattended_background_execution: e.target.checked })}/>Allow unattended background execution</label>
          <p className="settings-hint">Unattended execution may incur provider usage.</p>
          <label className="project-preference-checkbox"><input type="checkbox"
            checked={prefs.short_login_idle} disabled={!prefsLoaded || !inactivityAvailable}
            aria-describedby="sigma-login-inactivity-help"
            onChange={e => setPref({ short_login_idle: e.target.checked })}/>Sign out after one hour of inactivity</label>
          <p className="settings-hint" id="sigma-login-inactivity-help">Normally, you are signed out after 7 days of inactivity or 30 days after signing in, whichever comes first. Running research and paper generation count as activity; passive polling does not.</p>
        </fieldset>}
        {tab === 'ethos' && !ethos && <section className="sigma-research-ethos" aria-label="Research Ethos">
          <p role={ethosError ? 'alert' : 'status'}>
            {ethosError ? 'Research Ethos could not be loaded.' : 'Loading Research Ethos…'}
          </p>
        </section>}
        {tab === 'ethos' && ethos && <section className="sigma-research-ethos" aria-label="Research Ethos">
          <p className="settings-hint">Research Ethos means general principles governing how agents investigate, reason, challenge assumptions, and report findings. It is not a project topic or a publication requirement. Each new run freezes the current Ethos.</p>
          <div className="sigma-ethos-section-heading">
            <h3>Research Ethos</h3>
            <div className="sigma-ethos-inline-controls">
        {tab === 'ethos' && ethos && (ethosEditing ? <span className="sigma-ethos-tab-actions">
          <button type="button" className="sigma-ethos-tab-text-action"
            disabled={ethosBusy || !ethosDraft.trim() || ethosDraft === ethos.markdown}
            onClick={() => void saveEthos(ethosDraft)}>{ethosBusy ? 'Saving…' : 'Save'}</button>
          <button type="button" className="sigma-ethos-tab-text-action" disabled={ethosBusy}
            onClick={() => { setEthosDraft(ethos.markdown); setEthosEditing(false); setEthosError(''); }}>Cancel</button>
        </span> : <><button type="button" className="sigma-ethos-pencil" aria-label="Edit research ethos"
          data-tooltip="Edit research ethos" disabled={ethosBusy}
          onClick={() => { setEthosDraft(ethos.markdown); setEthosEditing(true); setEthosCopied(false); setEthosError(''); }}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="m4 16 0 4 4 0L20 8l-4-4L4 16zM14 6l4 4"/></svg>
        </button>
        <button type="button" className="sigma-ethos-copy" disabled={ethosBusy}
          aria-label={ethosCopied ? 'Copied Research Ethos' : 'Copy Research Ethos'}
          data-tooltip={ethosCopied ? 'Copied' : 'Copy Research Ethos'}
          onClick={() => void copyEthos()}>
          {ethosCopied
            ? <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="m5 12 4 4L19 6"/></svg>
            : <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><rect x="8" y="8" width="12" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/></svg>}
        </button></>)}
            </div>
          </div>
          {ethosEditing ? <>
            <label htmlFor="sigma-ethos-edit">Research Ethos Markdown</label>
            <textarea id="sigma-ethos-edit" rows={16} maxLength={16000} disabled={ethosBusy}
              value={ethosDraft} onChange={event => setEthosDraft(event.target.value)}/>

          </> : <>
            <div className="sigma-ethos-rendered"><RenderedMarkdown body={ethos.markdown}/></div>
            {ethos.is_override && <div className="sigma-ethos-actions">
              <button type="button" className="text-view-link" disabled={ethosBusy}
                onClick={() => { if (window.confirm('Restore the built-in Research Ethos for future research and paper runs?')) void saveEthos(null); }}>Restore Default</button>
            </div>}
          </>}
          {ethosError && <p role="alert" className="error">{ethosError}</p>}
        </section>}
        {error && <p role="alert" className="error">{error}</p>}
        {saved && <p role="status" className="settings-hint">Settings saved.</p>}
      </div>}
    </div>
  </dialog>;
}
