/**
 * Per-user, per-Space preferences (`/me/spaces/{spaceId}/prefs`).
 *
 * One item per key, free-form JSON (16 KB per item, 200 items per user and Space; the server
 * refuses more). Two rules shape the hooks:
 *
 * - A failed read is an error, never an empty value. An item that is not there (404) is a
 *   normal "absent": `exists` is false and `value` is undefined, with no error.
 * - The shell keeps the last-used Space under the reserved Space id `shell`.
 *
 * A tenant switch clears every query cache (`useTenantSwitch`), so keys carry no tenant.
 */
import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { api, ApiError, createQueryKeys } from '@/shared/api';
import type { ApiListResponse, ApiResponse } from '@/shared/api/types';
import { SHELL_SPACE_ID } from '@/authorization/utils/spaceAccess';
import { logger } from '@/utils/logger';

/** The key the shell stores the last-used Space under, inside the `shell` Space id. */
export const LAST_SPACE_KEY = 'last-space';

/** The server's page maximum; at 200 items per Space a full list is two pages. */
const PAGE_SIZE = 100;

interface StoredItem<T> {
  spaceId?: string;
  key: string;
  value: T;
  updatedAt?: string;
}

export interface SpacePreferenceItem<T> {
  key: string;
  value: T;
}

const keys = createQueryKeys<Record<string, unknown>>('space-preferences');
const itemKey = (spaceId: string, key: string) => [...keys.all, 'item', spaceId, key] as const;
const listKey = (spaceId: string, prefix: string) =>
  [...keys.all, 'list', spaceId, prefix] as const;

const itemPath = (spaceId: string, key: string) =>
  `me/spaces/${encodeURIComponent(spaceId)}/prefs/${encodeURIComponent(key)}`;

/** A missing item is a normal answer here: the client throws it but does not log it as an error. */
const ABSENT_IS_NORMAL = { expectedStatuses: [404] } as const;

const isMissing = (error: unknown) => error instanceof ApiError && error.status === 404;

export type Read<T> = { exists: true; value: T } | { exists: false };

/** One item. 404 is the only failure read as "absent"; everything else rejects. */
async function readItem<T>(spaceId: string, key: string): Promise<Read<T>> {
  try {
    const response = await api.get<ApiResponse<StoredItem<T>>>(
      itemPath(spaceId, key),
      ABSENT_IS_NORMAL
    );
    return { exists: true, value: response.data.value };
  } catch (error) {
    if (isMissing(error)) return { exists: false };
    throw error;
  }
}

/**
 * One item read from the server NOW, whatever the cache holds, for a read-modify-write that must
 * start from the newest value. The cache takes the answer. A 404 is "absent"; any other failure
 * rejects, so nothing is written over an item that could not be read.
 */
export async function readSpacePreferenceFresh<T>(
  queryClient: QueryClient,
  spaceId: string,
  key: string
): Promise<Read<T>> {
  // Not `fetchQuery`: a failed read would put the observed query in error and switch every
  // reader of the item off. A failure here only rejects; the cache changes on success only.
  const read = await readItem<T>(spaceId, key);
  queryClient.setQueryData(itemKey(spaceId, key), read);
  return read;
}

/**
 * Read, write and delete one preference.
 *
 * `set` and `remove` reject when the server refuses (too large, too many items, offline), so
 * the caller decides what to show.
 */
export function useSpacePreference<T>(spaceId: string, key: string) {
  const queryClient = useQueryClient();
  const query = useQuery<Read<T>, Error>({
    queryKey: itemKey(spaceId, key),
    queryFn: () => readItem<T>(spaceId, key),
    staleTime: 30 * 1000,
  });

  const invalidateList = () =>
    queryClient.invalidateQueries({ queryKey: [...keys.all, 'list', spaceId] });

  const write = useMutation<void, Error, T>({
    mutationFn: async (value) => {
      await api.put<ApiResponse<StoredItem<T>>>(itemPath(spaceId, key), { value });
    },
    onSuccess: (_data, value) => {
      const next: Read<T> = { exists: true, value };
      queryClient.setQueryData(itemKey(spaceId, key), next);
      void invalidateList();
    },
  });

  const erase = useMutation<void, Error, void>({
    mutationFn: async () => {
      try {
        await api.delete(itemPath(spaceId, key), undefined, ABSENT_IS_NORMAL);
      } catch (error) {
        if (!isMissing(error)) throw error;
      }
    },
    onSuccess: () => {
      const next: Read<T> = { exists: false };
      queryClient.setQueryData(itemKey(spaceId, key), next);
      void invalidateList();
    },
  });

  const data = query.data;
  return {
    value: data?.exists ? data.value : undefined,
    exists: data?.exists === true,
    isLoading: query.isLoading,
    isError: query.isError,
    error: query.error,
    set: write.mutateAsync,
    remove: () => erase.mutateAsync(),
  };
}

