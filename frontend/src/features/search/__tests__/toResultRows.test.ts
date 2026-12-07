/**
 * toResultRows — the per-kind row identity for the blended list.
 *
 * The projection is one line of code and the single most dangerous line in the blended search,
 * because `assetId` is NOT unique in the unified projection: an asset and every one of
 * its timeline segments carry the same one. Two failures follow from getting this wrong,
 * and both look like a rendering glitch rather than a key bug:
 *
 * - Key a moment on `assetId` and `dedupeById` (inside `VirtualCardList`) silently
 *   collapses a page of transcript hits down to one row per asset — the user sees a
 *   result count that does not match the rows on screen.
 * - Key an ASSET on `docId` (`"{tenant}:{assetId}"`) and selection, favorites, the asset
 *   bin and live-status patching all stop matching, because every one of them keys on the
 *   asset id.
 *
 * Covers a heterogeneous list keyed by document_kind.
 */
import { describe, it, expect } from 'vitest';
import { toResultRows, toSemanticCardData } from '../components/ContentResultList';
import type { AssetSearchItem, ContentSearchItem, MomentSearchItem } from '../types';

const asset = (assetId: string): AssetSearchItem => ({
  documentKind: 'asset',
  assetId,
  docId: `t-1:${assetId}`,
  title: `${assetId}.mp4`,
});

const moment = (over: Partial<MomentSearchItem> & { assetId: string }): MomentSearchItem => ({
  documentKind: 'segment',
  namespace: 'audio.transcript',
  ...over,
});

describe('toResultRows', () => {
  it('keys an asset row on assetId, not docId', () => {
    // docId is the pagination identity; the rest of the app keys on the asset id.
    expect(toResultRows([asset('a-1')])[0].id).toBe('a-1');
  });

  it('keys a moment row on its globally unique docId', () => {
    const rows = toResultRows([moment({ assetId: 'a-1', docId: 'doc-seg-9' })]);
    expect(rows[0].id).toBe('doc-seg-9');
  });

  it('gives an asset and its own moment distinct ids', () => {
    // The blended page's defining case: both documents carry assetId 'a-1'.
    const rows = toResultRows([asset('a-1'), moment({ assetId: 'a-1', docId: 'doc-seg-9' })]);
    expect(rows[0].id).not.toBe(rows[1].id);
  });

  it('keeps many moments of ONE asset distinct even with no docId', () => {
    // Every hit here shares assetId 'a-1'. A fallback that reached for the asset id would
    // produce four identical keys and one surviving row.
    const items: ContentSearchItem[] = [
      moment({ assetId: 'a-1', segmentId: 's-1' }),
      moment({ assetId: 'a-1', segmentId: 's-2' }),
      moment({ assetId: 'a-1', segmentId: 's-3', namespace: 'audio.speaker-turns' }),
      // Not even a segment id — the index breaks the tie.
      moment({ assetId: 'a-1' }),
    ];
    const ids = toResultRows(items).map((row) => row.id);
    expect(new Set(ids).size).toBe(4);
  });

  it('separates same-segment hits from different namespaces', () => {
    // Two lanes can observe the same span. They are different documents and must be
    // different rows, or the second lane's evidence disappears.
    const ids = toResultRows([
      moment({ assetId: 'a-1', segmentId: 's-1', namespace: 'audio.transcript' }),
      moment({ assetId: 'a-1', segmentId: 's-1', namespace: 'audio.speaker-turns' }),
    ]).map((row) => row.id);
    expect(new Set(ids).size).toBe(2);
  });

  it('carries the original hit through untouched', () => {
    // The row is an id plus the hit; nothing is normalized away, so the card can read
    // `documentKind` and narrow.
    const hit = moment({ assetId: 'a-1', docId: 'd', startMs: 1500, label: 'a sunset' });
    expect(toResultRows([hit])[0].item).toBe(hit);
  });

  it('preserves relevance order', () => {
    // The order IS the ranking. Grouping by kind here would discard the one thing the
    // unified projection bought — comparable scores across kinds.
    const rows = toResultRows([
      moment({ assetId: 'a-1', docId: 'd1' }),
      asset('a-2'),
      moment({ assetId: 'a-2', docId: 'd2' }),
    ]);
    expect(rows.map((r) => r.item.documentKind)).toEqual(['segment', 'asset', 'segment']);
  });

  it('routes a coalesced segment down the moment path, not the asset path', () => {
    // A segment carrying source_segment_ids is still a segment. When these were two
    // kinds, a check against 'observation' alone sent windows down the asset path where
    // they rendered as a blank card — the vocabulary collapse removes that class of bug
    // rather than fixing an instance of it.
    const rows = toResultRows([
      {
        documentKind: 'segment',
        assetId: 'a-1',
        docId: 'unit-doc',
        sourceSegmentIds: ['s-1', 's-2'],
      } as MomentSearchItem,
    ]);
    expect(rows[0].id).toBe('unit-doc');
  });
});

