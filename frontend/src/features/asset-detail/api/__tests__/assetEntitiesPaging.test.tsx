/**
 * `useAssetEntities` paging — the merge, which is the part that can look right and be
 * wrong.
 *
 * The server paginates the LINKS and groups whatever landed on the page, so one
 * relationship type routinely spans several pages and reappears on each. Measured on a
 * real episode: page one was 50 `contains-scene` rows, page two was 26 more
 * `contains-scene` plus the 12 `has-participant` actors. Naively concatenating the
 * pages' group arrays renders two "Contains scene" headings with a split list under
 * each, and `count` describes a SLICE rather than the group — both of which read as
 * data, not as a paging artefact.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const get = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: { get: (...args: unknown[]) => get(...args) },
}));

import { useAssetEntities } from '../entities';

let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);

const link = (id: string, type: string, name: string) => ({
  relationshipId: id,
  entityId: `ent-${id}`,
  entityType: type === 'has-participant' ? 'person' : 'scene',
  name,
  relationshipType: type,
  attributes: {},
});

const page = (
  groups: { relationshipType: string; count: number; links: unknown[] }[],
  nextCursor: string | null
) => ({
  data: {
    assetId: 'a1',
    groups,
    pagination: { nextCursor, hasMore: nextCursor !== null, pageSize: 50 },
  },
});

describe('useAssetEntities paging', () => {
  beforeEach(() => {
    get.mockReset();
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  });

  it('follows the next page on its own, and asks with the cursor', async () => {
    // Both pages armed BEFORE render: the hook follows the cursor without being asked,
    // so a mock armed after the first assertion would be racing it.
    get
      .mockResolvedValueOnce(
        page(
          [
            {
              relationshipType: 'contains-scene',
              count: 1,
              links: [link('r1', 'contains-scene', 'Scene 1')],
            },
          ],
          'CURSOR-2'
        )
      )
      .mockResolvedValueOnce(
        page(
          [
            {
              relationshipType: 'has-participant',
              count: 1,
              links: [link('r2', 'has-participant', 'An Actor')],
            },
          ],
          null
        )
      );
    const { result } = renderHook(() => useAssetEntities('a1'), { wrapper });
    await waitFor(() => expect(result.current.groups).toHaveLength(2));
    // The first request carries no cursor — a cursor-less first page is what the
    // server's `offset 0` default means.
    expect(get.mock.calls[0][0]).toBe('entities/assets/a1/relationships');
    expect(get.mock.calls[1][0]).toContain('cursor=CURSOR-2');
    expect(result.current.hasNextPage).toBe(false);
  });

  it('shows a type that exists only on page two WITHOUT being asked', async () => {
    /*
     * The reported bug, end to end. A viewer who must click to discover that the cast
     * exists sees an asset with no cast — which is indistinguishable from the asset
     * genuinely having none. Measured on a real episode: page one was 50
     * `contains-scene` rows and all 14 recognised actors were on page two.
     */
    get
      .mockResolvedValueOnce(
        page(
          [
            {
              relationshipType: 'contains-scene',
              count: 50,
              links: Array.from({ length: 50 }, (_, i) =>
                link(`s${i}`, 'contains-scene', `Scene ${i}`)
              ),
            },
          ],
          'CURSOR-2'
        )
      )
      .mockResolvedValueOnce(
        page(
          [
            {
              relationshipType: 'has-participant',
              count: 2,
              links: [
                link('p1', 'has-participant', 'An Actor'),
                link('p2', 'has-participant', 'Another Actor'),
              ],
            },
          ],
          null
        )
      );
    const { result } = renderHook(() => useAssetEntities('a1'), { wrapper });
    await waitFor(() =>
      expect(result.current.groups.map((g) => g.relationshipType)).toContain('has-participant')
    );
    const people = result.current.groups.find((g) => g.relationshipType === 'has-participant')!;
    expect(people.links).toHaveLength(2);
  });

  it('stops following after the bound and leaves the rest to the caller', async () => {
    /*
     * Bounded on purpose: the route resolves each link's target entity with its own
     * read, so following pages is a latency cost and an asset with hundreds of scenes
     * must not block the tab on a dozen sequential round-trips. Past the bound the
     * button is still there and now means what it says.
     */
    for (let i = 0; i < 12; i += 1) {
      get.mockResolvedValueOnce(
        page(
          [
            {
              relationshipType: 'contains-scene',
              count: 1,
              links: [link(`r${i}`, 'contains-scene', `Scene ${i}`)],
            },
          ],
          `CURSOR-${i + 2}`
        )
      );
    }
    const { result } = renderHook(() => useAssetEntities('a1'), { wrapper });
    await waitFor(() => expect(result.current.hasNextPage).toBe(true));
    // Settle, then assert it stopped rather than walking every page.
    await waitFor(() => expect(result.current.isFetchingNextPage).toBe(false));
    expect(get.mock.calls.length).toBeLessThanOrEqual(5);
    expect(result.current.hasNextPage).toBe(true);
  });

  it('merges a type that spans two pages into ONE group, and recounts it', async () => {
    get
      .mockResolvedValueOnce(
        page(
          [
            {
              relationshipType: 'contains-scene',
              count: 2,
              links: [
                link('r1', 'contains-scene', 'Scene 1'),
                link('r2', 'contains-scene', 'Scene 2'),
              ],
            },
          ],
          'CURSOR-2'
        )
      )
      .mockResolvedValueOnce(
        page(
          [
            {
              relationshipType: 'contains-scene',
              count: 1,
              links: [link('r3', 'contains-scene', 'Scene 3')],
            },
            {
              relationshipType: 'has-participant',
              count: 1,
              links: [link('r4', 'has-participant', 'An Actor')],
            },
          ],
          null
        )
      );
    const { result } = renderHook(() => useAssetEntities('a1'), { wrapper });
    await waitFor(() => expect(result.current.groups).toHaveLength(2));

    const scenes = result.current.groups.find((g) => g.relationshipType === 'contains-scene')!;
    expect(scenes.links.map((l) => l.relationshipId)).toEqual(['r1', 'r2', 'r3']);
    // The group's own total, not the sum of two per-page counts that each described a
    // slice.
    expect(scenes.count).toBe(3);
    const people = result.current.groups.find((g) => g.relationshipType === 'has-participant')!;
    expect(people.links).toHaveLength(1);
  });

  it('does not duplicate a link redelivered on two pages', async () => {
    // A refetch while the user is paging can legitimately re-deliver a row, and the
    // list keys on `relationshipId` — a duplicate key renders twice and breaks React's
    // reconciliation besides.
    const row = link('r1', 'contains-scene', 'Scene 1');
    get
      .mockResolvedValueOnce(
        page([{ relationshipType: 'contains-scene', count: 1, links: [row] }], 'CURSOR-2')
      )
      .mockResolvedValueOnce(
        page(
          [
            {
              relationshipType: 'contains-scene',
              count: 2,
              links: [row, link('r2', 'contains-scene', 'Scene 2')],
            },
          ],
          null
        )
      );
    const { result } = renderHook(() => useAssetEntities('a1'), { wrapper });
    await waitFor(() => expect(result.current.groups[0].links).toHaveLength(2));
    expect(result.current.groups[0].links.map((l) => l.relationshipId)).toEqual(['r1', 'r2']);
  });

  it('is a structural empty, not an error, when the asset has no links', async () => {
    get.mockResolvedValueOnce(page([], null));
    const { result } = renderHook(() => useAssetEntities('a1'), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.groups).toEqual([]);
    expect(result.current.hasNextPage).toBe(false);
  });

  it('treats a page with no pagination block as the last one', async () => {
    // Defensive about the envelope rather than about the server: an older deployment
    // that omits `pagination` must read as "that is everything", not as a stuck button.
    get.mockResolvedValueOnce({ data: { assetId: 'a1', groups: [] } });
    const { result } = renderHook(() => useAssetEntities('a1'), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.hasNextPage).toBe(false);
  });
});
