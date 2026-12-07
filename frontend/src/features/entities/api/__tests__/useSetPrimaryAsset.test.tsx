/**
 * useSetPrimaryAsset — "the star always wins" (Option A).
 *
 * Setting a primary asset (the favorite star on a linked-asset tile) must become
 * the entity's poster. Explicit key art normally beats the primary in the poster
 * precedence (key art → primary → monogram), so a favorite while key art was set
 * changed nothing visible. When the caller passes the key-art target, this hook
 * also clears that field through the versioned metadata route — so the favorite
 * shows — and only then; an entity with no key art must not incur a spurious
 * versioned write (or a metadata-grant 403).
 *
 * The PUT response cannot be trusted for the final thumbnail (it resolved with key
 * art still in place), so the hook re-reads the entity authoritatively.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { renderHook, act, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { get: vi.fn(), put: vi.fn(), patch: vi.fn(), post: vi.fn(), delete: vi.fn() },
  };
});

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { api } from '@/shared/api';
import { useSetPrimaryAsset, entityKeys } from '../index';

const ENTITY_ID = 'entity-1';
const NEW_PRIMARY = 'ast-favorite';

/** The authoritative re-read the hook does after writing. */
function armReads(finalThumbnail: string) {
  vi.mocked(api.put).mockResolvedValue({ data: {} } as never);
  vi.mocked(api.patch).mockResolvedValue({ data: {} } as never);
  vi.mocked(api.get).mockResolvedValue({
    data: {
      entityId: ENTITY_ID,
      entityTypeId: 'person',
      name: 'Grace Hopper',
      status: 'active',
      primaryAssetId: NEW_PRIMARY,
      thumbnail: finalThumbnail,
      thumbnailAssetType: 'image',
    },
  } as never);
}

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
}

beforeEach(() => vi.clearAllMocks());
afterEach(() => vi.restoreAllMocks());

describe('useSetPrimaryAsset', () => {
  it('sets the primary, clears the key-art override, then re-reads', async () => {
    armReads(`/media/thumb/${NEW_PRIMARY}.webp`);
    const { result } = renderHook(() => useSetPrimaryAsset(ENTITY_ID), { wrapper: wrapper() });

    let returned: { thumbnail?: string } | undefined;
    await act(async () => {
      returned = await result.current.mutateAsync({
        assetId: NEW_PRIMARY,
        clearKeyArt: { namespace: 'sch-system-entity-person', field: 'keyArt' },
      });
    });

    expect(api.put).toHaveBeenCalledWith(`entities/${ENTITY_ID}/primary-asset`, {
      assetId: NEW_PRIMARY,
    });
    // The key-art field is cleared through the real versioned metadata route,
    // namespace-scoped, empty string = "no key art".
    expect(api.patch).toHaveBeenCalledWith(`entities/${ENTITY_ID}/metadata`, {
      'sch-system-entity-person': { keyArt: '' },
    });
    // Authoritative re-read (the PUT response still carried the key-art thumbnail).
    expect(api.get).toHaveBeenCalledWith(`entities/${ENTITY_ID}`);
    expect(returned?.thumbnail).toBe(`/media/thumb/${NEW_PRIMARY}.webp`);
  });

  it('does NOT touch metadata when there is no key art to clear', async () => {
    armReads(`/media/thumb/${NEW_PRIMARY}.webp`);
    const { result } = renderHook(() => useSetPrimaryAsset(ENTITY_ID), { wrapper: wrapper() });

    await act(async () => {
      await result.current.mutateAsync({ assetId: NEW_PRIMARY, clearKeyArt: null });
    });

    expect(api.put).toHaveBeenCalledTimes(1);
    expect(api.patch).not.toHaveBeenCalled();
    expect(api.get).toHaveBeenCalledWith(`entities/${ENTITY_ID}`);
  });

  it('writes the re-read entity into the detail cache so the header swaps', async () => {
    armReads(`/media/thumb/${NEW_PRIMARY}.webp`);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const localWrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children);
    const { result } = renderHook(() => useSetPrimaryAsset(ENTITY_ID), { wrapper: localWrapper });

    await act(async () => {
      await result.current.mutateAsync({ assetId: NEW_PRIMARY, clearKeyArt: null });
    });

    await waitFor(() => {
      const cached = client.getQueryData<{ thumbnail?: string }>(entityKeys.detail(ENTITY_ID));
      expect(cached?.thumbnail).toBe(`/media/thumb/${NEW_PRIMARY}.webp`);
    });
  });
});
