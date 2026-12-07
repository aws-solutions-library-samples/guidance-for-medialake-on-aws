import { createElement, type ReactNode } from 'react';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Entity } from '../../types';

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { get: vi.fn(), put: vi.fn(), patch: vi.fn(), post: vi.fn(), delete: vi.fn() },
  };
});
vi.mock('@/utils/logger', () => ({ logger: { error: vi.fn() } }));

import { api } from '@/shared/api';
import {
  bulkDeleteEntitiesWithResubmit,
  entityFacetsKey,
  entityKeys,
  pruneDeletedEntitiesFromCaches,
  useBulkDeleteEntities,
  useDeleteEntity,
  type BulkDeleteEntitiesResponse,
} from '../index';

function response(results: BulkDeleteEntitiesResponse['results']): BulkDeleteEntitiesResponse {
  return { deleted: 0, failed: 0, notAttempted: 0, results };
}

function entity(id: string): Entity {
  return { id, entityTypeId: 'person', name: id } as Entity;
}

beforeEach(() => vi.clearAllMocks());

describe('bulkDeleteEntitiesWithResubmit', () => {
  it('resubmits only progressing notAttempted ids and preserves order', async () => {
    const post = vi
      .fn()
      .mockResolvedValueOnce(
        response([
          { entityId: 'a', result: 'deleted' },
          { entityId: 'b', result: 'notAttempted' },
          { entityId: 'c', result: 'rejected' },
        ])
      )
      .mockResolvedValueOnce(response([{ entityId: 'b', result: 'notFound' }]));

    const result = await bulkDeleteEntitiesWithResubmit(['a', 'b', 'c'], post);

    expect(post).toHaveBeenNthCalledWith(2, ['b']);
    expect(result.results.map((item) => [item.entityId, item.result])).toEqual([
      ['a', 'deleted'],
      ['b', 'notFound'],
      ['c', 'rejected'],
    ]);
  });

  it('stops a no-progress round and retains every notAttempted id', async () => {
    const post = vi.fn(async (ids: string[]) =>
      response(ids.map((entityId) => ({ entityId, result: 'notAttempted' as const })))
    );

    const result = await bulkDeleteEntitiesWithResubmit(['a', 'b'], post);

    expect(post).toHaveBeenCalledTimes(1);
    expect(result.notAttempted).toBe(2);
  });

  it('caps progressing retries at four rounds', async () => {
    const post = vi.fn(async (ids: string[]) =>
      response([
        { entityId: ids[0], result: 'deleted' as const },
        ...ids.slice(1).map((entityId) => ({ entityId, result: 'notAttempted' as const })),
      ])
    );

    const result = await bulkDeleteEntitiesWithResubmit(['a', 'b', 'c', 'd', 'e'], post);

    expect(post).toHaveBeenCalledTimes(4);
    expect(result.results[result.results.length - 1]).toMatchObject({
      entityId: 'e',
      result: 'notAttempted',
    });
  });
});

describe('entity bulk-delete caches', () => {
  it('prunes list, infinite, q-search, rail, and detail caches in place', () => {
    const client = new QueryClient();
    const keep = entity('keep');
    const gone = entity('gone');
    client.setQueryData(entityKeys.list({}), [gone, keep]);
    client.setQueryData([...entityKeys.list({}), 'infinite'], {
      pages: [{ entities: [gone, keep], nextCursor: null }],
      pageParams: [null],
    });
    client.setQueryData(entityKeys.list({ q: 'go' }), [gone, keep]);
    client.setQueryData(['search', 'entity-rail', { q: 'go' }], [gone, keep]);
    client.setQueryData(entityKeys.detail('gone'), gone);

    pruneDeletedEntitiesFromCaches(client, ['gone']);

    expect(client.getQueryData(entityKeys.list({}))).toEqual([keep]);
    expect(
      client.getQueryData<{ pages: Array<{ entities: Entity[] }> }>([
        ...entityKeys.list({}),
        'infinite',
      ])?.pages[0].entities
    ).toEqual([keep]);
    expect(client.getQueryData(entityKeys.list({ q: 'go' }))).toEqual([keep]);
    expect(client.getQueryData(['search', 'entity-rail', { q: 'go' }])).toEqual([keep]);
    expect(client.getQueryData(entityKeys.detail('gone'))).toBeUndefined();
  });

  it('invalidates authoritative browse but not projection-backed q search', async () => {
    vi.mocked(api.post).mockResolvedValue({
      data: response([{ entityId: 'gone', result: 'deleted' }]),
    } as never);
    const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
    const browseKey = entityKeys.list({});
    const facetKey = entityFacetsKey('tenant-1');
    const searchKey = entityKeys.list({ q: 'gone' });
    client.setQueryData(browseKey, [entity('gone')]);
    client.setQueryData(facetKey, { total: 1, byType: [{ entityTypeId: 'person', count: 1 }] });
    client.setQueryData(searchKey, [entity('gone')]);
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children);
    const { result } = renderHook(() => useBulkDeleteEntities(), { wrapper });

    await act(async () => {
      await result.current.mutateAsync(['gone']);
    });

    expect(api.post).toHaveBeenCalledWith('entities/bulk/delete', { entityIds: ['gone'] });
    await waitFor(() => expect(client.getQueryState(browseKey)?.isInvalidated).toBe(true));
    expect(client.getQueryState(facetKey)?.isInvalidated).toBe(true);
    expect(client.getQueryState(searchKey)?.isInvalidated).toBe(false);
  });
});

