/**
 * `presetHooks` — the wire contract, which had no test.
 *
 * Two things are pinned, and both are places where a mistake is invisible at
 * runtime rather than loud:
 *
 * 1. **`buildParams`** is the single place that knows the library endpoint's
 *    mixed-casing param names (`nodeId` and `includeDeprecated` are camelCase,
 *    `pageSize` / `cursor` follow the API-wide names, `sort_by` / `sort_order` are snake_case). A
 *    misspelled param is not an error — the server ignores it and returns an
 *    unfiltered list, which looks like working software.
 * 2. **`resolveNodeId`**, via the mutation hooks: the management grid's rows span
 *    node types, so every write takes the node per call. Getting that wrong builds
 *    `nodes/undefined/presets/...`, which the API answers with a 404 for a preset
 *    that exists.
 *
 * `buildParams` is module-private on purpose (it is an implementation detail of the
 * hooks, not API), so it is exercised through the hooks that use it — which also
 * proves the hooks actually pass their filters to it.
 */
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { get, post, patch, del } = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  del: vi.fn(),
}));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, api: { get, post, patch, delete: del } };
});

import {
  presetLibraryIsDegraded,
  usePresetFacets,
  usePresetLibraryInfinite,
  useCopyPresetToTenant,
  useDeletePreset,
  useRestorePreset,
  useUpdatePreset,
  useCreatePreset,
} from '../presetHooks';
import type { PresetLibraryEnvelope } from '../presetHooks';

function wrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

function page(items: unknown[] = [], nextCursor: string | null = null) {
  return {
    data: { items, pagination: { nextCursor, hasMore: nextCursor !== null, pageSize: 100 } },
  };
}

/** The path the library hook requested, decoded into a param map. */
function requestedParams(): URLSearchParams {
  const url = get.mock.calls[get.mock.calls.length - 1][0] as string;
  return new URLSearchParams(url.split('?')[1] ?? '');
}

beforeEach(() => {
  vi.clearAllMocks();
  get.mockResolvedValue(page());
  post.mockResolvedValue({ data: {} });
  patch.mockResolvedValue({ data: {} });
  del.mockResolvedValue(undefined);
});

describe('usePresetLibraryInfinite param mapping', () => {
  it('sends every filter under the name the endpoint reads', async () => {
    renderHook(
      () =>
        usePresetLibraryInfinite(
          {
            scope: 'all',
            search: 'ladder',
            origin: ['system', 'tenant'],
            nodeId: ['ffmpeg', 'mediaconvert-submit'],
            tags: ['proxy', 'hd'],
            includeDeprecated: true,
            sortBy: 'updated_at',
            sortOrder: 'desc',
          },
          { pageSize: 25 }
        ),
      { wrapper: wrapper() }
    );

    await waitFor(() => expect(get).toHaveBeenCalled());
    const params = requestedParams();
    expect(params.get('scope')).toBe('all');
    expect(params.get('search')).toBe('ladder');
    // Comma-separated, AND-ed / OR-ed server-side per axis.
    expect(params.get('origin')).toBe('system,tenant');
    // Several node types, OR-ed server-side — the axis is a real multi-select.
    expect(params.get('nodeId')).toBe('ffmpeg,mediaconvert-submit');
    expect(params.get('tags')).toBe('proxy,hd');
    expect(params.get('includeDeprecated')).toBe('true');
    // snake_case, unlike the two above — this is the mixed contract the helper owns.
    expect(params.get('sort_by')).toBe('updated_at');
    expect(params.get('sort_order')).toBe('desc');
    expect(params.get('pageSize')).toBe('25');
  });

  it('omits empty axes rather than sending blank params', async () => {
    renderHook(
      () =>
        usePresetLibraryInfinite(
          { origin: [], nodeId: [], tags: [], search: '' },
          { pageSize: 100 }
        ),
      { wrapper: wrapper() }
    );

    await waitFor(() => expect(get).toHaveBeenCalled());
    const params = requestedParams();
    // A blank `origin=` reads as "no filter" server-side anyway, so sending it only
    // pollutes the query key and makes two identical requests look different.
    expect(params.has('origin')).toBe(false);
    expect(params.has('tags')).toBe(false);
    expect(params.has('search')).toBe(false);
  });

  it('does not put the cursor in the first request', async () => {
    renderHook(() => usePresetLibraryInfinite({ scope: 'mine' }), { wrapper: wrapper() });

    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(requestedParams().has('cursor')).toBe(false);
  });

  it('pages with the server cursor, appending rather than replacing', async () => {
    get.mockResolvedValueOnce(page([{ presetId: 'a' }], 'CURSOR-1'));
    get.mockResolvedValueOnce(page([{ presetId: 'b' }], null));

    const { result } = renderHook(() => usePresetLibraryInfinite({ scope: 'mine' }), {
      wrapper: wrapper(),
    });

    await waitFor(() => expect(result.current.hasNextPage).toBe(true));
    await result.current.fetchNextPage();

    await waitFor(() => expect(result.current.data?.pages).toHaveLength(2));
    expect(requestedParams().get('cursor')).toBe('CURSOR-1');
    // Both pages retained. The page this replaced kept a single `cursor` in state
    // and re-rendered ONE page, so "load more" dropped the rows above it.
    expect(result.current.data?.pages.flatMap((p) => p.data.items)).toHaveLength(2);
  });

  it('stops paging when the server reports no cursor', async () => {
    get.mockResolvedValue(page([{ presetId: 'a' }], null));

    const { result } = renderHook(() => usePresetLibraryInfinite(), { wrapper: wrapper() });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.hasNextPage).toBe(false);
  });
});

