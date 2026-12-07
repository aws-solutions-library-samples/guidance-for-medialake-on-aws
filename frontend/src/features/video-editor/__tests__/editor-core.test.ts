import { describe, expect, it } from 'vitest';
import {
  StaticUrlProvider,
  buildPlaybackSegments,
  createEmptyDocument,
  executeCommand,
  getActiveVideoClipAt,
  getSnapPoints,
  mapTimelineToSource,
  resolveSeekTarget,
  resolveTimelinePosition,
  segmentsFrom,
  selectPreviewStrategy,
  snapTime,
  splitFmp4,
  type Clip,
  type EditorDocument,
  type PlaybackSegment,
  type PreviewClass,
} from '../lib';

function docWithClips(): EditorDocument {
  let doc = createEmptyDocument();
  doc = executeCommand(doc, {
    type: 'register-asset',
    asset: { id: 'a1', kind: 'video', source: 'remote', urlRef: 'u', probeStatus: 'ready' },
  }).doc;
  doc = executeCommand(doc, {
    type: 'add-track',
    track: { id: 'top', kind: 'video', clipIds: [] },
  }).doc;
  doc = executeCommand(doc, {
    type: 'add-track',
    track: { id: 'bottom', kind: 'video', clipIds: [] },
  }).doc;
  const c = (id: string, trackId: string, startMs: number, endMs: number): Clip => ({
    id,
    source: { kind: 'asset', assetId: 'a1' },
    trackId,
    startMs,
    endMs,
    sourceInMs: 0,
    sourceOutMs: endMs - startMs,
    playbackRate: 1,
  });
  doc = executeCommand(doc, { type: 'insert-clip', clip: c('c-top', 'top', 1000, 3000) }).doc;
  doc = executeCommand(doc, { type: 'insert-clip', clip: c('c-bottom', 'bottom', 0, 5000) }).doc;
  return doc;
}

describe('selectors', () => {
  it('topmost visible video track wins', () => {
    const doc = docWithClips();
    expect(getActiveVideoClipAt(doc, 2000)?.id).toBe('c-top');
    expect(getActiveVideoClipAt(doc, 500)?.id).toBe('c-bottom');
    expect(getActiveVideoClipAt(doc, 6000)).toBeUndefined();
  });

  it('hidden tracks are skipped', () => {
    let doc = docWithClips();
    doc = executeCommand(doc, { type: 'set-track-flags', trackId: 'top', hidden: true }).doc;
    expect(getActiveVideoClipAt(doc, 2000)?.id).toBe('c-bottom');
  });

  it('resolveTimelinePosition maps timeline time 1:1 into the source range', () => {
    let doc = docWithClips();
    doc = executeCommand(doc, { type: 'delete-clip', clipId: 'c-top', ripple: false }).doc;
    doc = executeCommand(doc, { type: 'delete-clip', clipId: 'c-bottom', ripple: false }).doc;
    doc = executeCommand(doc, {
      type: 'insert-clip',
      clip: {
        id: 'cx',
        source: { kind: 'asset', assetId: 'a1' },
        trackId: 'top',
        startMs: 1000,
        endMs: 2000,
        sourceInMs: 500,
        sourceOutMs: 1500,
        playbackRate: 1,
      },
    }).doc;
    const pos = resolveTimelinePosition(doc, 1500);
    expect(pos.clip?.id).toBe('cx');
    expect(pos.sourceTimeMs).toBe(500 + 500);
    expect(resolveTimelinePosition(doc, 100).isGap).toBe(true);
  });

  it('mapTimelineToSource clamps to clip bounds', () => {
    const clip: Clip = {
      id: 'c',
      source: { kind: 'asset', assetId: 'a' },
      trackId: 't',
      startMs: 1000,
      endMs: 2000,
      sourceInMs: 0,
      sourceOutMs: 1000,
      playbackRate: 1,
    };
    expect(mapTimelineToSource(clip, 500)).toBe(0);
    expect(mapTimelineToSource(clip, 5000)).toBe(1000);
  });

  it('snapping honors threshold', () => {
    const doc = docWithClips();
    const points = getSnapPoints(doc);
    expect(snapTime(1040, points, 50)).toBe(1000);
    expect(snapTime(1200, points, 50)).toBe(1200);
  });
});

