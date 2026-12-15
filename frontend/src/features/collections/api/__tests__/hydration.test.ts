import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient } from '@tanstack/react-query';

const post = vi.hoisted(() => vi.fn());

vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: { post },
}));

import {
  ASSET_RESOLVE_CHUNK,
  ENTITY_BATCH_CHUNK,
  buildHydrationMap,
  chunk,
  fetchHydrationEntries,
  planHydration,
} from '../hydration';
import { collectionKeys } from '../keys';
import type { HydrationInput } from '../../types';

const ids = (n: number, prefix = 'a') => Array.from({ length: n }, (_, i) => `${prefix}-${i}`);

/** Echo a `found` result for every ref the call carries. */
function answerAssets() {
  post.mockImplementation(async (path: string, body: Record<string, unknown>) => {
    if (path === 'assets/resolve') {
      const refs = body.refs as { assetId: string }[];
      return {
        data: {
          results: refs.map((ref) => ({
            ref,
            decision: 'resolved',
            result: 'found',
            asset: {
              id: ref.assetId,
              kind: 'asset',
              title: `T ${ref.assetId}`,
              type: 'video',
              status: 'active',
              trashed: false,
            },
          })),
        },
      };
    }
    const entityIds = body.entityIds as string[];
    return {
      data: {
        results: entityIds.map((entityId) => ({ entityId, result: 'found', name: entityId })),
      },
    };
  });
}

beforeEach(() => {
  post.mockReset();
  answerAssets();
});

describe('chunk', () => {
  it('splits into groups of at most `size`, in order', () => {
    expect(chunk([1, 2, 3, 4, 5], 2)).toEqual([[1, 2], [3, 4], [5]]);
    expect(chunk([], 100)).toEqual([]);
  });
});

describe('planHydration', () => {
  it('chunks 250 assets into 100, 100 and 50', () => {
    const inputs: HydrationInput[] = ids(250).map((id) => ({
      refKey: `ASSET#${id}`,
      kind: 'asset',
      refId: id,
    }));
    const plan = planHydration(inputs);
    expect(plan.asset.map((c) => c.length)).toEqual([100, 100, 50]);
    expect(plan.entity).toEqual([]);
  });

  it('dedups: segments of one asset and a repeated asset share one id', () => {
    const plan = planHydration([
      { refKey: 'ASSET#a-1', kind: 'asset', refId: 'a-1' },
      { refKey: 'ASEG#a-1#T#1#2', kind: 'asset_segment', refId: 'a-1' },
      { refKey: 'ASEG#a-1#T#3#4', kind: 'asset_segment', refId: 'a-1' },
    ]);
    expect(plan.asset).toEqual([['a-1']]);
  });

  it('keeps first-seen order, so appending a page leaves earlier chunks unchanged', () => {
    const first = ids(100).map((id) => ({
      refKey: `ASSET#${id}`,
      kind: 'asset' as const,
      refId: id,
    }));
    const more = ids(10, 'b').map((id) => ({
      refKey: `ASSET#${id}`,
      kind: 'asset' as const,
      refId: id,
    }));
    const before = planHydration(first);
    const after = planHydration([...first, ...more]);
    expect(after.asset[0]).toEqual(before.asset[0]);
    expect(after.asset[1]).toHaveLength(10);
  });

  it('splits entities into chunks of 100 ids', () => {
    const inputs: HydrationInput[] = ids(101, 'e').map((id) => ({
      refKey: `ENTITY#${id}`,
      kind: 'entity',
      refId: id,
    }));
    expect(planHydration(inputs).entity.map((c) => c.length)).toEqual([ENTITY_BATCH_CHUNK, 1]);
  });
});

