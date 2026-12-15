/**
 * The one collection-types hook set (`collection-types`). It replaces the duplicate
 * `useCollectionTypes` that read `config/collection-types`.
 */

import { useQuery } from '@tanstack/react-query';
import { createResourceHooks, type ApiError } from '@/shared/api';
import type {
  CollectionType,
  CollectionTypeSchema,
  CreateCollectionTypeInput,
  UpdateCollectionTypeInput,
} from '../types';
import { getData } from './http';
import { collectionTypeKeys } from './keys';

const typeHooks = createResourceHooks<
  CollectionType,
  CreateCollectionTypeInput,
  UpdateCollectionTypeInput,
  Record<string, never>
>({
  name: 'CollectionType',
  basePath: 'collection-types',
  keys: collectionTypeKeys,
  keyField: 'typeId',
  updateMethod: 'patch',
  optimisticUpdates: false,
  staleTime: 5 * 60 * 1000,
});

export const useCollectionTypes = typeHooks.useList;
export const useCollectionType = typeHooks.useDetail;
export const useCreateCollectionType = typeHooks.useCreate;
/** Variables are `{ id: typeId, data }` where `data` carries `expectedVersion`. */
export const useUpdateCollectionType = typeHooks.useUpdate;
export const useDeleteCollectionType = typeHooks.useDelete;

/**
 * The compiled JSON Schema of a type's block, for rendering the metadata form. `major`
 * defaults to the type's current major; pass the collection's own to edit against the major
 * it was written with. A type with no block answers `schema: null`.
 */
export function useCollectionTypeSchema(typeId: string | null | undefined, major?: number | null) {
  return useQuery<CollectionTypeSchema, ApiError>({
    queryKey: [...collectionTypeKeys.detail(typeId ?? ''), 'schema', major ?? 'current'],
    queryFn: ({ signal }) =>
      getData<CollectionTypeSchema>(
        `collection-types/${encodeURIComponent(typeId ?? '')}/schema${
          major ? `?major=${major}` : ''
        }`,
        signal
      ),
    enabled: Boolean(typeId),
    staleTime: 60 * 1000,
  });
}
