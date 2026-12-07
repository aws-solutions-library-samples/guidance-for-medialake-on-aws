/**
 * The asset_detail context carries the focused representationId.
 *
 * Without it the agent runtime resolved `source_original` for every image edit,
 * which on assets whose source is a placeholder stub meant "remove the
 * background" always came back as "the source file is too small" — regardless of
 * which representation the user had open.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook } from '@testing-library/react';

vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));

vi.mock('@/features/asset-bin/store/assetBinStore', () => ({
  useAssetBinItems: () => [],
}));

vi.mock('@tanstack/react-query', () => ({
  useQueryClient: () => ({ getQueryData: () => undefined }),
}));

const focusedRepresentationId = vi.fn<() => string | null>();
vi.mock('@/features/asset-detail/store/assetDetailStore', () => ({
  getFocusedRepresentationId: () => focusedRepresentationId(),
}));

import { useContextPayload } from '../useContextPayload';

describe('useContextPayload — asset_detail representation', () => {
  beforeEach(() => {
    focusedRepresentationId.mockReset();
    window.history.pushState({}, '', '/assets/asset-42');
  });

  it('carries the focused representationId so an edit acts on what is on screen', () => {
    focusedRepresentationId.mockReturnValue('rep-original');

    const { result } = renderHook(() => useContextPayload());
    const ctx = result.current().activePageContext;

    expect(ctx).toMatchObject({
      type: 'asset_detail',
      assetId: 'asset-42',
      representationId: 'rep-original',
    });
  });

  it('omits the key when nothing is focused rather than asserting a null choice', () => {
    focusedRepresentationId.mockReturnValue(null);

    const { result } = renderHook(() => useContextPayload());
    const ctx = result.current().activePageContext!;

    expect(ctx.assetId).toBe('asset-42');
    expect('representationId' in ctx).toBe(false);
  });

  it('does not attach a representation to non-asset pages', () => {
    focusedRepresentationId.mockReturnValue('rep-original');
    window.history.pushState({}, '', '/search?q=cats');

    const { result } = renderHook(() => useContextPayload());
    const ctx = result.current().activePageContext!;

    expect(ctx.type).toBe('search');
    expect('representationId' in ctx).toBe(false);
  });
});
