/**
 * Identity queue hooks.
 *
 * The queue is the `identity` review type: `GET reviews?type=identity&status=…&proposalKind=…`,
 * paged server-side (both filters apply in the search projection). A decision posts to the
 * shared decision route with a fresh Idempotency-Key, carrying the generic verb and the
 * structured `identityDecision`; the entities domain applies it after a signed re-read.
 */

import { useMutation, useQueries, useQueryClient } from '@tanstack/react-query';
import {
  api,
  ApiError,
  createQueryKeys,
  createResourceHooks,
  type ApiListResponse,
  type ApiResponse,
} from '@/shared/api';
import type {
  DecisionResult,
  IdentityProposalDecisionInput,
  IdentityProposalFilters,
  IdentityProposalGroupCounts,
  Review,
} from '../types/review';
import { pruneProposalDecision, verbForProposalDecision } from '../utils/identity-logic';
import { IDENTITY_QUEUE_TABS, tabScope, type IdentityQueueTab } from '../utils/identity-screen';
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

/** The identity list envelope with its `meta.proposalGroups` extension. */
type IdentityListEnvelope = ApiListResponse<Review> & {
  meta?: { proposalGroups?: IdentityProposalGroupCounts };
};

/** Per tab, how many reviews each family holds; a tab's value is null with no counts. */
export type IdentityQueueCounts = Record<IdentityQueueTab, IdentityProposalGroupCounts | null>;

/**
 * How many identity reviews each tab holds, per family (`meta.proposalGroups`).
 *
 * The list computes the counts only when asked (`include=proposalGroups`), so the list
 * the reviewer pages never pays for them; this asks once per tab, for one item. A tab's
 * counts cover the whole tab, whichever family or kind the list is narrowed to, so the
 * filter keeps its numbers as the reviewer moves between families. They are advisory:
 * `null` when the search projection is down, and the tabs then show no number. Keyed
 * under the `reviews` root, so a decision or a claim refreshes them with the list.
 */
export function useIdentityQueueCounts(): IdentityQueueCounts {
  const results = useQueries({
    queries: IDENTITY_QUEUE_TABS.map((tab) => ({
      queryKey: [...identityProposalKeys.all, 'identity-tab-counts', tab],
      queryFn: async ({ signal }: { signal: AbortSignal }) => {
        const { status, assignee } = tabScope(tab);
        const params = new URLSearchParams({
          type: 'identity',
          pageSize: '1',
          include: 'proposalGroups',
        });
        if (status) params.set('status', status);
        if (assignee) params.set('assignee', assignee);
        const response = await api.get<IdentityListEnvelope>(`reviews?${params.toString()}`, {
          signal,
        });
        return response.meta?.proposalGroups ?? null;
      },
      staleTime: 15 * 1000,
      retry: false,
    })),
  });
  return Object.fromEntries(
    IDENTITY_QUEUE_TABS.map((tab, index) => [tab, results[index]?.data ?? null])
  ) as IdentityQueueCounts;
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
