/**
 * The Objects column of Sync History: processed out of the sync's own object
 * total, with errors apart.
 *
 * A failed object counts as processed (so the sync can finish), so the old
 * `processed / (processed + errors)` counted it twice: 300 objects with 300 errors
 * read "300 / 600".
 */
export function syncObjectCounts(stats: Record<string, number | undefined>): {
  processed: number;
  total: number;
  errors: number;
} {
  const processed = stats.objectsProcessed ?? 0;
  return {
    processed,
    total: stats.objectsTotal || processed,
    errors: stats.errors ?? 0,
  };
}
