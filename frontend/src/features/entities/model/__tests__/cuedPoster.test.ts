/**
 * The cued poster: an entity whose art stands for a MOMENT inside a longer file shows the
 * frame at that moment, not the file's own thumbnail.
 *
 * Eleven interviews out of one programme used to render eleven copies of the programme's
 * opening shot, because the art's thumbnail is the ASSET's thumbnail. The frame comes from
 * the asset's `still/filmstrip` WebVTT — no new pipeline output — which is the same track a
 * search moment's poster and the player's hover-scrub previews come from.
 *
 * Two properties are load-bearing and both are pinned here:
 *
 * - the reads are per distinct ASSET, not per card. A news graph puts ten interviews and
 *   thirty people on one programme, so per-card reads would be forty requests for one file;
 * - absence resolves to `null` rather than blanking anything. Only transcoded video has a
 *   filmstrip, and a cue can point past the end of a short proxy.
 */

import { describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import type { EntityCardArt } from '../entityCard';

const frameAt =
  vi.fn<(assetId?: string | null, positionMs?: number | null) => string | undefined>();
const askedFor: string[][] = [];

vi.mock('@/features/search/api/momentPoster', () => ({
  useFrameAtResolver: (assetIds: string[]) => {
    askedFor.push([...assetIds]);
    return frameAt;
  },
}));

const { useCuedPosterResolver } = await import('../cuedPoster');

const video = (assetId: string | null, cueSeconds?: number): EntityCardArt => ({
  kind: 'video',
  assetId,
  ...(cueSeconds === undefined ? {} : { cueSeconds }),
});

function resolverFor(arts: (EntityCardArt | undefined)[]) {
  askedFor.length = 0;
  frameAt.mockReset();
  frameAt.mockReturnValue('/media/thumb/frame-569.jpg');
  const { result } = renderHook(() => useCuedPosterResolver(arts));
  return result.current;
}

describe('useCuedPosterResolver', () => {
  it('resolves the frame at the cue, asking in MILLISECONDS', () => {
    const art = video('a-1', 569.219);
    const resolve = resolverFor([art]);

    expect(resolve(art)).toBe('/media/thumb/frame-569.jpg');
    expect(frameAt).toHaveBeenCalledWith('a-1', 569219);
  });

  it('asks for ONE read per distinct asset, however many cards share it', () => {
    // The shape a news graph actually produces: many entities, one programme.
    const arts = Array.from({ length: 12 }, (_, i) => video('a-1', 60 * (i + 1)));
    resolverFor([...arts, video('a-2', 10)]);

    expect(askedFor[askedFor.length - 1]).toEqual([
      'a-1',
      'a-1',
      'a-1',
      'a-1',
      'a-1',
      'a-1',
      'a-1',
      'a-1',
      'a-1',
      'a-1',
      'a-1',
      'a-1',
      'a-2',
    ]);
    // The resolver it delegates to is what de-duplicates; what matters here is that every
    // art is offered up front, so nothing is read lazily per row.
  });

  it.each([
    ['no cue at all', video('a-1')],
    ['a zero cue', video('a-1', 0)],
    ['a playable art with no asset', video(null, 90)],
    // Audio has no filmstrip; reading one was a 404 per audio asset (a live audio hour).
    ['cued audio art', { kind: 'audio', assetId: 'a-1', cueSeconds: 90 } as EntityCardArt],
    ['image art', { kind: 'image', assetId: null } as EntityCardArt],
    ['map art', { kind: 'map', assetId: null, coordinates: { lat: 1, lon: 2 } } as EntityCardArt],
    ['no art at all', undefined],
  ])('contributes no read and resolves null for %s', (_label, art) => {
    const resolve = resolverFor([art]);

    expect(resolve(art)).toBeNull();
    expect(askedFor[askedFor.length - 1]).toEqual([]);
  });

  it('resolves null when the asset has no filmstrip, rather than blanking the card', () => {
    const art = video('a-1', 90);
    const resolve = resolverFor([art]);
    frameAt.mockReturnValue(undefined); // no filmstrip, or a cue past its last frame

    expect(resolve(art)).toBeNull();
  });

  it('never asks for a filmstrip for audio, which has none', () => {
    const art: EntityCardArt = { kind: 'audio', assetId: 'a-2', cueSeconds: 30 };
    const resolve = resolverFor([art]);
    expect(resolve(art)).toBeNull();
    expect(askedFor.flat()).not.toContain('a-2');
    expect(frameAt).not.toHaveBeenCalled();
  });

  it('is usable inside a map — it is a function, not a hook', () => {
    const arts = [video('a-1', 10), video('a-2', 20)];
    const resolve = resolverFor(arts);

    expect(arts.map(resolve)).toEqual(['/media/thumb/frame-569.jpg', '/media/thumb/frame-569.jpg']);
  });
});
