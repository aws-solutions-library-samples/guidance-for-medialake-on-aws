/**
 * Where a blended result row opens.
 *
 * Two things are load-bearing and neither is obvious from the shape of the data:
 *
 * 1. **A moment opens its owning ASSET, never its own document id.** A segment
 *    document's id (`"{tenant}:{assetId}:{namespace}:…"`) is not an addressable route;
 *    navigating to it 404s. The asset id is shared by the asset row and every moment
 *    inside it, which is exactly why the row KEY differs from the row TARGET.
 * 2. **A moment carries its in point as `?t=`, in seconds.** Without it the click
 *    lands at 0:00 and the user has to find the transcript line again by hand, which
 *    is most of the value of having searched for it. Seconds because that is what the
 *    player's seek takes and what every other media URL on the web uses.
 *
 * The absent-`startMs` case is not defensive noise: `startMs` is optional on the wire
 * type, and `t=NaN` fails the asset route's zod search validation — so a single
 * malformed moment would take the whole navigation down rather than merely opening at
 * the start.
 */

import { describe, expect, it } from 'vitest';

import { resultRowTarget } from '../components/ContentResultList';
import type { AssetSearchItem, MomentSearchItem } from '../types';

function asset(overrides: Partial<AssetSearchItem> = {}): AssetSearchItem {
  return {
    docId: 't-1:019fec7c0248_3c05056ceb2d',
    documentKind: 'asset',
    assetId: '019fec7c0248_3c05056ceb2d',
    score: 4.2,
    ...overrides,
  } as AssetSearchItem;
}

function moment(overrides: Partial<MomentSearchItem> = {}): MomentSearchItem {
  return {
    docId: 't-1:019fec7c0248_3c05056ceb2d:audio.transcript:seg-7',
    documentKind: 'segment',
    assetId: '019fec7c0248_3c05056ceb2d',
    namespace: 'audio.transcript',
    segmentId: 'seg-7',
    startMs: 12_500,
    endMs: 15_000,
    label: 'The quarterly dividend was approved.',
    score: 3.1,
    ...overrides,
  } as MomentSearchItem;
}

describe('an asset row', () => {
  it('opens the asset with no time offset', () => {
    expect(resultRowTarget(asset())).toEqual({
      to: '/assets/$assetId',
      params: { assetId: '019fec7c0248_3c05056ceb2d' },
      search: { source: 'search' },
    });
  });

  it('never sends t, even if the payload carried a stray startMs', () => {
    // The shared base type makes every field optional on every kind, so an indexer
    // change could put one there. An asset is not a time interval; seeking into it
    // from a whole-asset hit would be inventing a position the search never matched.
    const strayed = asset({ startMs: 9_000 } as Partial<AssetSearchItem>);
    expect(resultRowTarget(strayed).search).toEqual({ source: 'search' });
  });
});

describe('a moment row', () => {
  it('opens its OWNING ASSET at its in point, in seconds', () => {
    expect(resultRowTarget(moment())).toEqual({
      to: '/assets/$assetId',
      params: { assetId: '019fec7c0248_3c05056ceb2d' },
      search: { source: 'search', t: 12.5, seg: 't:12.5-15', lane: 'audio.transcript' },
    });
  });

  it('does not navigate to its own document id', () => {
    const target = resultRowTarget(moment());
    expect(target.params.assetId).not.toContain(':');
    expect(target.params.assetId).not.toBe(moment().docId);
  });

  it('opens at the start of the media when the in point is 0', () => {
    // Distinct from "no in point": a cue at 0.0 is a real position, and `t: 0` must
    // survive rather than being treated as falsy and dropped.
    expect(resultRowTarget(moment({ startMs: 0 })).search).toEqual({
      source: 'search',
      t: 0,
      seg: 't:0-15',
      lane: 'audio.transcript',
    });
  });

  it('keeps sub-second precision', () => {
    expect(resultRowTarget(moment({ startMs: 12_340 })).search).toEqual({
      source: 'search',
      t: 12.34,
      seg: 't:12.34-15',
      lane: 'audio.transcript',
    });
  });

  it.each([
    ['absent', undefined],
    ['not a number', Number.NaN],
    ['infinite', Number.POSITIVE_INFINITY],
    ['negative', -1_000],
  ])('omits t entirely when the in point is %s', (_label, startMs) => {
    // t=NaN fails the route's zod validation, so a bad offset must degrade to "open at
    // the start" rather than breaking the navigation.
    const target = resultRowTarget(moment({ startMs: startMs as number | undefined }));
    expect(target.search).toEqual({ source: 'search' });
    expect('t' in target.search).toBe(false);
  });

  it('works for a chunk as well as an observation', () => {
    // Both are moments; the kind only affects how the row is labelled and counted.
    expect(resultRowTarget(moment({ documentKind: 'segment' })).search).toEqual({
      source: 'search',
      t: 12.5,
      seg: 't:12.5-15',
      lane: 'audio.transcript',
    });
  });
});

