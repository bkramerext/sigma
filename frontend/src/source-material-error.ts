/** User-facing guidance for SIGMA's extracted Source Material size guard.
 * These are saved backend counts, not estimates from filenames or model tokens.
 */
type SourceMaterialEvent = { kind?: string; message?: string };

export function sourceMaterialOverflowCopy(
  savedMessage: string,
  events: readonly SourceMaterialEvent[] = [],
  strategyReasons: readonly string[] = [],
): { cause: string; next: string } {
  // Some older sessions retain the precise backend failure only in an event
  // after subsequent Resume activity replaces the top-level display message.
  const candidates = [
    savedMessage,
    ...strategyReasons,
    ...events.filter(event => event.kind === 'source_material.compilation.blocked')
      .map(event => event.message || ''),
  ];
  let measurement = '';
  for (const candidate of candidates) {
    const match = /Source Material contains\s*([\d,]+)\s*extracted characters;\s*the session supports at most\s*([\d,]+)/i.exec(candidate);
    if (!match) continue;
    const extracted = Number(match[1].replaceAll(',', ''));
    const limit = Number(match[2].replaceAll(',', ''));
    if (!Number.isSafeInteger(extracted) || !Number.isSafeInteger(limit) || limit <= 0) continue;
    const excess = Math.max(0, extracted - limit);
    measurement = `SIGMA extracted ${extracted.toLocaleString('en-US')} characters from the selected documents and links. The limit is ${limit.toLocaleString('en-US')} characters (${excess.toLocaleString('en-US')} over).`;
    break;
  }
  if (!measurement) measurement = 'The selected documents and links exceed SIGMA’s extracted-text limit.';
  return {
    cause: `Too much Source Material. ${measurement} This is SIGMA’s source-size limit, not the selected model’s context window. Saved project material and research are preserved.`,
    next: 'Open this project’s Source Material list and disable or remove unneeded files and links, or replace long documents with shorter excerpts. Then click Resume. Before the first Investigator/Skeptic call, SIGMA will reload the current enabled sources and recheck the limit. Saved findings and any prior provider usage remain preserved.',
  };
}

export type SourceMaterialStage = {
  status?: string;
  sources?: readonly { id: string; status?: string; filename?: string; url?: string; reason?: string }[];
};

/** Only failures in the current retrieval attempt belong in the session.
 * Derive from durable events so polling never duplicates notices and a
 * reopened session still explains its current failures.
 */
export function currentSourceMaterialWarnings(
  events: readonly (SourceMaterialEvent & { sequence?: number })[],
  stage?: SourceMaterialStage,
): { sequence: number; message: string }[] {
  // Settled gaps are frozen session inputs, not transient retrieval notices.
  // Use stable negative keys distinct from event sequences, even after Resume.
  if (stage?.status === 'completed' && Array.isArray(stage.sources)) {
    return stage.sources.flatMap((source, index) => source.status === 'unavailable'
      ? [{ sequence: -(index + 1), message: `${source.filename || source.url || source.id} (${source.reason || 'unavailable'})` }]
      : []);
  }
  const warnings = new Map<number, string>();
  const ordered = [...events].sort((a, b) => (a.sequence ?? 0) - (b.sequence ?? 0));
  for (const event of ordered) {
    if (event.kind === 'resumed' || event.kind === 'source_material.selection_refreshed'
      || event.kind === 'source_material.compilation.completed') {
      warnings.clear();
      continue;
    }
    if (event.kind === 'source_material.source_failed' && typeof event.sequence === 'number'
      && Number.isSafeInteger(event.sequence) && typeof event.message === 'string' && event.message.trim()) {
      warnings.set(event.sequence, event.message);
    }
  }
  return [...warnings].map(([sequence, message]) => ({ sequence, message }));
}

/** Targeted recovery for a redirected response that is not a usable policy.
 * Preserve the recorded failure code and never infer document access permission.
 */
export function sourceMaterialWarningRecovery(message: string, settled: boolean): string | null {
  if (!/\(robots_redirect_nonpolicy\)\s*$/.test(message)) return null;
  const guidance = 'The website redirected its robots policy request to a response that is not a usable policy. SIGMA did not retrieve the document; this does not establish an access denial. '
    + 'If the document opens normally in your browser and saving is permitted, print it to a text-bearing PDF (up to 12 MiB), with the original URL, title and date visible, then upload the PDF under Source Material. ';
  return guidance + (settled
    ? 'Current research can continue without the unavailable document. Disable the failed link at the next intended source-selection change if the uploaded copy replaces it.'
    : 'Disable the failed link if the uploaded copy replaces it, then Resume when ready.');
}

/** Summarize recorded reason codes without modifying or deduplicating source notices.
 * Historical free-text warnings without a recognizable trailing code remain counted.
 */
export function summarizeSourceMaterialWarnings(warnings: readonly { message: string }[]): string {
  const counts = new Map<string, number>();
  for (const { message } of warnings) {
    const code = /\(([a-z][a-z0-9_]*)\)\s*$/i.exec(message)?.[1];
    const http = code && /^http_(\d{3})$/i.exec(code);
    const label = http ? `HTTP ${http[1]}` : code || 'Other recorded failure';
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  return [...counts].map(([reason, count]) => `${reason}: ${count}`).join(' · ');
}