describe('single entity delete caches', () => {
  it('prunes every entity projection and refetches only authoritative browse', async () => {
    vi.mocked(api.delete).mockResolvedValue(undefined as never);
    const client = new QueryClient({
      defaultOptions: {
        mutations: { retry: false },
        queries: { retry: false, staleTime: Infinity },
      },
    });
    const keep = entity('keep');
    const gone = entity('gone');
    const browseKey = entityKeys.list({});
    const facetKey = entityFacetsKey('tenant-1');
    const blankQueryBrowseKey = entityKeys.list({ q: '   ' });
    const queryKey = entityKeys.list({ q: 'gone' });
    const railKey = ['search', 'entity-rail', { q: 'gone' }] as const;
    const generalSearchKey = ['search', 'results', { q: 'gone' }] as const;
    const resolvedDetailKey = entityKeys.custom('detail', 'gone', 'resolved');
    client.setQueryData(browseKey, [gone, keep]);
    client.setQueryData(facetKey, { total: 2, byType: [{ entityTypeId: 'person', count: 2 }] });
    client.setQueryData(blankQueryBrowseKey, [gone, keep]);
    client.setQueryData(queryKey, [gone, keep]);
    client.setQueryData(railKey, [gone, keep]);
    client.setQueryData(generalSearchKey, { items: [gone, keep] });
    client.setQueryData(entityKeys.detail('gone'), gone);
    client.setQueryData(resolvedDetailKey, gone);
    const queryRefetch = vi.fn(async () => [gone, keep]);
    const railRefetch = vi.fn(async () => [gone, keep]);
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children);
    const { result } = renderHook(
      () => {
        useQuery({ queryKey, queryFn: queryRefetch });
        useQuery({ queryKey: railKey, queryFn: railRefetch });
        return useDeleteEntity();
      },
      { wrapper }
    );

    await act(async () => {
      await result.current.mutateAsync('gone');
    });

    expect(api.delete).toHaveBeenCalledWith('entities/gone');
    expect(client.getQueryData(browseKey)).toEqual([keep]);
    expect(client.getQueryData(blankQueryBrowseKey)).toEqual([keep]);
    expect(client.getQueryData(queryKey)).toEqual([keep]);
    expect(client.getQueryData(railKey)).toEqual([keep]);
    expect(client.getQueryData(generalSearchKey)).toEqual({ items: [keep] });
    expect(client.getQueryData(entityKeys.detail('gone'))).toBeUndefined();
    expect(client.getQueryData(resolvedDetailKey)).toBeUndefined();
    await waitFor(() => expect(client.getQueryState(browseKey)?.isInvalidated).toBe(true));
    expect(client.getQueryState(facetKey)?.isInvalidated).toBe(true);
    expect(client.getQueryState(blankQueryBrowseKey)?.isInvalidated).toBe(true);
    expect(client.getQueryState(queryKey)?.isInvalidated).toBe(false);
    expect(client.getQueryState(railKey)?.isInvalidated).toBe(false);
    expect(queryRefetch).not.toHaveBeenCalled();
    expect(railRefetch).not.toHaveBeenCalled();
  });
});