/**
 * Several SEMANTIC moments of one asset must stay several rows.
 *
 * This is the frontend half of the same hazard the backend had at fusion. Per-segment
 * semantic rows share `assetId` AND `docId` — they render from the same asset document and
 * are told apart only by their spans — so keying on either collapses a page of distinct
 * moments down to one row per asset, which is precisely the per-asset view that
 * per-segment retrieval exists to replace.
 *
 * The failure is silent: retrieval, merging and the API all return N moments, the list
 * renders one card, and nothing anywhere reports a dropped row.
 */
describe('semantic moment rows', () => {
  function semantic(startMs: number, endMs: number) {
    return {
      docId: 't-1:asset-1',
      documentKind: 'asset' as const,
      assetId: 'asset-1',
      startMs,
      endMs,
      semanticMoment: { startSeconds: startMs / 1000, endSeconds: endMs / 1000 },
    };
  }

  it('keys each moment by its span so none collapse', () => {
    const rows = toResultRows([
      semantic(0, 10_000),
      semantic(20_000, 30_000),
      semantic(45_000, 50_000),
    ] as never);

    expect(rows).toHaveLength(3);
    expect(new Set(rows.map((row) => row.id)).size).toBe(3);
    expect(rows.map((row) => row.id)).toEqual([
      'asset-1:0-10000',
      'asset-1:20000-30000',
      'asset-1:45000-50000',
    ]);
  });

  it('does not key them by the shared docId', () => {
    const rows = toResultRows([semantic(0, 5_000), semantic(10_000, 15_000)] as never);

    expect(rows[0].id).not.toBe(rows[1].id);
    expect(rows.every((row) => row.id !== 't-1:asset-1')).toBe(true);
  });

  it('leaves a plain asset row keyed by its asset id', () => {
    // The additive guarantee: a lexical asset hit has no span, so nothing about ordinary
    // keyword results changes.
    const rows = toResultRows([
      { docId: 't-1:asset-9', documentKind: 'asset', assetId: 'asset-9' },
    ] as never);

    expect(rows[0].id).toBe('asset-9');
  });
});

/**
 * A semantic moment's card projection.
 *
 * It renders as a MOMENT card rather than an asset card, and the reason is the poster: the
 * moment card resolves the frame at `startMs`, so the user sees the frame that actually
 * matched. An asset card would show the asset's generic thumbnail — telling them a moment
 * matched while picturing something else.
 */
describe('toSemanticCardData', () => {
  const item = {
    documentKind: 'asset' as const,
    assetId: 'asset-1',
    title: 'Caminandes_3_Llamigos.mp4',
    assetType: 'video',
    startMs: 20_000,
    endMs: 30_000,
    // The asset matched at 44 clips in the window; THIS moment is two of them.
    semanticMoment: { startSeconds: 22.5, endSeconds: 27.5, clipCount: 44 },
    merged: true,
    contributors: [
      { startMs: 20_000, endMs: 25_000, score: 0.61 },
      { startMs: 25_000, endMs: 30_000, score: 0.6 },
    ],
  };

  it('carries the merged span so the card can render a time range', () => {
    const data = toSemanticCardData(item as never, 'row-1');

    expect(data.startMs).toBe(20_000);
    expect(data.endMs).toBe(30_000);
  });

  it('leaves the text empty rather than inventing a label', () => {
    // A clip vector carries no words — it matched on pixels or waveform, or on a transcript
    // it does not return. Fabricating a label would put the asset's filename where the user
    // expects the thing that matched.
    expect(toSemanticCardData(item as never, 'row-1').text).toBe('');
  });

  it('reports several clips as a merged row', () => {
    // The span merge is why one row can stand for several clips, and the card already has a
    // "merged" affordance — reusing it beats inventing a second way to say the same thing.
    const data = toSemanticCardData(item as never, 'row-1');
    expect(data.merged).toBe(true);
    expect(data.contributorCount).toBe(2);
  });

  it("counts this moment's clips, not the asset's clip total", () => {
    // THE REGRESSION. The count came from `semanticMoment.clipCount`, the asset's total in
    // the retrieved window, so every moment of one video read "Merged from 44 segments" —
    // a 5-second moment included — and disagreed with the header's merge totals.
    expect(toSemanticCardData(item as never, 'row-1').contributorCount).not.toBe(44);
  });

  it('does not claim a merge for a single clip of a many-clip asset', () => {
    // One unmerged clip: no `merged`, no contributors, however often the asset matched.
    const single = { ...item, merged: undefined, contributors: undefined };
    const data = toSemanticCardData(single as never, 'row-1');
    expect(data.merged).toBe(false);
    expect(data.contributorCount).toBeUndefined();
  });

  it('takes the asset title, since a clip has no title of its own', () => {
    expect(toSemanticCardData(item as never, 'row-1').assetTitle).toBe('Caminandes_3_Llamigos.mp4');
  });
});
