import type { SearchPlan } from './types';

/**
 * Why a relevance list ENDS before the header's totals, or `null` when it does not.
 *
 * A relevance search orders a bounded window — each source's top matches, fused, with at most
 * N rows per asset — while the header counts every match. Seen on a test deployment: "2562 moments" over a
 * list of 77 rows, with nothing saying why the list stopped. This names the cut so the page can.
 *
 * Only the `materialized` regime has a window; a field-sorted keyword search pages without one.
 */
export function relevanceWindowEnd(
  plan: SearchPlan | undefined
): { perAsset: number | null } | null {
  if (plan?.pagination?.regime !== 'materialized') return null;
  const cutByRetrieval = (plan.channels ?? []).some(
    (c) => typeof c.total === 'number' && typeof c.documents === 'number' && c.total > c.documents
  );
  const grouped = plan.diversity?.rowsSuppressed ?? 0;
  if (!cutByRetrieval && grouped === 0) return null;
  return { perAsset: grouped > 0 ? (plan.diversity?.maxRowsPerAsset ?? null) : null };
}