function docWith(
  previewClass: PreviewClass,
  probeStatus: 'pending' | 'ready' | 'failed' = 'ready'
): EditorDocument {
  let doc = createEmptyDocument();
  doc = executeCommand(doc, {
    type: 'register-asset',
    asset: { id: 'a1', kind: 'video', source: 'remote', urlRef: 'u', probeStatus, previewClass },
  }).doc;
  doc = executeCommand(doc, {
    type: 'add-track',
    track: { id: 't1', kind: 'video', clipIds: [] },
  }).doc;
  doc = executeCommand(doc, {
    type: 'insert-clip',
    clip: {
      id: 'c1',
      source: { kind: 'asset', assetId: 'a1' },
      trackId: 't1',
      startMs: 0,
      endMs: 1000,
      sourceInMs: 0,
      sourceOutMs: 1000,
      playbackRate: 1,
    },
  }).doc;
  return doc;
}

const caps = { mse: true, htmlVideo: true };

describe('selectPreviewStrategy', () => {
  it('selects mse-sequence when all assets are compatible and MSE exists', () => {
    expect(selectPreviewStrategy(docWith('compatible-sequence'), caps).strategy).toBe(
      'mse-sequence'
    );
  });

  it('falls back to direct-clip without MSE support', () => {
    expect(
      selectPreviewStrategy(docWith('compatible-sequence'), { mse: false, htmlVideo: true })
        .strategy
    ).toBe('direct-clip');
  });

  it('falls back for incompatible, unknown, or unprobed assets', () => {
    expect(selectPreviewStrategy(docWith('requires-direct'), caps).strategy).toBe('direct-clip');
    expect(selectPreviewStrategy(docWith('unknown'), caps).strategy).toBe('direct-clip');
    expect(selectPreviewStrategy(docWith('compatible-sequence', 'pending'), caps).strategy).toBe(
      'direct-clip'
    );
  });

  it('honors forceDirect after an MSE failure', () => {
    const decision = selectPreviewStrategy(docWith('compatible-sequence'), caps, true);
    expect(decision.strategy).toBe('direct-clip');
    expect(decision.reason).toMatch(/forced/);
  });

  it('selects direct-clip for empty sequences', () => {
    expect(selectPreviewStrategy(createEmptyDocument(), caps).strategy).toBe('direct-clip');
  });
});

