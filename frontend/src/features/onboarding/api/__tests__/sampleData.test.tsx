/**
 * Sample data — load records what it made; remove deletes exactly that.
 *
 * Load-bearing behaviours:
 *  - load creates a collection, files each asset into it, and records every id;
 *  - each run uses a fresh storage URI (the asset idempotency key), so a second
 *    user's sample set never collides with the first;
 *  - remove deletes ONLY the recorded ids (never a search by name/tag), treats a
 *    404 as already gone, and keeps the record when something is left to retry;
 *  - a partial load still records what was created, so it can be removed.
 */

import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const post = vi.fn();
const del = vi.fn();
const saveSampleData = vi.fn();

vi.mock('@/shared/api', () => ({
  api: { post: (...a: unknown[]) => post(...a), delete: (...a: unknown[]) => del(...a) },
  meKeys: { detail: (k: string) => ['me', 'detail', k] },
}));
const readAssetRev = vi.fn(async () => 3);
vi.mock('@/features/assets/api', () => ({
  assetQueryKeys: { all: ['assets'] },
  readAssetRev: () => readAssetRev(),
}));
vi.mock('@/features/collections/api', () => ({ collectionKeys: { all: ['collections'] } }));
vi.mock('@/features/entities/api', () => ({ entityKeys: { all: ['entities'] } }));
vi.mock('@/features/tenants/hooks/useTenantContext', () => ({
  useTenantContext: () => ({ currentTenantId: 't-1' }),
}));
vi.mock('../../persistence/onboardingProgress', () => ({
  useOnboardingSettings: () => ({ onboarding: undefined, isLoading: false }),
  useOnboardingWriter: () => ({ saveSampleData }),
}));

import {
  SAMPLE_TAG,
  SampleDataAlreadyLoadedError,
  useIsSampleDataBusy,
  useLoadSampleData,
  useRemoveSampleData,
} from '../sampleData';

// One client per test, shared by every hook in it (as in the app).
let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);
const SETTINGS_KEY = ['me', 'detail', 'settings'];

const input = {
  runPipelines: false,
  collectionName: 'Sample: Getting started',
  collectionDescription: 'desc',
  assetTitle: (slug: string) => `Sample ${slug}`,
};

let assetSeq = 0;
beforeEach(() => {
  client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  client.setQueryData(SETTINGS_KEY, { onboarding: { sampleData: null } });
  post.mockReset();
  del.mockReset();
  saveSampleData.mockReset();
  // Emulate the real optimistic writer: the recorded set lands in the settings cache.
  saveSampleData.mockImplementation((sample: unknown) =>
    client.setQueryData(SETTINGS_KEY, { onboarding: { sampleData: sample } })
  );
  assetSeq = 0;
  post.mockImplementation(async (path: string) => {
    if (path === 'collections') return { data: { id: 'c-1' } };
    if (path === 'assets') return { data: { assetId: `a-${++assetSeq}` } };
    if (path === 'entities') return { data: { entityId: `e-${assetSeq}` } };
    return { data: {} };
  });
  del.mockResolvedValue(undefined);
});

