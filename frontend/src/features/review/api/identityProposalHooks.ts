/**
 * Identity queue hooks.
 *
 * The queue is the `identity` review type: `GET reviews?type=identity&status=…&proposalKind=…`,
 * paged server-side (both filters apply in the search projection). A decision posts to the
 * shared decision route with a fresh Idempotency-Key, carrying the generic verb and the
 * structured `identityDecision`; the entities domain applies it after a signed re-read.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import {
  api,
  ApiError,
  createQueryKeys,
  createResourceHooks,
  type ApiResponse,
} from '@/shared/api';
import type {
  DecisionResult,
  IdentityProposalDecisionInput,
  IdentityProposalFilters,
  Review,
} from '../types/review';
import { pruneProposalDecision, verbForProposalDecision } from '../utils/identity-logic';
import { reviewKeys } from './reviewKeys';
import { newIdempotencyKey } from './workspaceHooks';

/** Items per page of the identity queue. */
export const IDENTITY_QUEUE_PAGE_SIZE = 25;

/** Same `reviews` root as the review keys, so a decision anywhere refreshes the queue. */
const identityProposalKeys = createQueryKeys<IdentityProposalFilters>('reviews');

const identityProposalHooks = createResourceHooks<
  Review,
  unknown,
  unknown,
  IdentityProposalFilters
>({
  name: 'IdentityProposal',
  basePath: 'reviews',
  keys: identityProposalKeys,
  keyField: 'reviewId',
  // The projection lags DynamoDB slightly; keep the queue fresh.
  staleTime: 15 * 1000,
});

/** One infinite list of identity items for the given status and kind. */
export function useIdentityProposals(filters: Omit<IdentityProposalFilters, 'type'>) {
  return identityProposalHooks.useInfiniteList(
    { type: 'identity', ...filters },
    { pageSize: IDENTITY_QUEUE_PAGE_SIZE }
  );
}

/** Decide one identity item. Invalidates the queue and the item's detail on success. */
export function useDecideIdentityProposal(reviewId: string) {
  const qc = useQueryClient();
  return useMutation<DecisionResult, ApiError, IdentityProposalDecisionInput>({
    mutationFn: async (input) => {
      const decision = pruneProposalDecision(input);
      const response = await api.post<ApiResponse<DecisionResult> | DecisionResult>(
        `reviews/${reviewId}/decision`,
        { decision: verbForProposalDecision(decision.decision), identityDecision: decision },
        { headers: { 'Idempotency-Key': newIdempotencyKey() } }
      );
      return 'data' in (response as ApiResponse<DecisionResult>)
        ? (response as ApiResponse<DecisionResult>).data
        : (response as DecisionResult);
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: reviewKeys.all });
    },
  });
}
