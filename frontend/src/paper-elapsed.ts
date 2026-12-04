/** Presentation-only elapsed projection. Server cumulative receipts, not
 * stage durations or browser wall clocks, are the timing source. */
type Timing = { started_at?: string; elapsed_seconds?: number; status?: string; stage?: string };
type Clock = { seconds: number; started: string; terminal: boolean };

function duration(value: number | undefined): number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : 0;
}

export class PaperElapsedProjection {
  private runs = new Map<string, Clock>();
  private papers = new Map<string, number>();

  observe(runId: string, progress: Timing | null | undefined, paperId?: string | null): number {
    let clock = this.runs.get(runId);
    if (progress) {
      const seconds = duration(progress.elapsed_seconds);
      const started = progress.started_at ?? '';
      // A durable explicit rewind has zero elapsed and a new start. Ordinary
      // Resume carries accumulated seconds; it does not reset the watermark.
      const rewind = clock && started && started !== clock.started &&
        progress.status === 'interrupted' && progress.elapsed_seconds === 0;
      if (!clock || rewind) {
        clock = { seconds, started, terminal: progress.status === 'complete' };
      } else if (!clock.terminal) {
        clock = {
          seconds: Math.max(clock.seconds, seconds),
          started: started || clock.started,
          terminal: progress.status === 'complete',
        };
      }
      this.runs.set(runId, clock);
    }
    if (paperId) this.link(runId, paperId);
    return clock?.seconds ?? 0;
  }

  link(runId: string, paperId: string): void {
    const clock = this.runs.get(runId);
    if (clock) this.papers.set(paperId, Math.max(this.papers.get(paperId) ?? 0, clock.seconds));
  }

  saved(paperId: string, persisted: number | undefined): number {
    const seconds = Math.max(this.papers.get(paperId) ?? 0, duration(persisted));
    this.papers.set(paperId, seconds);
    return seconds;
  }
}

/** Do not expose internal transport/process prose in the lightweight activity line. */
export function scoringActivityLabel(detail?: string | null): string {
  const value = detail?.toLowerCase() ?? '';
  if (value.includes('lock')) return 'Waiting';
  if (value.includes('saving') || value.includes('persist')) return 'Saving';
  if (value.includes('receiving') || value.includes('stream')) return 'Receiving';
  if (value.includes('checking') || value.includes('connection')) return 'Checking';
  if (value.includes('preparing')) return 'Preparing';
  if (value.includes('waiting')) return 'Waiting';
  if (value.includes('retry')) return 'Retrying';
  return 'Evaluating';
}