describe('loading sample data', () => {
  it('creates the set, files assets into the collection, and records every id', async () => {
    const { result } = renderHook(() => useLoadSampleData(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync(input);
    });

    const recorded = saveSampleData.mock.calls[0][0];
    expect(recorded.collectionIds).toEqual(['c-1']);
    expect(recorded.assetIds).toEqual(['a-1', 'a-2', 'a-3', 'a-4']);
    expect(recorded.entityIds).toHaveLength(2);

    const filed = post.mock.calls
      .filter(([p]) => p === 'collections/c-1/items')
      .flatMap(([, b]) => b.items.map((ref: { assetId: string }) => ref.assetId));
    expect(filed).toEqual(['a-1', 'a-2', 'a-3', 'a-4']);

    const assetBodies = post.mock.calls.filter(([p]) => p === 'assets').map(([, b]) => b);
    for (const body of assetBodies) {
      expect(body.source).toBe('manual');
      expect(body.tags).toEqual([SAMPLE_TAG]);
      // Named by the upload bucket's storage root and a key under this tenant.
      expect(body.storageLocation.rootId).toBe('managed:uploads');
      expect(body.storageLocation.key.startsWith(`samples/t-1/${SAMPLE_TAG}/`)).toBe(true);
      expect(body.storageLocation.uri).toBeUndefined();
      // Default: registered WITHOUT starting pipelines.
      expect(body.suppressTriggers).toBe(true);
    }
  });

  it('lets pipelines run when the user asks for it (no suppression flag sent)', async () => {
    const { result } = renderHook(() => useLoadSampleData(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ ...input, runPipelines: true });
    });
    const assetBodies = post.mock.calls.filter(([p]) => p === 'assets').map(([, b]) => b);
    expect(assetBodies).toHaveLength(4);
    for (const body of assetBodies) expect(body).not.toHaveProperty('suppressTriggers');
  });

  it('uses a fresh storage key per run so two sample sets never collide', async () => {
    const { result } = renderHook(() => useLoadSampleData(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync(input);
    });
    // Another user (or a set removed earlier): the cache no longer holds one.
    client.setQueryData(SETTINGS_KEY, { onboarding: { sampleData: null } });
    await act(async () => {
      await result.current.mutateAsync(input);
    });
    const uris = post.mock.calls
      .filter(([p]) => p === 'assets')
      .map(([, b]) => b.storageLocation.key);
    expect(new Set(uris).size).toBe(uris.length);
  });

  it('records what was created when the load fails part-way, so it can be removed', async () => {
    post.mockImplementation(async (path: string) => {
      if (path === 'collections') return { data: { id: 'c-1' } };
      if (path === 'assets') {
        assetSeq += 1;
        if (assetSeq === 3) throw new Error('boom');
        return { data: { assetId: `a-${assetSeq}` } };
      }
      return { data: {} };
    });
    const { result } = renderHook(() => useLoadSampleData(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync(input).catch(() => undefined);
    });
    await waitFor(() => expect(saveSampleData).toHaveBeenCalled());
    expect(saveSampleData.mock.calls[0][0]).toMatchObject({
      collectionIds: ['c-1'],
      assetIds: ['a-1', 'a-2'],
    });
  });

  it('carries on without entities when the entity type is unavailable', async () => {
    post.mockImplementation(async (path: string) => {
      if (path === 'collections') return { data: { id: 'c-1' } };
      if (path === 'assets') return { data: { assetId: `a-${++assetSeq}` } };
      if (path === 'entities') throw new Error('type disabled');
      return { data: {} };
    });
    const { result } = renderHook(() => useLoadSampleData(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync(input);
    });
    expect(saveSampleData.mock.calls[0][0]).toMatchObject({
      assetIds: ['a-1', 'a-2', 'a-3', 'a-4'],
      entityIds: [],
    });
  });
});

describe('concurrent loads', () => {
  it('runs one load at a time and refuses a second set over the first (no orphaned set)', async () => {
    // Two controls on one page (Tours & setup) — each with its own mutation.
    const a = renderHook(() => useLoadSampleData(), { wrapper });
    const b = renderHook(() => useLoadSampleData(), { wrapper });
    const busy = renderHook(() => useIsSampleDataBusy(), { wrapper });
    let second: unknown;
    await act(async () => {
      const first = a.result.current.mutateAsync(input);
      const queued = b.result.current.mutateAsync(input).catch((e: unknown) => e);
      await first;
      second = await queued;
    });
    expect(second).toBeInstanceOf(SampleDataAlreadyLoadedError);
    expect(post.mock.calls.filter(([p]) => p === 'collections')).toHaveLength(1);
    expect(saveSampleData).toHaveBeenCalledTimes(1);
    expect(busy.result.current).toBe(false);
  });
});

describe('removing sample data', () => {
  const sample = {
    loadedAt: 'x',
    assetIds: ['a-1', 'a-2'],
    collectionIds: ['c-1'],
    entityIds: ['e-1'],
  };

  it('trashes the recorded assets and deletes the rest, then clears the record', async () => {
    const { result } = renderHook(() => useRemoveSampleData(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync(sample);
    });
    expect(del.mock.calls.map(([p]) => p)).toEqual(['collections/c-1', 'entities/e-1']);
    // Assets have no DELETE route: each goes to trash at the revision just read.
    expect(post.mock.calls).toEqual([
      ['assets/a-1/trash', { expectedRev: 3, reason: 'Sample data removed' }],
      ['assets/a-2/trash', { expectedRev: 3, reason: 'Sample data removed' }],
    ]);
    expect(saveSampleData).toHaveBeenCalledWith(null);
  });

  it('treats an already-deleted record (404) as gone', async () => {
    post.mockImplementation(async (path: string) => {
      if (path === 'assets/a-1/trash') throw Object.assign(new Error('nf'), { status: 404 });
    });
    const { result } = renderHook(() => useRemoveSampleData(), { wrapper });
    let outcome: { failed: number } | undefined;
    await act(async () => {
      outcome = await result.current.mutateAsync(sample);
    });
    expect(outcome?.failed).toBe(0);
    expect(saveSampleData).toHaveBeenCalledWith(null);
  });

  it('keeps the record when a removal fails, so the user can retry', async () => {
    post.mockImplementation(async (path: string) => {
      if (path === 'assets/a-2/trash') throw Object.assign(new Error('denied'), { status: 403 });
    });
    const { result } = renderHook(() => useRemoveSampleData(), { wrapper });
    let outcome: { failed: number } | undefined;
    await act(async () => {
      outcome = await result.current.mutateAsync(sample);
    });
    expect(outcome?.failed).toBe(1);
    expect(saveSampleData).not.toHaveBeenCalled();
  });
});
