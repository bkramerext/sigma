/**
 * Present durable scientific exhaustion decisions without inferring a cause
 * or historical ceiling from current settings, titles, or missing calls.
 */
type Row = Record<string, unknown>;
type Session = {
  id: string;
  project_id?: string;
  session_number: number;
  events: readonly unknown[];
  artifacts: readonly unknown[];
};
export type ScientificExhaustion = {
  key: string;
  strategyId: string;
  turn: number;
  detail: string;
  legacy: boolean;
};
type SeenStorage = Pick<Storage, 'getItem' | 'setItem'>;

function row(value: unknown): Row | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Row : null;
}
function nonempty(value: unknown): value is string {
  return typeof value === 'string' && !!value.trim();
}
function positiveInt(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0;
}

function canonical(event: Row): ScientificExhaustion | null {
  const saved = row(event.scientific_exhaustion);
  if (event.kind !== 'iteration.exhausted' || !positiveInt(event.sequence) || !saved
      || saved.reason_code !== 'exhausted' || !nonempty(saved.strategy_id)
      || !nonempty(saved.strategy_title) || !positiveInt(saved.completed_turns)
      || !positiveInt(saved.configured_turn_limit)
      || saved.completed_turns >= saved.configured_turn_limit || !nonempty(saved.reason)) return null;
  return {
    key: JSON.stringify([event.sequence, saved.strategy_id]),
    strategyId: saved.strategy_id,
    turn: saved.completed_turns,
    detail: saved.strategy_title + ' · ' + saved.completed_turns + ' of '
      + saved.configured_turn_limit + ' completed turns. ' + saved.reason,
    legacy: false,
  };
}

export function scientificExhaustionTransitions(session: Session): ScientificExhaustion[] {
  // Immutable sequence is the identity. Conflicting sequence claims fail closed.
  const bySequence = new Map<number, ScientificExhaustion | null>();
  for (const raw of session.events) {
    const event = row(raw);
    if (!event || !positiveInt(event.sequence)) continue;
    const warning = canonical(event);
    if (!bySequence.has(event.sequence)) bySequence.set(event.sequence, warning);
    else if (JSON.stringify(bySequence.get(event.sequence)) !== JSON.stringify(warning))
      bySequence.set(event.sequence, null);
  }
  return [...bySequence.entries()].sort(([a], [b]) => a - b)
    .flatMap(([, warning]) => warning ? [warning] : []);
}

export function scientificExhaustionHistory(session: Session): ScientificExhaustion[] {
  const transitions = scientificExhaustionTransitions(session);
  const represented = new Set(transitions.map(w => JSON.stringify([w.strategyId, w.turn])));
  const history = [...transitions];
  const ids = new Map<string, number>();
  for (const raw of session.artifacts) {
    const artifact = row(raw);
    if (artifact && nonempty(artifact.id)) ids.set(artifact.id, (ids.get(artifact.id) ?? 0) + 1);
  }
  for (const raw of session.artifacts) {
    const artifact = row(raw);
    const schedule = row(artifact?.adaptive_schedule);
    const description = row(schedule?.reopening)?.description;
    if (!artifact || !schedule || !nonempty(artifact.id) || ids.get(artifact.id) !== 1
        || artifact.session_id !== session.id || artifact.project_id !== session.project_id
        || !nonempty(artifact.strategy_id) || !nonempty(artifact.strategy_title)
        || !positiveInt(artifact.strategy_cycle) || schedule.version !== 'adaptive-schedule-v1'
        || schedule.state !== 'exhausted' || schedule.reason !== 'exhausted'
        || schedule.redistribution !== false || schedule.cycle !== artifact.strategy_cycle
        || !Array.isArray(schedule.basis_step_ids) || schedule.basis_step_ids.length !== 2
        || !schedule.basis_step_ids.every(nonempty) || new Set(schedule.basis_step_ids).size !== 2
        || !nonempty(description)) continue;
    const slot = JSON.stringify([artifact.strategy_id, artifact.strategy_cycle]);
    if (represented.has(slot)) continue;
    represented.add(slot);
    history.push({
      key: 'legacy:' + artifact.id,
      strategyId: artifact.strategy_id,
      turn: artifact.strategy_cycle,
      detail: artifact.strategy_title + ' · Recorded at turn ' + artifact.strategy_cycle
        + ' (original configured limit unavailable). No feasible next opportunity; saved research remains unverified. '
        + description,
      legacy: true,
    });
  }
  return history;
}

/** Store only event identities, never research text. The initial historical
 * snapshot seeds a silent baseline; later transitions survive reloads.
 */
export class ScientificExhaustionObserver {
  private readonly seen = new Map<string, Set<string>>();

  observe(projectId: string, session: Session, storage?: SeenStorage): ScientificExhaustion[] {
    if (!nonempty(projectId) || session.project_id !== projectId || !nonempty(session.id)) return [];
    const storageKey = 'sigma.scientificExhaustionSeen:' + JSON.stringify([projectId, session.id]);
    const memory = this.seen.get(storageKey);
    let stored: string[] | null = null;
    try {
      const raw: unknown = JSON.parse(storage?.getItem(storageKey) ?? 'null');
      if (Array.isArray(raw) && raw.every(nonempty)) stored = raw;
    } catch { /* Blocked or corrupt storage cannot authorize historical replay. */ }
    const known = memory !== undefined || stored !== null;
    const seen = new Set([...(memory ?? []), ...(stored ?? [])]);
    const transitions = scientificExhaustionTransitions(session);
    const fresh = known ? transitions.filter(warning => !seen.has(warning.key)) : [];
    for (const warning of transitions) seen.add(warning.key);
    this.seen.set(storageKey, seen);
    if (!stored || stored.length !== seen.size || stored.some(key => !seen.has(key))) {
      try { storage?.setItem(storageKey, JSON.stringify([...seen])); }
      catch { /* In-memory dedup still works; a fresh reload seeds history silently. */ }
    }
    return fresh;
  }
}
