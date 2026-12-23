import { z } from 'zod';
import { ASSET_BROWSE_SORT_FIELDS, type AssetBrowseSortField } from '@/features/assets/api/browse';

/**
 * The page's order lives in the ADDRESS, not the shared card preference, so the assets
 * page can default to newest-first without changing the sort of collections or search,
 * and a sorted view is shareable. Both keys are optional: a bare `/assets` link is the
 * default order. Read by Console's route and by Library.
 */
export const assetsSearchSchema = z.object({
  sort: z
    .enum(ASSET_BROWSE_SORT_FIELDS as [AssetBrowseSortField, ...AssetBrowseSortField[]])
    .optional()
    .catch(undefined),
  order: z.enum(['asc', 'desc']).optional().catch(undefined),
  /** Forwarded to the server as `q`, narrowing the browse by keyword. */
  q: z.string().optional().catch(undefined),
});