/**
 * Delete any one item of a Space by key, for a caller that holds no hook for that key (the
 * Agents Space deletes a session's item when the user deletes the session). An absent item is
 * not an error. Rejects on any other failure.
 */
export function useDeleteSpacePreference(spaceId: string) {
  const queryClient = useQueryClient();
  return async (key: string): Promise<void> => {
    try {
      await api.delete(itemPath(spaceId, key), undefined, ABSENT_IS_NORMAL);
    } catch (error) {
      if (!isMissing(error)) throw error;
    }
    const next: Read<unknown> = { exists: false };
    queryClient.setQueryData(itemKey(spaceId, key), next);
    void queryClient.invalidateQueries({ queryKey: [...keys.all, 'list', spaceId] });
  };
}

/**
 * Every item of a Space whose key starts with `prefix`, all pages. A failure on any page is an
 * error for the whole list: a short list that looks complete would be worse.
 */
export function useSpacePreferences<T>(spaceId: string, prefix = '') {
  const query = useQuery<SpacePreferenceItem<T>[], Error>({
    queryKey: listKey(spaceId, prefix),
    queryFn: async () => {
      const items: SpacePreferenceItem<T>[] = [];
      let cursor: string | null = null;
      do {
        const path = `me/spaces/${encodeURIComponent(spaceId)}/prefs?prefix=${encodeURIComponent(prefix)}&pageSize=${PAGE_SIZE}${
          cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''
        }`;
        const response: ApiListResponse<StoredItem<T>> = await api.get(path);
        items.push(...response.data.items.map(({ key, value }) => ({ key, value })));
        cursor = response.data.pagination.hasMore ? response.data.pagination.nextCursor : null;
      } while (cursor);
      return items;
    },
    staleTime: 30 * 1000,
  });
  return {
    items: query.data,
    isLoading: query.isLoading,
    isError: query.isError,
    error: query.error,
  };
}

/**
 * Write one item for a caller that holds no hook for it (the place recorder, which lives above
 * every Space). The cached item changes and the lists of that Space are read again. Rejects when
 * the server refuses.
 */
export async function storeSpacePreference<T>(
  queryClient: QueryClient,
  spaceId: string,
  key: string,
  value: T
): Promise<void> {
  await api.put<ApiResponse<StoredItem<T>>>(itemPath(spaceId, key), { value });
  const next: Read<T> = { exists: true, value };
  queryClient.setQueryData(itemKey(spaceId, key), next);
  void queryClient.invalidateQueries({ queryKey: [...keys.all, 'list', spaceId] });
}

/** The shell's last-used Space id, stored under the reserved Space id. */
export function useLastUsedSpace() {
  return useSpacePreference<string>(SHELL_SPACE_ID, LAST_SPACE_KEY);
}

/** The last-used Space as the cache holds it now; null when unread, absent or not a string. */
export function peekLastUsedSpace(queryClient: QueryClient): string | null {
  const held = queryClient.getQueryData<Read<string>>(itemKey(SHELL_SPACE_ID, LAST_SPACE_KEY));
  return held?.exists && typeof held.value === 'string' ? held.value : null;
}

/**
 * Remember `spaceId` as the last-used Space. The cached value changes at once, so the landing
 * rule and the launcher never show the previous Space while the write is on its way; the write
 * itself is fire and forget. A failed write is logged and never shown, because it must not get
 * in the way of opening a Space, and the cached value is re-read so it shows what the server
 * holds. Called from `SpaceRoute` and the Console frame, the places that know the open Space.
 */
export function rememberLastSpace(queryClient: QueryClient, spaceId: string): void {
  const key = itemKey(SHELL_SPACE_ID, LAST_SPACE_KEY);
  const current = queryClient.getQueryData<Read<string>>(key);
  if (current?.exists && current.value === spaceId) return;
  const next: Read<string> = { exists: true, value: spaceId };
  // A read still on its way would bring back the previous Space: stop it, keeping the cache.
  void queryClient.cancelQueries({ queryKey: key }, { revert: false });
  queryClient.setQueryData(key, next);
  api.put(itemPath(SHELL_SPACE_ID, LAST_SPACE_KEY), { value: spaceId }).catch((error: unknown) => {
    logger.warn('Could not remember the last-used Space', { error });
    void queryClient.invalidateQueries({ queryKey: key });
  });
}
