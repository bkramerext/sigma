import { forwardRef, useEffect, useImperativeHandle, useRef, useState, type FormEvent } from 'react';
import { useProjectDisclosureReset, useProjectDisclosureResetGeneration } from './project-disclosure-reset';
import RenderedMarkdown from './RenderedMarkdown';
import './project-settings.css';
import './project-description.css';

export type ProjectDescriptionDraft = {
  title: string;
  problem: string;
  desired_outcomes: string;
  paper_requirements: string;
};

type ProjectDescriptionView = { path: string; project: ProjectDescriptionDraft };
type EvidenceRow = {
  id: string; kind?: 'file' | 'link'; filename?: string; url?: string;
  pages?: number; can_remove?: boolean; enabled?: boolean;
};

function EvidencePlusIcon() {
  return <svg aria-hidden="true" viewBox="0 0 24 24" width="21" height="21" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v10M7 12h10"/></svg>;
}

function EvidenceClipIcon() {
  return <svg aria-hidden="true" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="m20 11.5-8.5 8.5a5.5 5.5 0 0 1-7.8-7.8L13 3a3.7 3.7 0 0 1 5.3 5.3l-9.3 9.3a1.9 1.9 0 0 1-2.7-2.7L14.7 6.5"/></svg>;
}

function EvidenceActionIcon({ kind }: { kind: 'enabled' | 'disabled' | 'edit' | 'remove' }) {
  return <svg aria-hidden="true" className="pt-reference-action-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    {kind === 'enabled' || kind === 'disabled' ? <>
      <rect x="4" y="4" width="16" height="16" rx="2"/>
      {kind === 'enabled' && <path d="m8 12 3 3 5-6" strokeWidth="2.3"/>}
    </> : kind === 'edit' ? <>
      <path d="M12 20H4a1 1 0 0 1-1-1v-7"/>
      <path d="m8 16 9.7-9.7 3 3L11 19l-4 1zM16.7 7.3l2-2a2.1 2.1 0 0 1 3 3l-1 1"/>
    </> : <path d="M8 8 16 16M16 8 8 16" strokeWidth="4"/>}
  </svg>;
}

function sourceUrl(value: string, previous = ''): string {
  const trimmed = value.trim();
  if (!trimmed) return '';
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  if (trimmed.includes('://') || /^[a-z][a-z\d+.-]*:(?!\d)/i.test(trimmed)) return trimmed;
  return (previous.toLowerCase().startsWith('http://') ? 'http://' : 'https://') + trimmed;
}

function sourceUrlError(value: string): string | null {
  if (value.length > 2048) return 'URL must be at most 2,048 characters.';
  try {
    const parsed = new URL(value);
    const domain = /^(?:[a-z\d](?:[a-z\d-]{0,61}[a-z\d])?\.)+[a-z\d](?:[a-z\d-]{0,61}[a-z\d])?$/i;
    if (!['http:', 'https:'].includes(parsed.protocol) || !domain.test(parsed.hostname)
      || parsed.username || parsed.password) return 'Enter a valid public website address, such as example.org.';
    const standardPort = parsed.protocol === 'https:' ? '443' : '80';
    if (parsed.port && parsed.port !== standardPort) return 'Source Material URLs must use the standard HTTP or HTTPS port.';
    return null;
  } catch {
    return 'Enter a valid public website address, such as example.org.';
  }
}

function SourceMaterialLink({ url, guest }: { url: string; guest: boolean }) {
  const [title, setTitle] = useState<string | null>(null);
  useEffect(() => {
    if (guest) return; // No external metadata requests from anonymous sample browsing.
    const controller = new AbortController();
    setTitle(null);
    void fetch('/api/reference-title?url=' + encodeURIComponent(url), {
      signal: controller.signal, headers: { 'X-Sigma-Error-Handled': 'true' },
    }).then(response => response.ok ? response.json() : null)
      .then((result: { title?: string | null } | null) => {
        if (!controller.signal.aborted) setTitle(result?.title?.trim() || null);
      }).catch(() => {});
    return () => controller.abort();
  }, [url, guest]);
  return <a className="sigma-evidence-link" href={url} target="_blank" rel="noopener noreferrer">{title || url}</a>;
}

