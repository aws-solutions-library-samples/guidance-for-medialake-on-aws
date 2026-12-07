/**
 * The assets browse cache is reached by live `asset.status` frames.
 *
 * The page moved off `assetQueryKeys` onto a `searchKeys`-rooted key; this pins that the
 * websocket patcher (which walks `searchKeys.all`) still flips a visible card's status
 * in place, so processing progress keeps updating on the assets page.
 */
import { describe, expect, it, vi } from 'vitest';
import { QueryClient } from '@tanstack/react-query';

vi.mock('@/features/auth', () => ({ useAuthUser: () => null }));

import { applyStatusFrame } from '@/shared/components/cards/status/useAssetStatusLive';
import { assetBrowseKeys } from '../browse';

describe('assets browse cache and live status', () => {
  it('a status frame patches the matching card in every loaded page', () => {
    const client = new QueryClient();
    const key = assetBrowseKeys.list({ sort: 'createdAt', order: 'desc', fields: ['title'] });
    client.setQueryData(key, {
      pageParams: [undefined, 'c2'],
      pages: [
        { items: [{ documentKind: 'asset', assetId: 'a1', status: 'processing' }] },
        { items: [{ documentKind: 'asset', assetId: 'a2', status: 'processing' }] },
      ],
    });

    applyStatusFrame(client, {
      type: 'asset.status',
      assetId: 'a2',
      status: 'active',
      progress: 100,
    } as Parameters<typeof applyStatusFrame>[1]);

    const data = client.getQueryData<{ pages: { items: Record<string, unknown>[] }[] }>(key);
    expect(data?.pages[0].items[0]).toMatchObject({ assetId: 'a1', status: 'processing' });
    expect(data?.pages[1].items[0]).toMatchObject({
      assetId: 'a2',
      status: 'active',
      progress: 100,
    });
  });
});