describe('fetchHydrationEntries', () => {
  it('sends one assets/resolve call per chunk of 100 with the display projection', async () => {
    const client = new QueryClient();
    const result = await fetchHydrationEntries(client, 'asset', ids(250));

    expect(post).toHaveBeenCalledTimes(3);
    const sizes = post.mock.calls.map(([, body]) => (body.refs as unknown[]).length);
    expect(sizes).toEqual([100, 100, 50]);
    expect(sizes.every((n) => n <= ASSET_RESOLVE_CHUNK)).toBe(true);
    expect(post.mock.calls[0][0]).toBe('assets/resolve');
    expect(post.mock.calls[0][1]).toMatchObject({ include: ['display'] });
    expect(post.mock.calls[0][1].refs[0]).toEqual({ kind: 'asset', assetId: 'a-0' });
    expect(Object.keys(result)).toHaveLength(250);
  });

  it('sends entities/batch-get with at most 100 ids', async () => {
    const client = new QueryClient();
    await fetchHydrationEntries(client, 'entity', ids(150, 'e'));
    expect(post).toHaveBeenCalledTimes(2);
    expect(post.mock.calls[0][0]).toBe('entities/batch-get');
    expect(post.mock.calls.map(([, body]) => (body.entityIds as string[]).length)).toEqual([
      100, 50,
    ]);
  });

  it('dedups ids inside one call', async () => {
    const client = new QueryClient();
    await fetchHydrationEntries(client, 'asset', ['a-1', 'a-1', 'a-2']);
    expect(post.mock.calls[0][1].refs).toHaveLength(2);
  });

  it('caches each id: a second read, or an overlapping page, fetches only what is new', async () => {
    const client = new QueryClient();
    await fetchHydrationEntries(client, 'asset', ['a-1', 'a-2']);
    post.mockClear();

    await fetchHydrationEntries(client, 'asset', ['a-1', 'a-2']);
    expect(post).not.toHaveBeenCalled();

    await fetchHydrationEntries(client, 'asset', ['a-2', 'a-3']);
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][1].refs).toEqual([{ kind: 'asset', assetId: 'a-3' }]);
  });

  it('writes each answer under its own entry key', async () => {
    const client = new QueryClient();
    await fetchHydrationEntries(client, 'asset', ['a-1']);
    expect(client.getQueryData(collectionKeys.hydration.entry('asset', 'a-1'))).toMatchObject({
      state: 'found',
    });
  });

  it('does not cache an item the server failed to look up, so the next read retries it', async () => {
    const client = new QueryClient();
    post.mockResolvedValueOnce({
      data: { results: [{ ref: { kind: 'asset', assetId: 'a-1' }, decision: 'error' }] },
    });
    const first = await fetchHydrationEntries(client, 'asset', ['a-1']);
    expect(first).toEqual({});

    answerAssets();
    const second = await fetchHydrationEntries(client, 'asset', ['a-1']);
    expect(second['a-1'].state).toBe('found');
  });

  it('keeps assets and entities with the same id apart', async () => {
    const client = new QueryClient();
    await fetchHydrationEntries(client, 'asset', ['x']);
    await fetchHydrationEntries(client, 'entity', ['x']);
    expect(post).toHaveBeenCalledTimes(2);
  });
});

describe('buildHydrationMap', () => {
  it('keys the map by refKey and gives a segment its asset summary', () => {
    const inputs: HydrationInput[] = [
      { refKey: 'ASSET#a-1', kind: 'asset', refId: 'a-1' },
      { refKey: 'ASEG#a-1#T#1#2', kind: 'asset_segment', refId: 'a-1' },
      { refKey: 'ENTITY#e-1', kind: 'entity', refId: 'e-1' },
      { refKey: 'ASSET#missing', kind: 'asset', refId: 'missing' },
    ];
    const map = buildHydrationMap(inputs, {
      asset: { 'a-1': { state: 'found' }, gone: { state: 'not_found' } },
      entity: { 'e-1': { state: 'trashed' } },
    });
    expect(map['ASSET#a-1'].state).toBe('found');
    expect(map['ASEG#a-1#T#1#2'].state).toBe('found');
    expect(map['ENTITY#e-1'].state).toBe('trashed');
    expect(map['ASSET#missing']).toBeUndefined();
  });
});
