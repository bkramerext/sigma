import type { Effort, Model } from './provider-ui-contract';

const costTier = (model: Model) => /^[$]{1,3}$/.test(model.relative_cost ?? '')
  ? (model.relative_cost?.length ?? 0) : Number.POSITIVE_INFINITY;

/** Ascend by cost, wrapping to the lowest eligible model. */
export function nextHigherCostModel(eligible: readonly Model[], selectedModelId: string | null): Model | null {
  const available = [...eligible].sort((a, b) =>
    costTier(a) - costTier(b) || a.label.localeCompare(b.label));
  const index = available.findIndex(model => model.id === selectedModelId);
  return index >= 0 && available.length > 1
    ? available[(index + 1) % available.length] : null;
}

/** Use the provider's supported efforts only. Known strengths ascend;
 * unfamiliar effort IDs retain their catalog order. */
export function nextHigherThinking(efforts: readonly Effort[], selectedThinkingId: string | null): Effort | null {
  const order = ['none', 'instant', 'minimal', 'low', 'medium', 'high', 'xhigh', 'extra_high', 'max', 'pro'];
  const rank = (effort: Effort) => {
    const index = order.indexOf(effort.id.toLowerCase().replaceAll('-', '_'));
    return index < 0 ? order.length : index;
  };
  const available = [...efforts].sort((a, b) => rank(a) - rank(b));
  const index = available.findIndex(effort => effort.id === selectedThinkingId);
  return index >= 0 && available.length > 1 ? available[(index + 1) % available.length] : null;
}
