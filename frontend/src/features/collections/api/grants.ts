/** Grant hooks: listing, put and remove a grant, inheritance, owner transfer, move preview. */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { ApiError } from '@/shared/api';
import type {
  Collection,
  Grant,
  GrantsListing,
  GranteeKind,
  MovePreview,
  PutGrantInput,
  RemovedGrant,
  ShareablePrincipals,
  TransferOwnerInput,
} from '../types';
import { collectionKeys } from './keys';
import { getData, queryString, sendData } from './http';
import { setCollectionData } from './collections';

/** Direct and inherited grants of a collection. */
export function useCollectionGrants(collectionId: string | null | undefined) {
  return useQuery<GrantsListing, ApiError>({
    queryKey: collectionKeys.grants(collectionId ?? ''),
    queryFn: ({ signal }) => getData<GrantsListing>(`collections/${collectionId}/grants`, signal),
    enabled: Boolean(collectionId),
    staleTime: 30 * 1000,
  });
}

/** The people picker: users and teams the caller may share with. */
export function useShareablePrincipals(options: { search?: string; enabled?: boolean } = {}) {
  return useQuery<ShareablePrincipals, ApiError>({
    queryKey: collectionKeys.shareablePrincipals(options.search),
    queryFn: ({ signal }) =>
      getData<ShareablePrincipals>(
        `collections/shareable-principals${queryString({ search: options.search })}`,
        signal
      ),
    enabled: options.enabled ?? true,
    staleTime: 60 * 1000,
  });
}

/** Who gains and loses access if the collection moved under `parentId`. */
export function useMovePreview(
  collectionId: string | null | undefined,
  parentId: string | null,
  options: { enabled?: boolean } = {}
) {
  return useQuery<MovePreview, ApiError>({
    queryKey: collectionKeys.movePreview(collectionId ?? '', parentId),
    queryFn: ({ signal }) =>
      getData<MovePreview>(
        `collections/${collectionId}/move-preview${queryString({ parentId })}`,
        signal
      ),
    enabled: Boolean(collectionId) && (options.enabled ?? true),
    staleTime: 0,
  });
}

/** A grant changes this collection's `shareCount` and every descendant's access. */
function useInvalidateAfterGrantChange() {
  const queryClient = useQueryClient();
  return (collectionId: string) =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: collectionKeys.grants(collectionId) }),
      queryClient.invalidateQueries({ queryKey: collectionKeys.detail(collectionId) }),
      queryClient.invalidateQueries({ queryKey: collectionKeys.lists() }),
    ]);
}

export function usePutGrant() {
  const invalidate = useInvalidateAfterGrantChange();
  return useMutation<
    Grant,
    ApiError,
    { collectionId: string; granteeKind: GranteeKind; granteeId: string; data: PutGrantInput }
  >({
    mutationFn: ({ collectionId, granteeKind, granteeId, data }) =>
      sendData<Grant>(
        'put',
        `collections/${collectionId}/grants/${granteeKind}/${encodeURIComponent(granteeId)}`,
        data
      ),
    onSuccess: (_grant, { collectionId }) => invalidate(collectionId),
  });
}

export function useRemoveGrant() {
  const invalidate = useInvalidateAfterGrantChange();
  return useMutation<
    RemovedGrant,
    ApiError,
    { collectionId: string; granteeKind: GranteeKind; granteeId: string }
  >({
    mutationFn: ({ collectionId, granteeKind, granteeId }) =>
      sendData<RemovedGrant>(
        'delete',
        `collections/${collectionId}/grants/${granteeKind}/${encodeURIComponent(granteeId)}`
      ),
    onSuccess: (_removed, { collectionId }) => invalidate(collectionId),
  });
}

/** Stop or resume inheriting the parent's grants. */
export function useSetInheritance() {
  const queryClient = useQueryClient();
  const invalidate = useInvalidateAfterGrantChange();
  return useMutation<Collection, ApiError, { collectionId: string; inherit: boolean }>({
    mutationFn: ({ collectionId, inherit }) =>
      sendData<Collection>('put', `collections/${collectionId}/inheritance`, { inherit }),
    onSuccess: async (collection, { collectionId }) => {
      setCollectionData(queryClient, collection.id, collection);
      await invalidate(collectionId);
    },
  });
}

/** Transfer ownership. Allowed to the owner, the owning team's admin and a tenant admin. */
export function useTransferOwner() {
  const queryClient = useQueryClient();
  const invalidate = useInvalidateAfterGrantChange();
  return useMutation<Collection, ApiError, { collectionId: string; data: TransferOwnerInput }>({
    mutationFn: ({ collectionId, data }) =>
      sendData<Collection>('put', `collections/${collectionId}/owner`, data),
    onSuccess: async (collection, { collectionId }) => {
      setCollectionData(queryClient, collection.id, collection);
      await invalidate(collectionId);
    },
  });
}
