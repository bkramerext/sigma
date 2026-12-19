import type { Model } from './provider-ui-contract';

const terminalTier = /(?:\((\${1,3})\)|(\${1,3}))\s*$/;
const relativeTier = (model: Model) => model.relative_cost && /^\${1,3}$/.test(model.relative_cost) ? model.relative_cost : '';

/** The catalog label may already contain a cost tier, including parentheses. */
export function modelDisplayLabel(model: Model): string {
  const cost = relativeTier(model);
  return cost && !terminalTier.test(model.label) ? model.label + ' · ' + cost : model.label;
}

/** Remove only the redundant cost-tier description, retaining model identity. */
export function compactModelName(model: Model): string {
  return model.label.replace(/\s*·\s*[^·]*\(\${1,3}\)\s*$/, '')
    .replace(/\s*(?:·\s*)?\(\${1,3}\)\s*$/, '')
    .replace(/\s*(?:·\s*)?\${1,3}\s*$/, '').trim();
}
export function shortModelPillModel(model: Model): string {
  const embedded = terminalTier.exec(model.label);
  const tier = relativeTier(model) || embedded?.[1] || embedded?.[2] || '';
  // The provider already occupies the first line: move Gemini's version after its name.
  const name = compactModelName(model).replace(/^Gemini\s+(\d+(?:\.\d+)*)\s+(.+)$/i, '$2 $1');
  return name + (tier ? ' ' + tier : '');
}
export function shortModelPillLine(model: Model, thinking: string, mode?: string): string {
  return shortModelPillModel(model) + ' · ' + thinking + (mode === 'pro' ? ' · Pro' : '');
}
export function pillWidthCandidates(models: readonly Model[], includePro: boolean): string[] {
  return models.flatMap(model => model.efforts.flatMap(effort => [
    shortModelPillLine(model, effort.label),
    ...(includePro ? [shortModelPillLine(model, effort.label, 'pro')] : []),
  ]));
}
