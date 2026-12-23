/**
 * Authoring hooks: block settings and the draft carry `If-Match`, a 412 re-reads them, and a
 * refusal is shown with the server's own message, never a blank one.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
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
const deleteCalls: string[] = [];
let nextResponses: Array<{ status?: number; etag?: string | null; body?: unknown; error?: Error }> =
  [];

function rawMethod(method: string) {
  return (url: string, options?: RawCall['options']) => {
    calls.push({ method, url, options });
    const spec = nextResponses.shift();
    if (!spec) throw new Error(`unexpected ${method} ${url}`);
    if (spec.error) return Promise.reject(spec.error);
    const headers = new Headers();
    if (spec.etag) headers.set('ETag', spec.etag);
    return Promise.resolve({
      status: spec.status ?? 200,
      headers,
      json: async () => spec.body,
    });
  };
}

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      get: vi.fn(async (url: string) => {
        getCalls.push(url);
        return {
          data: { items: [{ namespace: url }], pagination: { hasMore: false, nextCursor: null } },
        };
      }),
      post: vi.fn(),
      patch: vi.fn(),
      delete: vi.fn(async (url: string) => {
        deleteCalls.push(url);
      }),
      raw: () => ({
        get: rawMethod('get'),
        post: rawMethod('post'),
        put: rawMethod('put'),
        patch: rawMethod('patch'),
        delete: rawMethod('delete'),
      }),
    },
  };
});

import {
  blockConfigKey,
  blockDraftKey,
  schemaErrorMessage,
  useBlockConfig,
  useBlockDraft,
  useDeleteSchemaBlock,
  useReplaceBlockDraft,
  useSchemaMappings,
  useUpdateBlockConfig,
  type Versioned,
} from '../index';

function setup() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return { queryClient, wrapper };
}

const apiError = (status: number, code: string, message: string) =>
  new ApiError({ status, error: { code, message } as never });

const CONFIG = {
  versioningEnabled: true,
  promotionPolicy: { writeMode: 'direct' },
  aliasPolicy: null,
  appliesTo: [],
  indexing: {},
  looseBlobIndex: false,
};

beforeEach(() => {
  calls.length = 0;
  getCalls.length = 0;
  deleteCalls.length = 0;
  nextResponses = [];
});

describe('block settings', () => {
  it('sends the ETag the settings were read with, and adopts the new one', async () => {
    const { queryClient, wrapper } = setup();
    nextResponses.push({ etag: '"c1"', body: { data: CONFIG } });
    nextResponses.push({ etag: '"c2"', body: { data: { ...CONFIG, looseBlobIndex: true } } });
    const { result } = renderHook(
      () => ({ read: useBlockConfig('blk-1'), update: useUpdateBlockConfig('blk-1') }),
      { wrapper }
    );
    await waitFor(() => expect(result.current.read.data).toEqual(CONFIG));
    await act(() => result.current.update.mutateAsync({ looseBlobIndex: true }));
    const patch = calls.find((c) => c.method === 'patch')!;
    expect(patch.url).toBe('schemas/blocks/blk-1/config');
    expect(patch.options?.headers?.['If-Match']).toBe('"c1"');
    const cached = queryClient.getQueryData<Versioned<unknown>>(blockConfigKey('blk-1'));
    expect(cached?.etag).toBe('"c2"');
  });

  it('a 412 re-reads the settings', async () => {
    const { queryClient, wrapper } = setup();
    nextResponses.push({ etag: '"c1"', body: { data: CONFIG } });
    const { result } = renderHook(
      () => ({ read: useBlockConfig('blk-1'), update: useUpdateBlockConfig('blk-1') }),
      { wrapper }
    );
    await waitFor(() => expect(result.current.read.data).toBeDefined());
    nextResponses.push({ error: apiError(412, 'SCHEMA-060', 'stale') });
    nextResponses.push({ etag: '"c9"', body: { data: CONFIG } });
    await act(async () => {
      await result.current.update.mutateAsync({ appliesTo: ['video'] }).catch(() => undefined);
    });
    await waitFor(() =>
      expect(queryClient.getQueryData<Versioned<unknown>>(blockConfigKey('blk-1'))?.etag).toBe(
        '"c9"'
      )
    );
  });
});

describe('draft', () => {
  it('reads the draft with its ETag and saves under it', async () => {
    const { queryClient, wrapper } = setup();
    const draft = { blockId: 'blk-1', status: 'draft', fields: [] };
    nextResponses.push({ etag: '"d1"', body: { data: draft } });
    nextResponses.push({ etag: '"d2"', body: { data: { ...draft, open: true } } });
    const { result } = renderHook(
      () => ({ read: useBlockDraft('blk-1'), save: useReplaceBlockDraft('blk-1') }),
      { wrapper }
    );
    await waitFor(() => expect(result.current.read.data).toEqual(draft));
    await act(() =>
      result.current.save.mutateAsync({ fields: [{ fieldId: 'f', name: 'n' }], open: true })
    );
    const put = calls.find((c) => c.method === 'put')!;
    expect(put.options?.headers?.['If-Match']).toBe('"d1"');
    expect(queryClient.getQueryData<Versioned<unknown>>(blockDraftKey('blk-1'))?.etag).toBe('"d2"');
  });

  it('a block with no draft reads as null, not an error', async () => {
    const { wrapper } = setup();
    nextResponses.push({ error: apiError(404, 'SCHEMA-001', 'no draft') });
    const { result } = renderHook(() => useBlockDraft('blk-1'), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toBeNull();
  });
});

describe('delete and mappings', () => {
  it('deletes a block by id', async () => {
    const { wrapper } = setup();
    const { result } = renderHook(() => useDeleteSchemaBlock(), { wrapper });
    await act(() => result.current.mutateAsync('blk-9'));
    expect(deleteCalls).toEqual(['schemas/blocks/blk-9']);
  });

  it('reads every mappings page', async () => {
    const { wrapper } = setup();
    const { result } = renderHook(() => useSchemaMappings(), { wrapper });
    await waitFor(() => expect(result.current.data).toHaveLength(1));
    expect(getCalls[0]).toBe('schemas/mappings?pageSize=200');
  });
});

describe('schemaErrorMessage', () => {
  it('shows the server message with its code', () => {
    const error = apiError(409, 'SCHEMA-075', 'Block x has 1 published version(s).');
    expect(schemaErrorMessage(error, 'fallback')).toBe(
      'Block x has 1 published version(s). (SCHEMA-075)'
    );
  });

  it('never returns a blank text', () => {
    expect(schemaErrorMessage(apiError(422, 'SCHEMA-071', ''), 'Could not publish')).toBe(
      'Could not publish (SCHEMA-071)'
    );
    expect(schemaErrorMessage(undefined, 'Could not publish')).toBe('Could not publish');
  });
});
