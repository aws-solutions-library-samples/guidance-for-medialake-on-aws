/**
 * Asset-detail mutations — invalidate the resource that changed, not the subtree.
 *
 * Measured on a compiled build (test deployment): saving ONE title in the identity card
 * fired `POST /assets/{id}/resolve` twice, `GET …/marker-bars`, `GET …/metadata`
 * and two `media/sign-url` calls, because the mutation invalidated the detail
 * ROOT key and TanStack matches by prefix — so the player's signed URL was
 * swapped (media reload) for an edit that never touched the media.
 */
import { createElement, type ReactNode } from 'react';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/shared/api/apiClient', () => ({
  api: {
    get: vi.fn(async () => ({ data: { rev: 3, base: { version: 2 } } })),
    post: vi.fn(async () => ({ data: {} })),
    patch: vi.fn(async () => ({ data: {} })),
    delete: vi.fn(),
  },
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { assetDetailKeys } from '../keys';
import { useUpdateAssetBase, useUpdateAssetCore } from '../metadata';
import { api } from '@/shared/api/apiClient';
import { useRestoreRepresentationVersion } from '../versions';

const ID = 'asset-1';

function seeded() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(assetDetailKeys.detail(ID), { assetId: ID });
  client.setQueryData(assetDetailKeys.metadata(ID), { fields: [] });
  client.setQueryData(assetDetailKeys.playback(ID, 'proxy/viewing'), { url: 'signed' });
  client.setQueryData(assetDetailKeys.playback(ID, 'still/filmstrip'), { url: 'vtt' });
  client.setQueryData(assetDetailKeys.permissions(ID), { canUpdate: true });
  client.setQueryData([...assetDetailKeys.detail(ID), 'segments', 'bars'], []);
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
  const invalidated = (key: readonly unknown[]) =>
    client.getQueryState(key)?.isInvalidated === true;
  return { client, wrapper, invalidated };
}

describe('asset-detail mutation invalidation scope', () => {
  it('a title edit refreshes the asset resource only', async () => {
    const { wrapper, invalidated } = seeded();
    const { result } = renderHook(() => useUpdateAssetCore(ID), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ title: 'new' });
    });
    await waitFor(() => expect(invalidated(assetDetailKeys.detail(ID))).toBe(true));
    expect(invalidated(assetDetailKeys.playback(ID, 'proxy/viewing'))).toBe(false);
    expect(invalidated(assetDetailKeys.playback(ID, 'still/filmstrip'))).toBe(false);
    expect(invalidated(assetDetailKeys.metadata(ID))).toBe(false);
    expect(invalidated(assetDetailKeys.permissions(ID))).toBe(false);
    expect(invalidated([...assetDetailKeys.detail(ID), 'segments', 'bars'])).toBe(false);
  });

  it('a tag edit names the base version it read and does not touch playback', async () => {
    const { wrapper, invalidated } = seeded();
    const { result } = renderHook(() => useUpdateAssetBase(ID), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ addTags: ['x'] });
    });
    await waitFor(() => expect(invalidated(assetDetailKeys.detail(ID))).toBe(true));
    expect(vi.mocked(api.patch)).toHaveBeenLastCalledWith(`assets/${ID}/base`, {
      addTags: ['x'],
      expectedVersion: 2,
    });
    expect(invalidated(assetDetailKeys.playback(ID, 'proxy/viewing'))).toBe(false);
    expect(invalidated(assetDetailKeys.playback(ID, 'still/filmstrip'))).toBe(false);
    expect(invalidated(assetDetailKeys.permissions(ID))).toBe(false);
  });

  it('restoring a representation version refreshes the asset and its playback, not metadata', async () => {
    const { wrapper, invalidated } = seeded();
    const { result } = renderHook(() => useRestoreRepresentationVersion(ID), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ repId: 'rep-1', versionId: 'ver-2' });
    });
    await waitFor(() => expect(invalidated(assetDetailKeys.detail(ID))).toBe(true));
    // The repointed representation may be what the player shows.
    expect(invalidated(assetDetailKeys.playback(ID, 'proxy/viewing'))).toBe(true);
    expect(invalidated(assetDetailKeys.metadata(ID))).toBe(false);
    expect(invalidated(assetDetailKeys.permissions(ID))).toBe(false);
  });
});
