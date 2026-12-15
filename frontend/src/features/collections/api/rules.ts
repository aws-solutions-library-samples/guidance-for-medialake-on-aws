/** Rule hooks: list, create, update, delete (keep or remove items), backfill, preview. */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { ApiError } from '@/shared/api';
import type {
  CollectionRule,
  CreateRuleInput,
  DeleteRuleItems,
  RulePreviewInput,
  RuleFieldCatalog,
  RulePreviewResult,
  RuleTarget,
  UpdateRuleInput,
} from '../types';
import { shouldRetryQuery } from '@/lib/queryClient';
import { collectionKeys } from './keys';
import { retryWhileSettingUp, settingUpDelay } from './newCollections';
import { getData, queryString, sendData } from './http';

/** How often a rule list refreshes while a rule is still working, in case realtime is down. */
export const RULES_POLL_MS = 5000;

/** The rules of a collection, each with its state (pending, backfilling, ready, failed). */
export function useCollectionRules(
  collectionId: string | null | undefined,
  options: { enabled?: boolean } = {}
) {
  return useQuery<CollectionRule[], ApiError>({
    queryKey: collectionKeys.rules(collectionId ?? ''),
    queryFn: async ({ signal }) =>
      (await getData<{ items: CollectionRule[] }>(`collections/${collectionId}/rules`, signal))
        .items,
    enabled: Boolean(collectionId) && (options.enabled ?? true),
    staleTime: 15 * 1000,
    retry: retryWhileSettingUp(collectionId, shouldRetryQuery),
    retryDelay: settingUpDelay,
    refetchInterval: (query) =>
      query.state.data?.some(
        (r) => r.state === 'pending' || r.state === 'backfilling' || r.state === 'deleting'
      )
        ? RULES_POLL_MS
        : false,
  });
}

/** The fields a rule may test for one target (`GET search/rule-fields`), with Search's limits. */
export function useRuleFields(target: RuleTarget, options: { enabled?: boolean } = {}) {
  return useQuery<RuleFieldCatalog, ApiError>({
    queryKey: collectionKeys.ruleFields(target),
    queryFn: ({ signal }) =>
      getData<RuleFieldCatalog>(`search/rule-fields${queryString({ target })}`, signal),
    enabled: options.enabled ?? true,
    // The catalog only changes with a deployment.
    staleTime: 10 * 60 * 1000,
  });
}

/** A rule change affects its state row and, once it backfills, the items and counts. */
function useInvalidateAfterRuleChange() {
  const queryClient = useQueryClient();
  return (collectionId: string) =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: collectionKeys.rules(collectionId) }),
      queryClient.invalidateQueries({ queryKey: collectionKeys.items(collectionId) }),
    ]);
}

export function useCreateRule() {
  const invalidate = useInvalidateAfterRuleChange();
  return useMutation<CollectionRule, ApiError, { collectionId: string; data: CreateRuleInput }>({
    mutationFn: ({ collectionId, data }) =>
      sendData<CollectionRule>('post', `collections/${collectionId}/rules`, data),
    onSuccess: (_rule, { collectionId }) => invalidate(collectionId),
  });
}

export function useUpdateRule() {
  const invalidate = useInvalidateAfterRuleChange();
  return useMutation<
    CollectionRule,
    ApiError,
    { collectionId: string; ruleId: string; data: UpdateRuleInput }
  >({
    mutationFn: ({ collectionId, ruleId, data }) =>
      sendData<CollectionRule>('patch', `collections/${collectionId}/rules/${ruleId}`, data),
    onSuccess: (_rule, { collectionId }) => invalidate(collectionId),
  });
}

/** Delete a rule and either keep the items it added (as manual) or remove them. */
export function useDeleteRule() {
  const invalidate = useInvalidateAfterRuleChange();
  return useMutation<
    CollectionRule,
    ApiError,
    { collectionId: string; ruleId: string; items: DeleteRuleItems }
  >({
    mutationFn: ({ collectionId, ruleId, items }) =>
      sendData<CollectionRule>(
        'delete',
        `collections/${collectionId}/rules/${ruleId}${queryString({ items })}`
      ),
    onSuccess: (_rule, { collectionId }) => invalidate(collectionId),
  });
}

/** "Sync now" and retry: run a new backfill for one rule. */
export function useBackfillRule() {
  const invalidate = useInvalidateAfterRuleChange();
  return useMutation<CollectionRule, ApiError, { collectionId: string; ruleId: string }>({
    mutationFn: ({ collectionId, ruleId }) =>
      sendData<CollectionRule>('post', `collections/${collectionId}/rules/${ruleId}/backfill`),
    onSuccess: (_rule, { collectionId }) => invalidate(collectionId),
  });
}

/** Ask Search what a document would match. Nothing is stored. */
export function usePreviewRule() {
  return useMutation<RulePreviewResult, ApiError, { collectionId: string; data: RulePreviewInput }>(
    {
      mutationFn: ({ collectionId, data }) =>
        sendData<RulePreviewResult>('post', `collections/${collectionId}/rules/preview`, data),
    }
  );
}
