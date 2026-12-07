/**
 * A collection tile opens what it names: a segment opens its asset AT the segment, with
 * its time range, duration and a readable "added" date on the tile.
 */
import type { ReactNode } from 'react';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const links: Array<Record<string, unknown>> = [];
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, ...props }: { children: ReactNode } & Record<string, unknown>) => {
    links.push(props);
    return (
      <a
        href="#"
        aria-label={props['aria-label'] as string}
        data-testid={props['data-testid'] as string}
      >
        {children}
      </a>
    );
  },
}));
const poster = vi.hoisted(() => vi.fn());
vi.mock('@/shared/media/useAssetPoster', () => ({
  useAssetPoster: (opts: unknown) => {
    poster(opts);
    return {
      url: 'https://cdn/frame-7.jpg',
      source: 'frame',
      frameAtSeconds: 7,
      isResolving: false,
    };
  },
}));

import { CollectionItemTile } from '../components/CollectionItemTile';

const segment = {
  ref: {
    kind: 'asset_segment' as const,
    assetId: 'a-1',
    extent: {
      kind: 'time_range' as const,
      timeRange: {
        start_time: { value: 7340, rate: 1000 },
        duration: { value: 3109, rate: 1000 },
      },
    },
  },
  refKey: 'ASEG#a-1#T#0000000007340000#0000000010449000',
  provenance: [{ namespace: 'audio.transcript' }],
  addedAt: new Date(Date.now() - 2 * 3600_000).toISOString(),
};

const tile = (member: Parameters<typeof CollectionItemTile>[0]['member'], assetType = 'video') =>
  render(
    <ul>
      <CollectionItemTile
        member={member}
        info={
          { displayName: 'harbour.mp4', thumbnailUrl: 'https://cdn/poster.jpg', assetType } as never
        }
        unavailable={false}
        isEnriching={false}
        collection={{ id: 'c-1', name: 'Reel' }}
        canEdit
        removing={false}
        onRemove={() => {}}
      />
    </ul>
  );

describe('CollectionItemTile', () => {
  it('opens a segment on its asset at the segment, from the collection', () => {
    links.length = 0;
    tile(segment);
    expect(links[0]).toMatchObject({
      to: '/assets/$assetId',
      params: { assetId: 'a-1' },
      search: {
        source: 'collection',
        sourceId: 'c-1',
        sourceName: 'Reel',
        seg: 't:7.34-10.449',
        lane: 'audio.transcript',
      },
    });
    expect(screen.getByTestId('open-item')).toHaveAccessibleName(
      /Play Segment, 00:00:07.340 → 00:00:10.449, of harbour.mp4/
    );
  });

  it('shows the time range, a readable duration and when it was added', () => {
    tile(segment);
    expect(screen.getByTestId('segment-extent')).toHaveTextContent('00:00:07.340 → 00:00:10.449');
    const details = screen.getByText(/from audio\.transcript/);
    expect(details.textContent).toMatch(/^3s · from audio\.transcript · added 2 hours ago$/);
    expect(details.textContent).not.toMatch(/\dT\d/);
  });

  it('shows the frame at the in point for a segment of a video', () => {
    poster.mockClear();
    const { container } = tile(segment);
    expect(poster).toHaveBeenCalledWith(expect.objectContaining({ seconds: 7.34, enabled: true }));
    expect(container.querySelector('img')).toHaveAttribute('src', 'https://cdn/frame-7.jpg');
  });

  it('opens a whole asset on its page, with its poster', () => {
    links.length = 0;
    const { container } = tile({ ref: { kind: 'asset', assetId: 'a-2' }, refKey: 'ASSET#a-2' });
    expect(links[0]).toMatchObject({ params: { assetId: 'a-2' } });
    expect((links[0].search as Record<string, unknown>).seg).toBeUndefined();
    expect(container.querySelector('img')).toHaveAttribute('src', 'https://cdn/poster.jpg');
    expect(screen.queryByTestId('segment-extent')).toBeNull();
  });
});
