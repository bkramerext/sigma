import type { Model } from './provider-ui-contract';

/** Remove only the redundant cost-tier description, retaining model identity. */
export function compactModelName(model: Model): string {
  return model.label.replace(/\s*·\s*[^·]*\(\$+\)\s*$/, '').trim();
}
export function shortModelPillLine(model: Model, thinking: string, mode?: string): string {
  const cost = model.relative_cost && /^\$+$/.test(model.relative_cost) ? ' ' + model.relative_cost : '';
  return compactModelName(model) + cost + ' · ' + thinking + (mode === 'pro' ? ' · Pro' : '');
}
export function pillWidthCandidates(models: readonly Model[], includePro: boolean): string[] {
  return models.flatMap(model => model.efforts.flatMap(effort => [
    shortModelPillLine(model, effort.label),
    ...(includePro ? [shortModelPillLine(model, effort.label, 'pro')] : []),
  ]));
}
