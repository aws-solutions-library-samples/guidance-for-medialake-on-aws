/**
 * Schema API hooks: optimistic concurrency and server-side list parameters.
 *
 * The backend refuses every profile and mount write without `If-Match` (428, SCHEMA-061)
 * and with a stale one (412, SCHEMA-060). These tests pin that each write presents the ETag
 * its detail read was served with, that a write's response ETag replaces it, that a 412
 * reloads the profile, and that filters and sorts reach the server as query parameters.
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
  schemaProfileKeys,
  toSortParam,
  useCreateMount,
  useDeleteMount,
  useSchemaBlocksInfinite,
  useSchemaFieldsInfinite,
  useSchemaProfile,
  useSchemaProfilesInfinite,
  useUpdateSchemaBlock,
  useUpdateSchemaField,
  useUpdateSchemaProfile,
  type Versioned,
} from '../index';

const PROFILE = { profileId: 'prf-1', displayName: 'Video', mounts: [] };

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

describe('profile detail read', () => {
  it('keeps the served ETag in the cache and returns the plain profile as data', async () => {
    const { queryClient, wrapper } = setup();
    nextResponses.push({ etag: '"e1"', body: { data: PROFILE } });
    const { result } = renderHook(() => useSchemaProfile('prf-1'), { wrapper });
    await waitFor(() => expect(result.current.data).toEqual(PROFILE));
    const cached = queryClient.getQueryData<Versioned<unknown>>(schemaProfileKeys.detail('prf-1'));
    expect(cached?.etag).toBe('"e1"');
  });
});

describe('profile and mount writes send If-Match', () => {
  it('mount create presents the read ETag, then adopts the response ETag', async () => {
    const { queryClient, wrapper } = setup();
    queryClient.setQueryData(schemaProfileKeys.detail('prf-1'), {
      record: PROFILE,
      etag: '"e1"',
    });
    // Mutation response, then the refetch the success invalidation triggers.
    nextResponses.push({ status: 201, etag: '"e2"', body: { data: { mountId: 'mnt-1' } } });
    const { result } = renderHook(() => useCreateMount('prf-1'), { wrapper });

    await act(async () => {
      await result.current.mutateAsync({
        kind: 'path',
        blockId: 'blk-1',
        major: 1,
        path: 'tech',
        cardinality: 'one',
        required: false,
      });
    });

    const post = calls.find((c) => c.method === 'post');
    expect(post?.url).toBe('schemas/profiles/prf-1/mounts');
    expect(post?.options?.headers).toEqual({ 'If-Match': '"e1"' });
    expect(
      queryClient.getQueryData<Versioned<unknown>>(schemaProfileKeys.detail('prf-1'))?.etag
    ).toBe('"e2"');
  });

  it('mount delete presents the ETag', async () => {
    const { queryClient, wrapper } = setup();
    queryClient.setQueryData(schemaProfileKeys.detail('prf-1'), {
      record: PROFILE,
      etag: '"e3"',
    });
    nextResponses.push({ etag: '"e4"', body: { data: PROFILE } });
    const { result } = renderHook(() => useDeleteMount('prf-1'), { wrapper });
    await act(async () => {
      expect(await result.current.mutateAsync('mnt-9')).toBe('mnt-9');
    });
    const del = calls.find((c) => c.method === 'delete');
    expect(del?.url).toBe('schemas/profiles/prf-1/mounts/mnt-9');
    expect(del?.options?.headers).toEqual({ 'If-Match': '"e3"' });
  });

  it('profile PATCH reads the profile first when it is not cached, so it never goes bare', async () => {
    const { wrapper } = setup();
    nextResponses.push({ etag: '"fresh"', body: { data: PROFILE } }); // ensureQueryData
    nextResponses.push({ etag: '"next"', body: { data: { ...PROFILE, displayName: 'V' } } });
    const { result } = renderHook(() => useUpdateSchemaProfile('prf-1'), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ displayName: 'V' });
    });
    expect(calls[0]).toMatchObject({ method: 'get', url: 'schemas/profiles/prf-1' });
    expect(calls[1]).toMatchObject({
      method: 'patch',
      url: 'schemas/profiles/prf-1',
      options: { json: { displayName: 'V' }, headers: { 'If-Match': '"fresh"' } },
    });
  });

  it('a 412 reloads the profile so the next attempt starts from the current ETag', async () => {
    const { queryClient, wrapper } = setup();
    nextResponses.push({ etag: '"old"', body: { data: PROFILE } });
    const { result } = renderHook(
      () => ({ read: useSchemaProfile('prf-1'), create: useCreateMount('prf-1') }),
      { wrapper }
    );
    await waitFor(() => expect(result.current.read.data).toEqual(PROFILE));

    nextResponses.push({ error: stale() }); // the write
    nextResponses.push({ etag: '"new"', body: { data: PROFILE } }); // the refetch
    let caught: unknown;
    await act(async () => {
      try {
        await result.current.create.mutateAsync({
          kind: 'path',
          blockId: 'blk-1',
          major: 1,
          path: 'tech',
          cardinality: 'one',
          required: false,
        });
      } catch (error) {
        caught = error;
      }
    });

    expect(preconditionFailure(caught)).toBe('stale');
    await waitFor(() =>
      expect(
        queryClient.getQueryData<Versioned<unknown>>(schemaProfileKeys.detail('prf-1'))?.etag
      ).toBe('"new"')
    );
    expect(calls.filter((c) => c.method === 'get')).toHaveLength(2);
  });
});

describe('block and field PATCH send If-Match when the read is cached', () => {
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

  it('field PATCH without a cached read is sent unconditionally (If-Match is optional there)', async () => {
    const { wrapper } = setup();
    nextResponses.push({ body: { data: { fieldId: 'fld-1' } } });
    const { result } = renderHook(() => useUpdateSchemaField(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ fieldId: 'fld-1', displayName: 'X' });
    });
    expect(calls[0]).toMatchObject({ method: 'patch', url: 'schemas/fields/fld-1' });
    expect(calls[0].options?.headers).toBeUndefined();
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

  it('profiles send search and sort to the server instead of filtering loaded rows', async () => {
    const { wrapper } = setup();
    renderHook(() => useSchemaProfilesInfinite({ search: 'video', sort: '-profileId' }), {
      wrapper,
    });
    await waitFor(() => expect(getCalls).toHaveLength(1));
    const params = new URL(`https://x/${getCalls[0]}`).searchParams;
    expect(getCalls[0].startsWith('schemas/profiles?')).toBe(true);
    expect(params.get('search')).toBe('video');
    expect(params.get('sort')).toBe('-profileId');
  });

  it('omits every unset parameter', async () => {
    const { wrapper } = setup();
    renderHook(() => useSchemaBlocksInfinite({ plane: [] }), { wrapper });
    await waitFor(() => expect(getCalls).toHaveLength(1));
    const params = new URL(`https://x/${getCalls[0]}`).searchParams;
    expect([...params.keys()]).toEqual(['pageSize']);
  });
});
