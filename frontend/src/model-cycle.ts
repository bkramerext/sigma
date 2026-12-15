import { eligibleModels, type Catalog, type Model } from './provider-ui-contract';

const costTier = (model: Model) => /^[$]{1,3}$/.test(model.relative_cost ?? '')
  ? (model.relative_cost?.length ?? 0) : Number.POSITIVE_INFINITY;

/** Descend by increasing-cost catalog order. The sole upward step is the wrap.
 * Reuse this for both Primary and Secondary; the caller remains responsible
 * for the existing higher-cost confirmation and saved-PMT authorization.
 */
export function nextLowerCostModel(catalog: Catalog, selectedModelId: string | null): Model | null {
  const available = eligibleModels(catalog).sort((a, b) =>
    costTier(a) - costTier(b) || a.label.localeCompare(b.label));
  const index = available.findIndex(model => model.id === selectedModelId);
  return index >= 0 && available.length > 1
    ? available[(index - 1 + available.length) % available.length] : null;
}
