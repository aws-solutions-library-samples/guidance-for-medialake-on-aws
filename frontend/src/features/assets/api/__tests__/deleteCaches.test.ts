/**
 * A deleted asset leaves every cached search list — the assets browse page included —
 * immediately, because the search index is updated asynchronously and a refetch would
 * still return it.
 */
import { describe, expect, it } from 'vitest';
import { QueryClient } from '@tanstack/react-query';
import { removeAssetsFromSearchCaches } from '../index';
import { assetBrowseKeys } from '../browse';
import { searchKeys } from '@/features/search/api';

type Infinite = { pages: { items: { assetId: string; documentKind: string }[] }[] };

describe('removeAssetsFromSearchCaches', () => {
  it('removes the asset and its moments from every page of every search list', () => {
    const client = new QueryClient();
    const browse = assetBrowseKeys.list({ sort: 'createdAt', order: 'desc', fields: [] });
    const blended = [...searchKeys.results(), { q: 'x' }];
    const data: Infinite = {
      pages: [
        {
          items: [
            { assetId: 'a1', documentKind: 'asset' },
            { assetId: 'a2', documentKind: 'asset' },
          ],
        },
        {
          items: [
            { assetId: 'a1', documentKind: 'segment' },
            { assetId: 'a3', documentKind: 'asset' },
          ],
        },
      ],
    };
    client.setQueryData(browse, data);
    client.setQueryData(blended, data);

    removeAssetsFromSearchCaches(client, ['a1']);

    for (const key of [browse, blended]) {
      const ids = client
        .getQueryData<Infinite>(key)!
        .pages.flatMap((p) => p.items.map((i) => i.assetId));
      expect(ids).toEqual(['a2', 'a3']);
    }
  });

  it('leaves unrelated caches and untouched pages referentially identical', () => {
    const client = new QueryClient();
    const key = assetBrowseKeys.list({ sort: 'createdAt', order: 'desc', fields: [] });
    const untouched = { items: [{ assetId: 'b', documentKind: 'asset' }] };
    client.setQueryData(key, { pages: [untouched] });
    client.setQueryData([...searchKeys.all, 'capabilities', null], { sorts: [] });

    removeAssetsFromSearchCaches(client, ['zzz']);

    expect(client.getQueryData<{ pages: unknown[] }>(key)!.pages[0]).toBe(untouched);
    expect(client.getQueryData([...searchKeys.all, 'capabilities', null])).toEqual({ sorts: [] });
  });
});
