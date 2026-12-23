/**
 * Schema API hooks: optimistic concurrency and server-side list parameters.
 *
 * The backend refuses every block and field PATCH without `If-Match` (428, SCHEMA-061)
 * and with a stale one (412, SCHEMA-060). These tests pin that each write presents the ETag
 * its detail read was served with, that a 412 reloads the record, and that filters and sorts
 * reach the server as query parameters.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

import { ApiError } from '@/shared/api';

interface RawCall {
  method: string;
  url: string;
  options?: { json?: unknown; headers?: Record<string, string> };
}

const calls: RawCall[] = [];
const getCalls: string[] = [];
let nextResponses: Array<{ status?: number; etag?: string | null; body?: unknown; error?: Error }> =
  [];

function fakeResponse(spec: { status?: number; etag?: string | null; body?: unknown }) {
  const headers = new Headers();
  if (spec.etag) headers.set('ETag', spec.etag);
  return {
    status: spec.status ?? 200,
    headers,
    json: async () => spec.body,
  };
}

function rawMethod(method: string) {
  return (url: string, options?: RawCall['options']) => {
    calls.push({ method, url, options });
    const spec = nextResponses.shift();
    if (!spec) throw new Error(`unexpected ${method} ${url}`);
    if (spec.error) return Promise.reject(spec.error);
    return Promise.resolve(fakeResponse(spec));
  };
}

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      get: vi.fn(async (url: string) => {
        getCalls.push(url);
        return { data: { items: [], pagination: { hasMore: false, nextCursor: null } } };
      }),
      post: vi.fn(),
      patch: vi.fn(),
      delete: vi.fn(),
      raw: () => ({
        get: rawMethod('get'),
        post: rawMethod('post'),
        patch: rawMethod('patch'),
        delete: rawMethod('delete'),
      }),
    },
  };
});

import {
  preconditionFailure,
  schemaBlockKeys,
  toSortParam,
  useSchemaBlock,
  useSchemaBlocksInfinite,
  useSchemaFieldsInfinite,
  useUpdateSchemaBlock,
  useUpdateSchemaField,
  type Versioned,
} from '../index';

const BLOCK = { blockId: 'blk-1', namespace: 'tech.video', displayName: 'Video' };

function setup() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return { queryClient, wrapper };
}

const stale = () =>
  new ApiError({
    status: 412,
    error: { code: 'SCHEMA-060', message: 'stale' } as never,
  });

beforeEach(() => {
  calls.length = 0;
  getCalls.length = 0;
  nextResponses = [];
});

describe('block detail read', () => {
  it('keeps the served ETag in the cache and returns the plain block as data', async () => {
    const { queryClient, wrapper } = setup();
    nextResponses.push({ etag: '"e1"', body: { data: BLOCK } });
    const { result } = renderHook(() => useSchemaBlock('blk-1'), { wrapper });
    await waitFor(() => expect(result.current.data).toEqual(BLOCK));
    const cached = queryClient.getQueryData<Versioned<unknown>>(schemaBlockKeys.detail('blk-1'));
    expect(cached?.etag).toBe('"e1"');
  });

  it('a 412 reloads the block so the next attempt starts from the current ETag', async () => {
    const { queryClient, wrapper } = setup();
    nextResponses.push({ etag: '"old"', body: { data: BLOCK } });
    const { result } = renderHook(
      () => ({ read: useSchemaBlock('blk-1'), update: useUpdateSchemaBlock() }),
      { wrapper }
    );
    await waitFor(() => expect(result.current.read.data).toEqual(BLOCK));

    nextResponses.push({ error: stale() }); // the write
    nextResponses.push({ etag: '"new"', body: { data: BLOCK } }); // the refetch
    let caught: unknown;
    await act(async () => {
      try {
        await result.current.update.mutateAsync({ blockId: 'blk-1', displayName: 'X' });
      } catch (error) {
        caught = error;
      }
    });

    expect(preconditionFailure(caught)).toBe('stale');
    await waitFor(() =>
      expect(
        queryClient.getQueryData<Versioned<unknown>>(schemaBlockKeys.detail('blk-1'))?.etag
      ).toBe('"new"')
    );
    expect(calls.filter((c) => c.method === 'get')).toHaveLength(2);
  });
});

describe('block and field PATCH always send If-Match', () => {
  it('block PATCH presents the cached block ETag', async () => {
    const { queryClient, wrapper } = setup();
    queryClient.setQueryData(schemaBlockKeys.detail('blk-1'), {
      record: { blockId: 'blk-1' },
      etag: '"b1"',
    });
    nextResponses.push({ etag: '"b2"', body: { data: { blockId: 'blk-1' } } });
    const { result } = renderHook(() => useUpdateSchemaBlock(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ blockId: 'blk-1', displayName: 'X' });
    });
    expect(calls[0].options?.headers).toEqual({ 'If-Match': '"b1"' });
  });

  it('a display change sends the whole presentation list under the cached ETag', async () => {
    const { queryClient, wrapper } = setup();
    queryClient.setQueryData(schemaBlockKeys.detail('blk-1'), {
      record: { blockId: 'blk-1' },
      etag: '"b1"',
    });
    nextResponses.push({ etag: '"b2"', body: { data: { blockId: 'blk-1' } } });
    const { result } = renderHook(() => useUpdateSchemaBlock(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({
        blockId: 'blk-1',
        presentation: {
          fieldDisplay: [
            { name: 'c', show: 'card' },
            { name: 'a', show: 'card' },
            { name: 'b', show: 'hidden' },
          ],
        },
      });
    });
    expect(calls[0]).toMatchObject({
      method: 'patch',
      url: 'schemas/blocks/blk-1',
      options: {
        json: {
          presentation: {
            fieldDisplay: [
              { name: 'c', show: 'card' },
              { name: 'a', show: 'card' },
              { name: 'b', show: 'hidden' },
            ],
          },
        },
      },
    });
    expect(calls[0].options?.headers).toEqual({ 'If-Match': '"b1"' });
  });

  it('field PATCH reads the field first when it is not cached, so it never goes bare', async () => {
    const { wrapper } = setup();
    nextResponses.push({ etag: '"f1"', body: { data: { fieldId: 'fld-1' } } }); // ensureQueryData
    nextResponses.push({ etag: '"f2"', body: { data: { fieldId: 'fld-1' } } });
    const { result } = renderHook(() => useUpdateSchemaField(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ fieldId: 'fld-1', displayName: 'X' });
    });
    expect(calls[0]).toMatchObject({ method: 'get', url: 'schemas/fields/fld-1' });
    expect(calls[1]).toMatchObject({ method: 'patch', url: 'schemas/fields/fld-1' });
    expect(calls[1].options?.headers).toEqual({ 'If-Match': '"f1"' });
  });

  it('block PATCH reads the block first when it is not cached, so it never goes bare', async () => {
    const { wrapper } = setup();
    nextResponses.push({ etag: '"b1"', body: { data: { blockId: 'blk-1' } } }); // ensureQueryData
    nextResponses.push({ etag: '"b2"', body: { data: { blockId: 'blk-1' } } });
    const { result } = renderHook(() => useUpdateSchemaBlock(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ blockId: 'blk-1', displayName: 'X' });
    });
    expect(calls[0]).toMatchObject({ method: 'get', url: 'schemas/blocks/blk-1' });
    expect(calls[1].options?.headers).toEqual({ 'If-Match': '"b1"' });
  });
});

describe('preconditionFailure', () => {
  it('separates a stale ETag (412) from a missing one (428) and from everything else', () => {
    expect(preconditionFailure(stale())).toBe('stale');
    expect(
      preconditionFailure(
        new ApiError({ status: 428, error: { code: 'SCHEMA-061', message: 'm' } as never })
      )
    ).toBe('missing');
    expect(preconditionFailure(ApiError.fromStatus(422))).toBeNull();
    expect(preconditionFailure(new Error('x'))).toBeNull();
  });
});

describe('server-side list parameters', () => {
  it('toSortParam prefixes a descending field with "-"', () => {
    expect(toSortParam({ field: 'namespace', order: 'asc' })).toBe('namespace');
    expect(toSortParam({ field: 'latestMajor', order: 'desc' })).toBe('-latestMajor');
    expect(toSortParam(undefined)).toBeUndefined();
  });

  it('blocks send plane comma-joined, sort and search', async () => {
    const { wrapper } = setup();
    renderHook(
      () =>
        useSchemaBlocksInfinite({
          search: ' tech ',
          plane: ['segment', 'asset'],
          sort: '-namespace',
        }),
      { wrapper }
    );
    await waitFor(() => expect(getCalls).toHaveLength(1));
    const params = new URL(`https://x/${getCalls[0]}`).searchParams;
    expect(getCalls[0].startsWith('schemas/blocks?')).toBe(true);
    expect(params.get('plane')).toBe('asset,segment');
    expect(params.get('sort')).toBe('-namespace');
    expect(params.get('search')).toBe('tech');
  });

  it('fields send type comma-joined and sort', async () => {
    const { wrapper } = setup();
    renderHook(() => useSchemaFieldsInfinite({ type: ['string', 'enum'], sort: 'type' }), {
      wrapper,
    });
    await waitFor(() => expect(getCalls).toHaveLength(1));
    const params = new URL(`https://x/${getCalls[0]}`).searchParams;
    expect(params.get('type')).toBe('enum,string');
    expect(params.get('sort')).toBe('type');
  });

  it('omits every unset parameter', async () => {
    const { wrapper } = setup();
    renderHook(() => useSchemaBlocksInfinite({ plane: [] }), { wrapper });
    await waitFor(() => expect(getCalls).toHaveLength(1));
    const params = new URL(`https://x/${getCalls[0]}`).searchParams;
    expect([...params.keys()]).toEqual(['pageSize']);
  });
});
