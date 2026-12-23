/**
 * Small request helpers shared by the route-group files.
 *
 * Paths have no leading slash (`api` prefixes the base URL). A ref key contains `#`, so it is
 * percent-encoded wherever it sits in a path.
 */

import { api, type ApiListResponse, type ApiResponse } from '@/shared/api';
import type { CursorListPage } from '@/shared/api/useCursorInfiniteList';

export type QueryValue = string | number | boolean | undefined | null;

/** `?a=1&b=2`, skipping empty values. Empty string when nothing is set. */
export function queryString(params: Record<string, QueryValue>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}

export const encodeRefKey = (refKey: string): string => encodeURIComponent(refKey);

/** GET one envelope and return its `data`. */
export async function getData<T>(
  path: string,
  signal?: AbortSignal,
  expectedStatuses?: readonly number[]
): Promise<T> {
  const response = await api.get<ApiResponse<T>>(path, { signal, expectedStatuses });
  return response.data;
}

export async function sendData<T>(
  method: 'post' | 'put' | 'patch' | 'delete',
  path: string,
  body?: unknown
): Promise<T> {
  const response =
    method === 'delete'
      ? await api.delete<ApiResponse<T>>(path)
      : await api[method]<ApiResponse<T>>(path, body);
  return response.data;
}

/** One page of a cursor list: `limit` and `cursor` are what the Collections routes read. */
export function fetchPage<T>(
  path: string,
  params: Record<string, QueryValue>,
  cursor?: string
): Promise<CursorListPage<T>> {
  return api.get<ApiListResponse<T>>(`${path}${queryString({ ...params, cursor })}`);
}
