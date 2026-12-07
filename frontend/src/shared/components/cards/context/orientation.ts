/**
 * Context-derived card orientation.
 *
 * Orientation follows the screen context (entity + asset-bin surfaces are
 * horizontal), overridable per grid via CardConfigProvider's `orientation`
 * prop, and forced horizontal by the `list` view mode.
 *
 * Pure module — no React.
 */

import type { CardOrientation, CardScreenContext } from '../types';

export const CONTEXT_ORIENTATION: Record<CardScreenContext, CardOrientation> = {
  search: 'vertical',
  assets: 'vertical',
  collections: 'vertical',
  'collection-detail': 'vertical',
  entity: 'horizontal',
  // The entities LIST page's own grid ('entity' above is asset cards ON an
  // entity detail page — different surface, different orientation).
  entities: 'vertical',
  'dashboard-widget': 'vertical',
  picker: 'vertical',
  'asset-bin': 'horizontal',
  agent: 'vertical',
};

/** Resolve the effective orientation: explicit override beats the context map. */
export function resolveOrientation(
  context: CardScreenContext,
  override?: CardOrientation
): CardOrientation {
  return override ?? CONTEXT_ORIENTATION[context];
}