describe('buildPlaybackSegments', () => {
  const urls = new StaticUrlProvider({ a1: 'http://x/a1.mp4', a2: 'http://x/a2.mp4' });

  function makeDoc(): EditorDocument {
    let doc = createEmptyDocument();
    doc = executeCommand(doc, {
      type: 'register-asset',
      asset: { id: 'a1', kind: 'video', source: 'remote', urlRef: 'u1', probeStatus: 'ready' },
    }).doc;
    doc = executeCommand(doc, {
      type: 'register-asset',
      asset: { id: 'a2', kind: 'video', source: 'remote', urlRef: 'u2', probeStatus: 'ready' },
    }).doc;
    doc = executeCommand(doc, {
      type: 'add-track',
      track: { id: 'top', kind: 'video', clipIds: [] },
    }).doc;
    doc = executeCommand(doc, {
      type: 'add-track',
      track: { id: 'bottom', kind: 'video', clipIds: [] },
    }).doc;
    return doc;
  }

  const clip = (
    id: string,
    trackId: string,
    assetId: string,
    startMs: number,
    endMs: number,
    sourceInMs = 0
  ): Clip => ({
    id,
    source: { kind: 'asset', assetId },
    trackId,
    startMs,
    endMs,
    sourceInMs,
    sourceOutMs: sourceInMs + (endMs - startMs),
    playbackRate: 1,
  });

  it('produces ordered segments with source and timeline ranges', async () => {
    let doc = makeDoc();
    doc = executeCommand(doc, {
      type: 'insert-clip',
      clip: clip('c1', 'top', 'a1', 0, 2000, 500),
    }).doc;
    doc = executeCommand(doc, {
      type: 'insert-clip',
      clip: clip('c2', 'top', 'a2', 2000, 5000),
    }).doc;
    const segments = await buildPlaybackSegments(doc, urls);
    expect(segments).toHaveLength(2);
    expect(segments[0]).toMatchObject({
      clipId: 'c1',
      assetUrl: 'http://x/a1.mp4',
      sourceInMs: 500,
      sourceOutMs: 2500,
      timelineStartMs: 0,
      timelineEndMs: 2000,
    });
    expect(segments[1]).toMatchObject({ clipId: 'c2', timelineStartMs: 2000, timelineEndMs: 5000 });
  });

  it('skips gaps and resolves overlaps to the topmost clip', async () => {
    let doc = makeDoc();
    doc = executeCommand(doc, {
      type: 'insert-clip',
      clip: clip('under', 'bottom', 'a1', 0, 6000),
    }).doc;
    doc = executeCommand(doc, {
      type: 'insert-clip',
      clip: clip('over', 'top', 'a2', 2000, 4000),
    }).doc;
    const segments = await buildPlaybackSegments(doc, urls);
    expect(segments.map((s) => s.clipId)).toEqual(['under', 'over', 'under']);
    expect(segments[2]).toMatchObject({ timelineStartMs: 4000, sourceInMs: 4000 });
  });

  it('segmentsFrom filters by invalidation point', async () => {
    let doc = makeDoc();
    doc = executeCommand(doc, { type: 'insert-clip', clip: clip('c1', 'top', 'a1', 0, 2000) }).doc;
    doc = executeCommand(doc, {
      type: 'insert-clip',
      clip: clip('c2', 'top', 'a2', 2000, 4000),
    }).doc;
    const segments = await buildPlaybackSegments(doc, urls);
    expect(segmentsFrom(segments, 2000).map((s) => s.clipId)).toEqual(['c2']);
    expect(segmentsFrom(segments, 500).map((s) => s.clipId)).toEqual(['c1', 'c2']);
  });
});

describe('resolveSeekTarget', () => {
  const segments: PlaybackSegment[] = [
    {
      clipId: 'c1',
      assetId: 'a1',
      assetUrl: 'u',
      sourceInMs: 0,
      sourceOutMs: 1000,
      timelineStartMs: 0,
      timelineEndMs: 1000,
    },
    {
      clipId: 'c2',
      assetId: 'a1',
      assetUrl: 'u',
      sourceInMs: 0,
      sourceOutMs: 1000,
      timelineStartMs: 3000,
      timelineEndMs: 4000,
    },
  ];

  it('keeps in-segment times and snaps gaps to the next segment', () => {
    expect(resolveSeekTarget(segments, 500, 4000)).toBe(500);
    expect(resolveSeekTarget(segments, 2000, 4000)).toBe(3000);
    expect(resolveSeekTarget(segments, 4500, 5000)).toBe(5000);
  });
});

describe('splitFmp4', () => {
  function box(type: string, payloadLen = 0): Uint8Array {
    const out = new Uint8Array(8 + payloadLen);
    new DataView(out.buffer).setUint32(0, out.length);
    for (let i = 0; i < 4; i++) out[4 + i] = type.charCodeAt(i);
    return out;
  }

  it('splits at the first moof', () => {
    const ftyp = box('ftyp', 8);
    const moov = box('moov', 16);
    const moof = box('moof', 8);
    const mdat = box('mdat', 32);
    const all = new Uint8Array([...ftyp, ...moov, ...moof, ...mdat]);
    const { init, media } = splitFmp4(all);
    expect(init.length).toBe(ftyp.length + moov.length);
    expect(media.length).toBe(moof.length + mdat.length);
  });

  it('throws for progressive files', () => {
    const all = new Uint8Array([...box('ftyp', 8), ...box('moov', 16), ...box('mdat', 32)]);
    expect(() => splitFmp4(all)).toThrow(/Not a fragmented/);
  });
});
