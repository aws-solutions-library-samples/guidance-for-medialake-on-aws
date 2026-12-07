/**
 * useWidgetData Hook — DEPRECATED
 *
 * Individual widgets now fetch their own data via their respective API hooks
 * (useFavorites, useCollections, useExecutions, and the search API).
 * This file is kept for backward compatibility with the hooks barrel export.
 */
export function useWidgetData() {
  return {};
}
