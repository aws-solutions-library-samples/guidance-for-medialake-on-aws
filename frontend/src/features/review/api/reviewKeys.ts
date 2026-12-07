/**
 * Query-key factory for the Review feature.
 *
 * Owns the `reviews` resource keys (the single source of truth for this
 * feature) plus custom sub-keys for queues, filters, their contents and review
 * types. TanStack Query owns all server state.
 */

import { createQueryKeys } from '@/shared/api';
import type { ReviewFilters } from '../types/review';

/** Base CRUD/list keys for the `reviews` resource. */
export const reviewKeys = createQueryKeys<ReviewFilters>('reviews');

/** Custom keys for the queue/types/next surfaces (not part of the CRUD set). */
export const reviewCustomKeys = {
  /** Queues the caller can see (with advisory counts). */
  queues: () => [...reviewKeys.all, 'queues'] as const,
  /** Every queue-contents query, for invalidation. */
  queueContentsAll: () => [...reviewKeys.all, 'queue'] as const,
  /** Contents of one queue (all, waiting or assigned), paginated. */
  queueContents: (queueId: string, assigned: string) =>
    [...reviewKeys.all, 'queue', queueId, assigned] as const,
  /** Saved filters (system, shared and the caller's own). */
  filters: () => [...reviewKeys.all, 'filters'] as const,
  /** Every filter-contents query, for invalidation. */
  filterContentsAll: () => [...reviewKeys.all, 'filter'] as const,
  /** Reviews a filter matches, with free-text search. */
  filterContents: (filterId: string, q: string | null) =>
    [...reviewKeys.all, 'filter', filterId, q ?? ''] as const,
  /** Requested-by-me listing with its meta.summary. */
  requestedByMe: (filters: ReviewFilters) =>
    [...reviewKeys.all, 'requested-by-me', filters] as const,
  /** People + teams directory for pickers and labels. */
  directory: () => [...reviewKeys.all, 'directory'] as const,
  /** Review types list. */
  types: () => [...reviewKeys.all, 'types'] as const,
  /** Annotations for a review (optionally scoped to a revision cycle). */
  annotations: (reviewId: string, revisionCycle?: number) =>
    [...reviewKeys.detail(reviewId), 'annotations', revisionCycle ?? 'all'] as const,
  /** Comment thread on an annotation. */
  comments: (reviewId: string, annotationId: string) =>
    [...reviewKeys.detail(reviewId), 'annotations', annotationId, 'comments'] as const,
};

/**
 * Base CRUD keys for the `reviews/types` admin resource. Distinct root
 * from `reviewKeys` so type-admin list/detail caches invalidate independently
 * of the review aggregate caches.
 */
export const reviewTypeKeys = createQueryKeys('reviews-types');
