/**
 * useReviewDetail — fetches a single review by id via the real API.
 *
 * The rich review workspace (viewers, annotations, decision panel) comes later;
 * for wave 1 this hook simply proxies the `reviews/{id}` detail query so the
 * detail route can render a minimal shell. TanStack Query owns the state.
 */

import { useReview } from '../api';

export function useReviewDetail(reviewId: string | undefined) {
  return useReview(reviewId ?? undefined);
}