/**
 * A SEMANTIC moment: an asset hit that came back because a clip matched.
 *
 * `documentKind` is `'asset'` and that is not a mistake in the fixture — it is the wire
 * shape. A vector lane joins its clips to the asset document because a clip has no
 * document of its own, so the row arrives labelled `asset` and `isMomentItem` cannot see
 * it. Reading the kind alone is what sent every semantic result to 0:00.
 */
function semanticMoment(overrides: Partial<AssetSearchItem> = {}): AssetSearchItem {
  return {
    docId: 't-1:019fec7c0248_3c05056ceb2d',
    documentKind: 'asset',
    assetId: '019fec7c0248_3c05056ceb2d',
    score: 0.031,
    // The MERGED span — several abutting clips of one continuous passage.
    startMs: 20_000,
    endMs: 30_000,
    semanticMoment: {
      score: 0.71,
      // The best clip INSIDE that span, which is where the player should open.
      startSeconds: 22.5,
      endSeconds: 27.5,
      representation: 'visual',
      routeAlias: 'video-visual-segment',
      clipCount: 9,
    },
    ...overrides,
  } as AssetSearchItem;
}

describe('a semantic moment row', () => {
  it('opens its asset at the BEST CLIP, not at the start of the merged span', () => {
    // 22.5 rather than 20.0. Seeking to the span's start would drop the user before the
    // part that actually matched — and on a long merged moment that is the difference
    // between landing on the answer and landing near it.
    expect(resultRowTarget(semanticMoment())).toEqual({
      to: '/assets/$assetId',
      params: { assetId: '019fec7c0248_3c05056ceb2d' },
      // `seg` is the merged span (identity); `t` is the best clip (seek). No `lane`: a
      // semantic moment has no row behind it.
      search: { source: 'search', t: 22.5, te: 30, seg: 't:20-30' },
    });
  });

  it('carries the merged span as `te` so the player can mark it', () => {
    // The span is what the user needs to SEE: landing mid-passage with no highlight
    // leaves them unable to tell how much of what they are hearing is the match.
    expect(resultRowTarget(semanticMoment()).search.te).toBe(30);
  });

  it('falls back to the span start when the clip has no start of its own', () => {
    const noClipStart = semanticMoment({
      semanticMoment: { score: 0.5, startSeconds: null, endSeconds: null },
    } as Partial<AssetSearchItem>);

    expect(resultRowTarget(noClipStart).search.t).toBe(20);
  });

  it('omits `te` when the span would end at or before the seek point', () => {
    // A highlight the playhead has already passed reads as a bug rather than as missing
    // data, so the malformed span is dropped and the seek is kept.
    const inverted = semanticMoment({
      startMs: 30_000,
      endMs: 30_000,
      semanticMoment: { startSeconds: 30 },
    } as Partial<AssetSearchItem>);

    const target = resultRowTarget(inverted);
    expect(target.search.t).toBe(30);
    expect(target.search.te).toBeUndefined();
    // A zero-length span is an instant, not a range.
    expect(target.search.seg).toBe('p:30');
  });

  it('is still an asset row when it carries no interval', () => {
    // `semanticMoment` without a span cannot be seeked to or highlighted. Treating it as a
    // moment would produce a link back to 0:00 dressed up as a moment.
    const spanless = asset({
      semanticMoment: { score: 0.5 },
    } as Partial<AssetSearchItem>);

    expect(resultRowTarget(spanless).search).toEqual({ source: 'search' });
  });
});

describe('the moment identity', () => {
  it("names the lane of the highest-scoring contributor, not the row's own", () => {
    const merged = moment({
      namespace: 'audio.transcript',
      contributors: [
        { namespace: 'audio.transcript', score: 1.0 },
        { namespace: 'editorial.stories', score: 2.5 },
      ],
    });
    expect(resultRowTarget(merged).search.lane).toBe('editorial.stories');
  });

  it('omits seg and lane when the moment has no usable interval', () => {
    const target = resultRowTarget(moment({ startMs: undefined, endMs: undefined }));
    expect(target.search).toEqual({ source: 'search' });
  });

  it('spells a moment with no end as a time point', () => {
    expect(resultRowTarget(moment({ endMs: undefined })).search.seg).toBe('p:12.5');
  });
});