function SuppliedEvidence({ path, expanded, onToggle, guest, collaborationRevision }: { path: string; expanded: boolean; onToggle: () => void; guest: boolean; collaborationRevision?: number }) {
  const [rows, setRows] = useState<EvidenceRow[]>([]);
  const [adding, setAdding] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const editingOriginalUrl = useRef<string | null>(null);
  const [url, setUrl] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [importProgress, setImportProgress] = useState('');
  const [alternatives, setAlternatives] = useState<{ url: string; title: string }[]>([]);
  const [failedUrl, setFailedUrl] = useState('');
  const [searchNote, setSearchNote] = useState('');
  const uploadInput = useRef<HTMLInputElement>(null);
  const linkInput = useRef<HTMLInputElement>(null);
  const saving = useRef(false);
  const cancelled = useRef(false);
  const reloadSequence = useRef(0);
  const currentPath = useRef(path);
  currentPath.current = path;

  async function reload() {
    const sequence = ++reloadSequence.current;
    const response = await fetch('/api/projects/evidence?' + new URLSearchParams({ path }), {
      headers: { 'X-Sigma-Error-Handled': 'true' },
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error ?? result.detail ?? 'Could not load Source Material.');
    if (currentPath.current === path && sequence === reloadSequence.current) {
      const latest = result.files as EvidenceRow[];
      if (editingId) {
        const current = latest.find(row => row.id === editingId);
        if (!current || current.url !== editingOriginalUrl.current) {
          cancelled.current = true;
          setEditingId(null);
          editingOriginalUrl.current = null;
          setUrl('');
          setError('This Source Material changed in another window. Your edit was cancelled.');
        }
      }
      setRows(latest);
    }
  }

  useEffect(() => {
    setRows([]); setError(''); setAdding(false); setEditingId(null); setUrl('');
    setImportProgress(''); setAlternatives([]); setFailedUrl(''); setSearchNote('');
    void reload().catch(cause => setError(cause instanceof Error ? cause.message : String(cause)));
  }, [path, guest]);

  useEffect(() => { if (adding || editingId) linkInput.current?.focus(); }, [adding, editingId]);
  // Reload the collection on committed remote revisions. A draft for a
  // different item (or a new link) must not be cancelled.
  useEffect(() => {
    if (collaborationRevision === undefined || guest) return;
    void reload().catch(cause => setError(cause instanceof Error ? cause.message : String(cause)));
  }, [collaborationRevision, path, guest]);

  function cancelLink() {
    cancelled.current = true;
    setAdding(false); setEditingId(null); editingOriginalUrl.current = null; setUrl(''); setError('');
    setImportProgress(''); setAlternatives([]); setFailedUrl(''); setSearchNote('');
  }

  async function saveLink(acceptedUrl?: string) {
    if (saving.current || cancelled.current) return;
    const old = editingId ? rows.find(row => row.id === editingId) : undefined;
    const candidate = sourceUrl(acceptedUrl ?? url, old?.url);
    if (!candidate) { cancelLink(); return; }
    const syntaxError = sourceUrlError(candidate);
    if (syntaxError) { setError(syntaxError); return; }
    if (rows.some(row => row.kind === 'link' && row.id !== editingId && row.url === candidate)) {
      setError('Duplicate Source Material URL.');
      return;
    }
    saving.current = true; setBusy(true); setError('');
    setAlternatives([]); setFailedUrl(''); setSearchNote('');
    setImportProgress('Retrieving source material…');
    try {
      const endpoint = editingId
        ? '/api/projects/evidence/' + encodeURIComponent(editingId) + '/link'
        : '/api/projects/evidence/link';
      const response = await fetch(endpoint, {
        method: editingId ? 'PUT' : 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Sigma-Error-Handled': 'true' },
        body: JSON.stringify({ path, url: candidate, validate_content: true, ...(acceptedUrl && failedUrl && candidate !== failedUrl ? { requested_url: failedUrl } : {}), ...(editingId ? { expected_url: old?.url } : {}) }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error ?? result.detail ?? 'Could not save link.');
      if (currentPath.current !== path || cancelled.current) return;
      if (result.status !== 'imported') {
        setFailedUrl(candidate);
        setError('Could not retrieve Source Material: ' + (result.reason || 'unavailable') + '.');
        setImportProgress('Looking for an accessible copy…');
        try {
          const search = await fetch('/api/projects/evidence/link/alternatives', {
            method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Sigma-Error-Handled': 'true' },
            body: JSON.stringify({ path, url: candidate }),
          });
          const suggestions = await search.json();
          if (currentPath.current !== path || cancelled.current) return;
          if (search.ok && Array.isArray(suggestions.candidates)) setAlternatives(suggestions.candidates);
          setSearchNote(suggestions.status === 'search_not_configured'
            ? 'Automatic web search is not configured. Find an accessible copy or upload a PDF.'
            : suggestions.status === 'candidates'
              ? 'Possible alternative sources. Review the document before accepting; equivalence is not verified.'
              : 'No accessible copy was established. Try another URL or upload a PDF.');
        } catch {
          setSearchNote('Alternative search is unavailable. Try another URL or upload a PDF.');
        }
        return;
      }
      // End editing before reconciliation so our own edit is not mistaken for a remote change.
      setRows(current => current.some(row => row.id === result.entry.id)
        ? current.map(row => row.id === result.entry.id ? { ...row, ...result.entry } : row)
        : [...current, { ...result.entry, can_remove: true }]);
      setAdding(false); setEditingId(null); editingOriginalUrl.current = null; setUrl('');
      setError(''); setFailedUrl(''); setSearchNote(''); setAlternatives([]);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      saving.current = false; setBusy(false); setImportProgress('');
    }
  }

  async function attach(file: File) {
    setBusy(true); setError('');
    try {
      const response = await fetch('/api/projects/evidence?' + new URLSearchParams({ path, filename: file.name }), {
        method: 'POST', body: file, headers: { 'Content-Type': 'application/pdf', 'X-Sigma-Error-Handled': 'true' },
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error ?? result.detail ?? 'Could not attach file.');
      if (currentPath.current !== path) return;
      ++reloadSequence.current;
      setRows(current => current.some(row => row.id === result.id)
        ? current.map(row => row.id === result.id ? { ...row, ...result } : row)
        : [...current, { ...result, can_remove: true }]);
      if (adding || editingId) cancelLink();
      await reload();
    } catch (cause) { setError(cause instanceof Error ? cause.message : String(cause)); }
    finally { setBusy(false); if (uploadInput.current) uploadInput.current.value = ''; }
  }

  async function toggleEnabled(entry: EvidenceRow) {
    setBusy(true); setError('');
    try {
      const response = await fetch('/api/projects/evidence/' + encodeURIComponent(entry.id) + '/enabled', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json', 'X-Sigma-Error-Handled': 'true' },
        body: JSON.stringify({ path, enabled: entry.enabled === false }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error ?? result.detail ?? 'Could not change Source Material state.');
      if (currentPath.current !== path) return;
      ++reloadSequence.current;
      setRows(current => current.map(row => row.id === entry.id ? { ...row, ...result } : row));
      await reload();
    } catch (cause) { setError(cause instanceof Error ? cause.message : String(cause)); }
    finally { setBusy(false); }
  }

  async function remove(id: string) {
    setBusy(true); setError('');
    try {
      const response = await fetch('/api/projects/evidence/' + encodeURIComponent(id) + '?' + new URLSearchParams({ path }), {
        method: 'DELETE', headers: { 'X-Sigma-Error-Handled': 'true' },
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error ?? result.detail ?? 'Could not remove Source Material.');
      await reload();
    } catch (cause) { setError(cause instanceof Error ? cause.message : String(cause)); }
    finally { setBusy(false); }
  }

  function linkEditor() {
    return <><input ref={linkInput} className="sigma-evidence-link-input" aria-label="Source Material link"
      aria-invalid={!!error} inputMode="url" type="text" placeholder="example.org/document"
      value={url} disabled={busy} onChange={event => {
        setUrl(event.target.value); setError(''); setFailedUrl(''); setSearchNote(''); setAlternatives([]);
      }}
      onBlur={() => { if (!cancelled.current && !failedUrl) void saveLink(); }}
      onKeyDown={event => {
        if (event.key === 'Enter') { event.preventDefault(); void saveLink(); }
        if (event.key === 'Escape') { event.preventDefault(); cancelLink(); }
      }}/>
      {importProgress && <span className="sigma-evidence-import-progress" role="status">{importProgress}</span>}
      {failedUrl && !busy && <div className="sigma-evidence-import-feedback">
        {searchNote && <span>{searchNote}</span>}
        {alternatives.map(alternative => <div key={alternative.url} className="sigma-evidence-import-actions">
          <a href={alternative.url} target="_blank" rel="noopener noreferrer">{alternative.title}</a>
          <button type="button" className="text-view-link" onClick={() => void saveLink(alternative.url)}>Accept</button>
        </div>)}
        <div className="sigma-evidence-import-actions">
          <button type="button" className="text-view-link" onClick={() => void saveLink(failedUrl)}>Retry</button>
          <button type="button" className="text-view-link" onClick={() => uploadInput.current?.click()}>Upload PDF</button>
          <button type="button" className="text-view-link" onClick={cancelLink}>Cancel</button>
        </div>
      </div>}
    </>;
  }

  const enabledLimitReached = rows.filter(row => row.enabled !== false).length >= 20;
  const retainedLimitReached = rows.length >= 100;
  const enabledLimitText = 'The limit of 20 enabled Source Material entries has been reached. Disable a source to free a slot.';
  const addLimitText = enabledLimitReached ? enabledLimitText : retainedLimitReached
    ? 'The limit of 100 retained Source Material entries has been reached.' : '';
  return <section className="sigma-description-field sigma-supplied-evidence">
    <div className="sigma-evidence-heading"><h4><button id="sigma-supplied-evidence-heading" type="button" className="workspace-section-disclosure sigma-subsection-toggle"
      data-tooltip={(expanded ? 'Collapse' : 'Expand') + ' Source Material'}
      aria-expanded={expanded} aria-controls="sigma-supplied-evidence-content" onClick={onToggle}>
      <EvidenceChevron expanded={expanded}/>Source Material
    </button></h4>{!guest && <div className="sigma-evidence-actions">
      <button type="button" className="text-view-link sigma-heading-icon-action" aria-label="Add link" data-tooltip={addLimitText || "Add link"}
        disabled={busy || !!addLimitText}
        onClick={() => {
          if (!expanded) onToggle();
          cancelled.current = false;
          setError(''); setFailedUrl(''); setAlternatives([]); setSearchNote('');
          if (editingId) setEditingId(null);
          if (!adding) { setUrl(''); setAdding(true); }
          else linkInput.current?.focus();
        }}><EvidencePlusIcon/></button>
      <button type="button" className="text-view-link sigma-heading-icon-action" aria-label="Attach a file" data-tooltip={addLimitText || "Attach a file"}
        disabled={busy || !!addLimitText} onClick={() => { if (!expanded) onToggle(); uploadInput.current?.click(); }}><EvidenceClipIcon/></button>
    </div>}</div>
    <input ref={uploadInput} type="file" accept=".pdf,application/pdf" hidden
      onChange={event => { const file = event.target.files?.[0]; if (file) void attach(file); }}/>
    <div id="sigma-supplied-evidence-content" hidden={!expanded}>
      <p className="settings-hint">Files and links SIGMA reads and accepts as true premises for this research. Unlike Research Standards, these define what is true—not how to investigate.</p>
      {rows.map(entry => <div className="sigma-evidence-row" key={entry.id}>
        <div className={'sigma-evidence-item' + (entry.enabled === false ? ' is-disabled' : '')}>
          {entry.kind === 'link'
            ? editingId === entry.id ? linkEditor() : <SourceMaterialLink url={entry.url || ''} guest={guest}/>
            : <a className="sigma-evidence-attachment" href={'/api/projects/evidence/' + encodeURIComponent(entry.id) + '/pdf?' + new URLSearchParams({ path })}
                target="_blank" rel="noopener noreferrer"><EvidenceClipIcon/><span>{entry.filename}</span></a>}
          {editingId === entry.id && error && <span className="sigma-evidence-url-error" role="alert">{error}</span>}
        </div>
        {!guest && editingId !== entry.id && <div className="sigma-evidence-row-actions">
          <button type="button" aria-pressed={entry.enabled !== false}
            aria-label={(entry.enabled === false ? 'Enable ' : 'Disable ') + (entry.filename || entry.url || 'Source Material')}
            data-tooltip={entry.enabled === false && enabledLimitReached ? enabledLimitText : (entry.enabled === false ? 'Enable' : 'Disable') + ' Source Material'}
            disabled={busy || (entry.enabled === false && enabledLimitReached)} onClick={() => void toggleEnabled(entry)}>
            <EvidenceActionIcon kind={entry.enabled === false ? 'disabled' : 'enabled'}/>
          </button>
          {entry.kind === 'link' && <button type="button" aria-label="Edit Source Material link" data-tooltip="Edit link"
            disabled={busy} onClick={() => { cancelled.current = false; setError(''); setFailedUrl(''); setAlternatives([]); setSearchNote(''); setAdding(false); editingOriginalUrl.current = entry.url || ''; setEditingId(entry.id); setUrl(entry.url || ''); }}>
            <EvidenceActionIcon kind="edit"/>
          </button>}
          {entry.can_remove !== false && <button type="button" aria-label={'Remove ' + (entry.filename || entry.url)}
            data-tooltip="Remove Source Material" disabled={busy} onClick={() => void remove(entry.id)}>
            <EvidenceActionIcon kind="remove"/>
          </button>}
        </div>}
      </div>)}
      {adding && <div className="sigma-evidence-row sigma-evidence-adding">
        <div className="sigma-evidence-item">
          {linkEditor()}
          {error && <span className="sigma-evidence-url-error" role="alert">{error}</span>}
        </div>
      </div>}
      {error && !adding && !editingId && <p className="sigma-evidence-url-error" role="alert">{error}</p>}
    </div>
  </section>;
}

function EvidenceChevron({ expanded }: { expanded: boolean }) {
  return <svg aria-hidden="true" className={`disclosure-chevron${expanded ? ' is-expanded' : ''}`} viewBox="0 0 12 12"><path d="m4 2 4 4-4 4"/></svg>;
}

const definitions = [
  { key: 'problem', title: 'Research Problem', help: 'What are we investigating?', rows: 3 },
  { key: 'desired_outcomes', title: 'Desired Outcomes', help: 'What insights or advances are we hoping for?', rows: 4 },
  { key: 'paper_requirements', title: 'Paper Requirements', help: 'What should the finished publication contain?', rows: 4 },
] as const;

export type ProjectDescriptionEditorHandle = { saveBeforeCollapse: () => Promise<boolean> };
type ProjectDescriptionEditorProps = {
  view: ProjectDescriptionView;
  guest: boolean;
  editing: boolean;
  busy: boolean;
  canEditTitle?: boolean;
  collaborationRevision?: number;
  onBusyChange: (busy: boolean) => void;
  onDirtyChange: (dirty: boolean) => void;
  onExitMode: () => void;
  onSave: (draft: ProjectDescriptionDraft) => Promise<void>;
};

const ProjectDescriptionEditor = forwardRef<ProjectDescriptionEditorHandle, ProjectDescriptionEditorProps>(function ProjectDescriptionEditor({
  view, editing, busy, canEditTitle = true, onBusyChange, onDirtyChange, onExitMode, onSave, guest, collaborationRevision,
}, ref) {
  const original = (): ProjectDescriptionDraft => ({
    title: view.project.title,
    problem: view.project.problem,
    desired_outcomes: view.project.desired_outcomes ?? '',
    paper_requirements: view.project.paper_requirements ?? '',
  });
  const [draft, setDraft] = useState(original);
  const [error, setError] = useState('');
  const collapseGeneration = useProjectDisclosureResetGeneration();
  const fieldKeys = ['problem', 'desired_outcomes', 'paper_requirements', 'supplied_evidence'];
  const [expandedFields, setExpandedFields] = useState<Record<string, boolean>>(() => {
    const entries = fieldKeys;
    return Object.fromEntries(entries.map(key => {
      const previous = window.localStorage.getItem(`sigma.projectSubsection:${view.path}:${key}`);
      return [key, collapseGeneration === 0 && (previous === null ? true : previous === 'true')];
    }));
  });
  const [sourceRevealRequest, setSourceRevealRequest] = useState(0);
  useProjectDisclosureReset(() => {
    setExpandedFields(Object.fromEntries(fieldKeys.map(key => [key, false])));
    setSourceRevealRequest(0);
    for (const key of fieldKeys) window.localStorage.setItem(`sigma.projectSubsection:${view.path}:${key}`, 'false');
  });
  useEffect(() => {
    const reveal = () => {
      // A guidance link always expands this subsection, never toggles it
      // closed. Keep manual disclosure preference consistent with the result.
      window.localStorage.setItem(`sigma.projectSubsection:${view.path}:supplied_evidence`, 'true');
      setExpandedFields(current => ({ ...current, supplied_evidence: true }));
      setSourceRevealRequest(request => request + 1);
    };
    window.addEventListener('sigma-reveal-source-material', reveal);
    return () => window.removeEventListener('sigma-reveal-source-material', reveal);
  }, [view.path]);
  useEffect(() => {
    if (!sourceRevealRequest || !(expandedFields.supplied_evidence ?? true)) return;
    // Let React expose the Project pane and this subsection before scrolling.
    const frame = requestAnimationFrame(() => {
      const heading = document.getElementById('sigma-supplied-evidence-heading');
      if (!heading) return;
      heading.scrollIntoView({
        block: 'center',
        behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
      });
      heading.focus({ preventScroll: true });
    });
    return () => cancelAnimationFrame(frame);
  }, [sourceRevealRequest, expandedFields.supplied_evidence]);

  const toggleField = (key: string) => {
    setExpandedFields(previous => {
      const next = !(previous[key] ?? true);
      window.localStorage.setItem(`sigma.projectSubsection:${view.path}:${key}`, String(next));
      return { ...previous, [key]: next };
    });
  };
  const titleInput = useRef<HTMLInputElement>(null);
  const dirty = draft.title !== view.project.title
    || draft.problem !== view.project.problem
    || draft.desired_outcomes !== (view.project.desired_outcomes ?? '')
    || draft.paper_requirements !== (view.project.paper_requirements ?? '');
  useEffect(() => {
    onDirtyChange(editing && dirty);
  }, [editing, dirty, onDirtyChange]);
  useEffect(() => {
    if (!editing) { setDraft(original()); setError(''); }
  }, [editing, view.project.title, view.project.problem,
      view.project.desired_outcomes, view.project.paper_requirements]);
  useEffect(() => {
    if (editing && canEditTitle) { titleInput.current?.focus(); titleInput.current?.select(); }
  }, [editing, canEditTitle]);

  const saving = useRef(false);
  async function saveDraft(): Promise<boolean> {
    if (busy || saving.current) return false;
    if (!dirty) { onExitMode(); return true; }
    if (!draft.title.trim() || !draft.problem.trim()) {
      setError('Project title and Research Problem are required.');
      return false;
    }
    saving.current = true; onBusyChange(true); setError('');
    try {
      await onSave(draft);
      onExitMode();
      return true;
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
      return false;
    } finally {
      saving.current = false; onBusyChange(false);
    }
  }
  useImperativeHandle(ref, () => ({ saveBeforeCollapse: saveDraft }));
  function save(event: FormEvent) {
    event.preventDefault();
    void saveDraft();
  }

  const fields = <div className="sigma-description-fields">
    {definitions.map(field => <section key={field.key} className="sigma-description-field">
      <h4><button type="button" className="workspace-section-disclosure sigma-subsection-toggle" aria-expanded={expandedFields[field.key] ?? true} aria-controls={`sigma-project-subsection-${field.key}`} data-tooltip={`${expandedFields[field.key] ? 'Collapse' : 'Expand'} ${field.title}`} onClick={() => toggleField(field.key)}><EvidenceChevron expanded={expandedFields[field.key] ?? true}/>{field.title}</button></h4>
      <div id={`sigma-project-subsection-${field.key}`} hidden={!(expandedFields[field.key] ?? true)}>
      <p className="settings-hint">{field.help}</p>
      {editing ? <textarea
        aria-label={field.title} required={field.key === 'problem'}
        rows={field.rows} maxLength={20000} disabled={busy}
        value={draft[field.key]}
        onChange={event => setDraft(old => ({ ...old, [field.key]: event.target.value }))}
      /> : <div className="sigma-description-rendered">
        {(view.project[field.key] ?? '').trim()
          ? <RenderedMarkdown body={view.project[field.key]}/>
          : <p className="settings-hint">Not specified.</p>}
      </div>}
      </div>
    </section>)}
    <SuppliedEvidence path={view.path} guest={guest} collaborationRevision={collaborationRevision} expanded={expandedFields.supplied_evidence ?? true} onToggle={() => toggleField('supplied_evidence')}/>
  </div>;

  return     <div className="sigma-description-editor">
    {editing ? <form id="sigma-project-description-form" onSubmit={save}>
      <div className="project-pane-title-line is-renaming sigma-description-title-row">
        {canEditTitle ? <>
          <label className="sr-only" htmlFor="project-pane-title-input">Project title</label>
          <input id="project-pane-title-input" ref={titleInput} required
            aria-label="Project title" value={draft.title} maxLength={200} disabled={busy}
            onChange={event => setDraft(old => ({ ...old, title: event.target.value }))}/>
        </> : <h3 className="current-project">{view.project.title}</h3>}
      </div>
      {fields}
      {error && <p className="error" role="alert">{error}</p>}
    </form> : <>
      <div className="project-pane-title-line">
        <h3 className="current-project">{view.project.title}</h3>
        <span id="project-markdown-slot" className="project-markdown-slot"/>
        <span id="project-markdown-slot-copy" className="project-copy-slot"/>
      </div>
      {fields}
    </>}
  </div>;
});

export default ProjectDescriptionEditor;
