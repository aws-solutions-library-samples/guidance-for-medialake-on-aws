import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';

const m = vi.hoisted(() => ({ get: vi.fn(), hydrated: {} as Record<string, unknown> }));

vi.mock('@/shared/api', () => ({ api: { get: m.get } }));
vi.mock('@/utils/logger', () => ({ logger: { error: vi.fn(), warn: vi.fn(), info: vi.fn() } }));
vi.mock('../../api', () => ({
  useHydratedItems: (inputs: unknown[]) => ({ map: m.hydrated, inputs }),
}));

import { acquireCoverImage } from '../coverImageCache';
import { coverHydrationInput, useCollectionCoverImages } from '../useCoverImages';
import type { CollectionCover } from '../../types';

const FAR = '2999-01-01T00:00:00Z';

const upload = (id: string) => ({
  source: 'upload' as const,
  hasImage: true as const,
  imagePath: `/collections/${id}/cover/poster/image-url`,
  width: null,
  height: null,
  setAt: '2026-01-01',
});

const cover = (poster: CollectionCover['poster']): CollectionCover => ({
  poster,
  banner: { source: 'auto', refs: [] },
  square: { source: 'auto', refs: [] },
});

beforeEach(() => {
  let n = 0;
  m.hydrated = {};
  m.get.mockImplementation(() =>
    Promise.resolve({ data: { url: `https://store.example/cover-${++n}`, expiresAt: FAR } })
  );
});
afterEach(() => vi.clearAllMocks());

describe('coverImageCache', () => {
  it('shares one lookup between holders and drops it after the last release', async () => {
    const a = acquireCoverImage('/collections/c1/cover/poster/image-url', 'v1');
    const b = acquireCoverImage('/collections/c1/cover/poster/image-url', 'v1');
    expect(m.get).toHaveBeenCalledTimes(1);
    const [urlA, urlB] = await Promise.all([a.promise, b.promise]);
    expect(urlA).toBe(urlB);

    a.release();
    b.release();
    // Nobody holds it any more: the next holder looks the URL up again.
    const c = acquireCoverImage('/collections/c1/cover/poster/image-url', 'v1');
    expect(m.get).toHaveBeenCalledTimes(2);
    await c.promise;
    c.release();
  });

  it('looks a URL up again when the one held is about to expire', async () => {
    m.get.mockImplementation(() =>
      Promise.resolve({
        data: {
          url: `https://store.example/short-${m.get.mock.calls.length}`,
          expiresAt: new Date(Date.now() + 10_000).toISOString(),
        },
      })
    );
    const a = acquireCoverImage('/collections/c2/cover/poster/image-url', 'v1');
    await a.promise;
    // Inside the 30 s safety margin: not handed out again.
    const b = acquireCoverImage('/collections/c2/cover/poster/image-url', 'v1');
    expect(m.get).toHaveBeenCalledTimes(2);
    expect(await b.promise).not.toBe(await a.promise);
    a.release();
    b.release();
  });

  it('sends the lookup through the api client, so no credentials reach the bucket', async () => {
    const a = acquireCoverImage('/collections/c3/cover/banner/image-url', 'v1');
    expect(m.get).toHaveBeenCalledWith(
      'collections/c3/cover/banner/image-url',
      expect.objectContaining({ signal: expect.any(AbortSignal) })
    );
    await a.promise;
    a.release();
  });

  it('fetches again when the stored image version changes', async () => {
    const a = acquireCoverImage('/collections/c1/cover/poster/image-url', 'v1');
    const b = acquireCoverImage('/collections/c1/cover/poster/image-url', 'v2');
    expect(m.get).toHaveBeenCalledTimes(2);
    await Promise.all([a.promise, b.promise]);
    a.release();
    b.release();
  });

  it('aborts a lookup released before it finished', async () => {
    let signal: AbortSignal | undefined;
    m.get.mockImplementation((_path: string, options: { signal: AbortSignal }) => {
      signal = options.signal;
      return new Promise(() => undefined);
    });
    const hold = acquireCoverImage('/collections/c9/cover/poster/image-url');
    hold.release();
    expect(signal?.aborted).toBe(true);
  });
});

describe('coverHydrationInput', () => {
  it('resolves assets and the first auto ref, and nothing for an upload', () => {
    expect(coverHydrationInput({ source: 'asset', assetId: 'a1' })).toEqual({
      refKey: 'ASSET#a1',
      kind: 'asset',
      refId: 'a1',
    });
    expect(coverHydrationInput({ source: 'auto', refs: [{ refKey: 'ASSET#a2' }] })).toEqual({
      refKey: 'ASSET#a2',
      kind: 'asset',
      refId: 'a2',
    });
    expect(coverHydrationInput(upload('c1'))).toBeNull();
  });
});

describe('useCollectionCoverImages', () => {
  it('gives each collection its uploaded URL, asset thumbnail or first-item thumbnail', async () => {
    m.hydrated = {
      'ASSET#a1': {
        state: 'found',
        summary: { kind: 'asset', id: 'a1', title: 'A', thumbnailPath: '/thumb/a1.jpg' },
      },
      'ASSET#first': {
        state: 'found',
        summary: { kind: 'asset', id: 'first', title: 'F', thumbnailPath: '/thumb/first.jpg' },
      },
    };
    const collections = [
      { id: 'up', cover: cover(upload('up')) },
      { id: 'as', cover: cover({ source: 'asset', assetId: 'a1' }) },
      { id: 'au', cover: cover({ source: 'auto', refs: [{ refKey: 'ASSET#first' }] }) },
      { id: 'none', cover: cover({ source: 'auto', refs: [] }) },
    ];
    const { result, unmount } = renderHook(() => useCollectionCoverImages(collections));
    await waitFor(() => expect(result.current.up).toMatch(/^https:\/\/store\.example\/cover-/));
    expect(result.current.as).toBe('/thumb/a1.jpg');
    expect(result.current.au).toBe('/thumb/first.jpg');
    expect(result.current.none).toBeUndefined();
    unmount();
  });
});
