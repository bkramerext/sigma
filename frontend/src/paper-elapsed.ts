/** Presentation-only elapsed projection. Server cumulative receipts, not
 * stage durations or browser wall clocks, are the timing source. */
type Timing = { started_at?: string; elapsed_seconds?: number; status?: string; stage?: string };
type Clock = { seconds: number; started: number; terminal: boolean };

function duration(value: number | undefined): number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : 0;
}

export class PaperElapsedProjection {
  private runs = new Map<string, Clock>();
  private papers = new Map<string, { seconds: number; terminal: boolean }>();

  observe(runId: string, progress: Timing | null | undefined, paperId?: string | null): number {
    let clock = this.runs.get(runId);
    if (progress && typeof progress.elapsed_seconds === 'number' && Number.isFinite(progress.elapsed_seconds)) {
      const seconds = duration(progress.elapsed_seconds);
      const timestamp = Date.parse(progress.started_at ?? '');
      const started = Number.isFinite(timestamp) ? timestamp : clock?.started ?? 0;
      const stale = clock && started < clock.started;
      // Only a strictly newer durable rewind resets this run. Delayed zero
      // receipts from an old attempt cannot reset a newer active attempt.
      const rewind = clock && started > clock.started &&
        progress.status === 'interrupted' && seconds === 0;
      const terminal = progress.status === 'complete';
      if (!stale) {
        if (!clock || rewind) {
          clock = { seconds, started, terminal };
        } else if (!clock.terminal || started > clock.started) {
          // The frozen terminal receipt is authoritative, even if an old
          // server or a wall-clock correction briefly inflated a live sample.
          clock = { seconds: terminal ? seconds : Math.max(clock.seconds, seconds), started, terminal };
        }
        this.runs.set(runId, clock);
      }
    }
    if (paperId) this.link(runId, paperId);
    return clock?.seconds ?? 0;
  }

  link(runId: string, paperId: string): void {
    const clock = this.runs.get(runId);
    const prior = this.papers.get(paperId);
    if (clock && (!prior?.terminal || clock.terminal)) {
      this.papers.set(paperId, { seconds: clock.terminal ? clock.seconds : Math.max(prior?.seconds ?? 0, clock.seconds), terminal: clock.terminal });
    }
  }

  saved(paperId: string, persisted: number | undefined): number {
    const prior = this.papers.get(paperId);
    const seconds = prior?.terminal ? Math.max(prior.seconds, duration(persisted)) : Math.max(prior?.seconds ?? 0, duration(persisted));
    this.papers.set(paperId, { seconds, terminal: prior?.terminal ?? false });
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