describe('presetLibraryIsDegraded', () => {
  const clean = page() as PresetLibraryEnvelope;
  const degraded = {
    ...page(),
    meta: { summary: { degraded: true, reason: 'SEARCH_UNAVAILABLE' } },
  } as PresetLibraryEnvelope;

  it('is false with no data at all', () => {
    expect(presetLibraryIsDegraded(undefined)).toBe(false);
  });

  it('is false when every page was served by search', () => {
    expect(presetLibraryIsDegraded({ pages: [clean, clean], pageParams: [] })).toBe(false);
  });

  it('is true when ANY page fell back, not only the latest', () => {
    // Pages accumulate: one degraded page means the list as a whole is no longer
    // fully sorted or searched, even if a later page succeeded.
    expect(presetLibraryIsDegraded({ pages: [degraded, clean], pageParams: [] })).toBe(true);
  });
});

describe('usePresetFacets', () => {
  it('scopes the request so the axes match the list', async () => {
    get.mockResolvedValue({ data: { nodes: [], origins: [], tags: [] } });

    renderHook(() => usePresetFacets('shared'), { wrapper: wrapper() });

    await waitFor(() => expect(get).toHaveBeenCalledWith('nodes/presets/facets?scope=shared'));
  });

  it('omits the param entirely when no scope is given', async () => {
    get.mockResolvedValue({ data: { nodes: [], origins: [], tags: [] } });

    renderHook(() => usePresetFacets(), { wrapper: wrapper() });

    await waitFor(() => expect(get).toHaveBeenCalledWith('nodes/presets/facets'));
  });
});

describe('per-call nodeId on the write hooks', () => {
  it('update targets the node given per call', async () => {
    const { result } = renderHook(() => useUpdatePreset(), { wrapper: wrapper() });

    await result.current.mutateAsync({
      nodeId: 'ffmpeg',
      presetId: 'p1',
      data: { deprecated: true },
    });

    expect(patch).toHaveBeenCalledWith('nodes/ffmpeg/presets/p1', { deprecated: true });
  });

  it('a per-call nodeId overrides one bound at the hook', async () => {
    const { result } = renderHook(() => useUpdatePreset('mediaconvert-submit'), {
      wrapper: wrapper(),
    });

    await result.current.mutateAsync({ nodeId: 'ffmpeg', presetId: 'p1', data: {} });

    expect(patch).toHaveBeenCalledWith('nodes/ffmpeg/presets/p1', {});
  });

  it('falls back to the hook-bound node, so the per-preset dialogs keep working', async () => {
    const { result } = renderHook(() => useUpdatePreset('mediaconvert-submit'), {
      wrapper: wrapper(),
    });

    await result.current.mutateAsync({ presetId: 'p1', data: { name: 'x' } });

    expect(patch).toHaveBeenCalledWith('nodes/mediaconvert-submit/presets/p1', { name: 'x' });
  });

  it('throws rather than requesting nodes/undefined/...', async () => {
    const { result } = renderHook(() => useUpdatePreset(), { wrapper: wrapper() });

    // The API answers `nodes/undefined/presets/p1` with a 404, which reads as "that
    // preset does not exist" — the most misleading possible response.
    await expect(result.current.mutateAsync({ presetId: 'p1', data: {} })).rejects.toThrow(
      /requires a nodeId/
    );
    expect(patch).not.toHaveBeenCalled();
  });

  it('delete accepts the object form with a nodeId', async () => {
    const { result } = renderHook(() => useDeletePreset(), { wrapper: wrapper() });

    await result.current.mutateAsync({ nodeId: 'ffmpeg', presetId: 'p1' });

    expect(del).toHaveBeenCalledWith('nodes/ffmpeg/presets/p1');
  });

  it('delete still accepts the bare presetId form it shipped with', async () => {
    const { result } = renderHook(() => useDeletePreset('mediaconvert-submit'), {
      wrapper: wrapper(),
    });

    await result.current.mutateAsync('p1');

    expect(del).toHaveBeenCalledWith('nodes/mediaconvert-submit/presets/p1');
  });

  it('restore posts to the restore route', async () => {
    const { result } = renderHook(() => useRestorePreset(), { wrapper: wrapper() });

    await result.current.mutateAsync({ nodeId: 'ffmpeg', presetId: 'p1' });

    expect(post).toHaveBeenCalledWith('nodes/ffmpeg/presets/p1/restore', {});
  });

  it('copy posts an empty body when no rename is given', async () => {
    const { result } = renderHook(() => useCopyPresetToTenant(), { wrapper: wrapper() });

    await result.current.mutateAsync({ nodeId: 'ffmpeg', presetId: 'p1' });

    expect(post).toHaveBeenCalledWith('nodes/ffmpeg/presets/p1/copy', {});
  });

  it('copy forwards a rename', async () => {
    const { result } = renderHook(() => useCopyPresetToTenant(), { wrapper: wrapper() });

    await result.current.mutateAsync({ nodeId: 'ffmpeg', presetId: 'p1', data: { name: 'Mine' } });

    expect(post).toHaveBeenCalledWith('nodes/ffmpeg/presets/p1/copy', { name: 'Mine' });
  });

  it('create strips the routing nodeId out of the request body', async () => {
    const { result } = renderHook(() => useCreatePreset(), { wrapper: wrapper() });

    await result.current.mutateAsync({
      nodeId: 'ffmpeg',
      name: 'New',
      targetNodeVersion: '2.2.0',
      configuration: {},
    });

    // `nodeId` is part of the URL, not the payload — leaving it in the body would
    // hand the API an unexpected field.
    expect(post).toHaveBeenCalledWith('nodes/ffmpeg/presets', {
      name: 'New',
      targetNodeVersion: '2.2.0',
      configuration: {},
    });
  });
});
