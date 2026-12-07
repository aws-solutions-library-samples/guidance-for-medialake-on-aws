import { describe, expect, it } from 'vitest';
import {
  dragHasTimelineAsset,
  parseTimelineAssetDrag,
  readTimelineAssetDrag,
  serializeTimelineAssetDrag,
  TIMELINE_ASSET_DRAG_MIME,
} from '@/shared/dnd';
import {
  EditorRuntime,
  StaticUrlProvider,
  createEmptyDocument,
  executeCommand,
  getFirstVideoTrack,
  getTrackClips,
  getTrackEndMs,
  EDITOR_DOCUMENT_VERSION,
  laneRowSources,
  type EditorDocument,
} from '../lib';

const asset = (assetId: string) => ({ kind: 'asset' as const, assetId });
const segment = (assetId: string, startMs: number, durationMs: number) => ({
  kind: 'asset_segment' as const,
  assetId,
  extent: {
    kind: 'time_range' as const,
    timeRange: {
      start_time: { value: startMs, rate: 1000 },
      duration: { value: durationMs, rate: 1000 },
    },
  },
});

describe('timeline asset drag payload', () => {
  it('round-trips a payload of refs, in order, through serialize/parse', () => {
    const payload = {
      items: [
        { ref: segment('a1', 1000, 500), name: 'shot 3', kind: 'video' as const },
        { ref: asset('a2'), name: 'clip.mp4', kind: 'video' as const },
      ],
    };
    expect(parseTimelineAssetDrag(serializeTimelineAssetDrag(payload))).toEqual(payload);
  });

  it('defaults unknown/missing kinds to "other" and drops missing names', () => {
    const parsed = parseTimelineAssetDrag(JSON.stringify({ items: [{ ref: asset('a') }] }));
    expect(parsed).toEqual({ items: [{ ref: asset('a'), name: undefined, kind: 'other' }] });
    expect(
      parseTimelineAssetDrag(JSON.stringify({ items: [{ ref: asset('a'), kind: 'weird' }] }))
        ?.items[0]?.kind
    ).toBe('other');
  });

  it('drops items whose ref is invalid or not an asset source', () => {
    const parsed = parseTimelineAssetDrag(
      JSON.stringify({
        items: [
          { ref: { kind: 'entity', entityId: 'e1' }, kind: 'video' },
          { ref: { kind: 'asset', assetId: '' }, kind: 'video' },
          { ref: asset('ok'), kind: 'video' },
        ],
      })
    );
    expect(parsed?.items.map((i) => i.ref)).toEqual([asset('ok')]);
  });

  it('rejects invalid input', () => {
    expect(parseTimelineAssetDrag(null)).toBeNull();
    expect(parseTimelineAssetDrag('')).toBeNull();
    expect(parseTimelineAssetDrag('not json')).toBeNull();
    expect(parseTimelineAssetDrag(JSON.stringify({ assetId: 'a' }))).toBeNull();
    expect(parseTimelineAssetDrag(JSON.stringify({ items: [] }))).toBeNull();
  });

  it('detects and reads our MIME type from a DataTransfer-like object', () => {
    const raw = serializeTimelineAssetDrag({ items: [{ ref: asset('a'), kind: 'video' }] });
    const dt = {
      types: [TIMELINE_ASSET_DRAG_MIME],
      getData: (type: string) => (type === TIMELINE_ASSET_DRAG_MIME ? raw : ''),
    } as unknown as DataTransfer;
    expect(dragHasTimelineAsset(dt)).toBe(true);
    expect(readTimelineAssetDrag(dt)?.items[0]?.ref).toEqual(asset('a'));

    const foreign = { types: ['text/plain'], getData: () => '' } as unknown as DataTransfer;
    expect(dragHasTimelineAsset(foreign)).toBe(false);
    expect(dragHasTimelineAsset(null)).toBe(false);
  });
});

// --- Append-point selectors --------------------------------------------------

function docWithClip(): EditorDocument {
  let doc = createEmptyDocument();
  doc = executeCommand(doc, {
    type: 'register-asset',
    asset: { id: 'a1', kind: 'video', source: 'remote', urlRef: 'u', probeStatus: 'ready' },
  }).doc;
  doc = executeCommand(doc, {
    type: 'add-track',
    track: { id: 'v1', kind: 'video', clipIds: [] },
  }).doc;
  doc = executeCommand(doc, {
    type: 'insert-clip',
    clip: {
      id: 'c1',
      source: { kind: 'asset', assetId: 'a1' },
      trackId: 'v1',
      startMs: 0,
      endMs: 4000,
      sourceInMs: 0,
      sourceOutMs: 4000,
      playbackRate: 1,
    },
  }).doc;
  return doc;
}

describe('append-point selectors', () => {
  it('getTrackEndMs returns the max clip end (0 when empty)', () => {
    const empty = createEmptyDocument();
    expect(getTrackEndMs(empty, 'missing')).toBe(0);
    expect(getTrackEndMs(docWithClip(), 'v1')).toBe(4000);
  });

  it('getFirstVideoTrack returns the first video track in order', () => {
    expect(getFirstVideoTrack(createEmptyDocument())).toBeUndefined();
    expect(getFirstVideoTrack(docWithClip())?.id).toBe('v1');
  });
});

/** Register an asset as already-probed so insertFromRef skips probing. */
function seedReadyAsset(runtime: EditorRuntime, id: string, durationMs: number): void {
  runtime.store.dispatch({
    type: 'register-asset',
    asset: { id, kind: 'video', source: 'remote', urlRef: id, probeStatus: 'pending' },
  });
  runtime.store.dispatch({
    type: 'set-asset-probe',
    assetId: id,
    probeStatus: 'ready',
    previewClass: 'requires-direct',
    durationMs,
  });
}

describe('EditorRuntime.insertFromRef', () => {
  it('concatenates a second asset after the first with no gap or overlap', async () => {
    const runtime = new EditorRuntime({
      urlProvider: new StaticUrlProvider({ a1: 'u1', a2: 'u2' }),
    });
    // Seed an initial full-length clip of a1 on a video track.
    runtime.store.dispatch({ type: 'add-track', track: { id: 'v1', kind: 'video', clipIds: [] } });
    seedReadyAsset(runtime, 'a1', 3000);
    runtime.store.dispatch({
      type: 'insert-clip',
      clip: {
        id: 'c1',
        source: { kind: 'asset', assetId: 'a1' },
        trackId: 'v1',
        startMs: 0,
        endMs: 3000,
        sourceInMs: 0,
        sourceOutMs: 3000,
        playbackRate: 1,
      },
    });

    // Drop a2 (pre-seeded ready, so no probe/network needed).
    seedReadyAsset(runtime, 'a2', 2000);
    const clipId = await runtime.insertFromRef({ ref: asset('a2'), displayName: 'second' });
    expect(clipId).toBeTruthy();

    const doc = runtime.store.getDocument();
    const clips = getTrackClips(doc, 'v1');
    expect(clips).toHaveLength(2);
    // Concatenated: second clip starts exactly where the first ends.
    expect(clips[1]!.startMs).toBe(3000);
    expect(clips[1]!.endMs).toBe(5000);
    expect(clips[1]!.source).toEqual(asset('a2'));
    expect(doc.durationMs).toBe(5000);
    runtime.dispose();
  });

  it('creates a video track when none exists', async () => {
    const runtime = new EditorRuntime({ urlProvider: new StaticUrlProvider({ a1: 'u1' }) });
    seedReadyAsset(runtime, 'a1', 1500);
    const clipId = await runtime.insertFromRef({ ref: asset('a1') });
    expect(clipId).toBeTruthy();
    const doc = runtime.store.getDocument();
    expect(getFirstVideoTrack(doc)).toBeDefined();
    expect(Object.keys(doc.clips)).toHaveLength(1);
    runtime.dispose();
  });

  it('appended clips remain fully editable (trim + move)', async () => {
    const runtime = new EditorRuntime({
      urlProvider: new StaticUrlProvider({ a1: 'u1', a2: 'u2' }),
    });
    runtime.store.dispatch({ type: 'add-track', track: { id: 'v1', kind: 'video', clipIds: [] } });
    seedReadyAsset(runtime, 'a1', 3000);
    runtime.store.dispatch({
      type: 'insert-clip',
      clip: {
        id: 'c1',
        source: { kind: 'asset', assetId: 'a1' },
        trackId: 'v1',
        startMs: 0,
        endMs: 3000,
        sourceInMs: 0,
        sourceOutMs: 3000,
        playbackRate: 1,
      },
    });
    seedReadyAsset(runtime, 'a2', 2000);
    const clipId = (await runtime.insertFromRef({ ref: asset('a2') }))!;

    // Trim the end of the appended clip in by 500ms.
    const trimmed = executeCommand(runtime.store.getDocument(), {
      type: 'trim-end',
      clipId,
      endMs: 4500,
      sourceOutMs: 1500,
    }).doc;
    expect(trimmed.clips[clipId]!.endMs).toBe(4500);

    // Move it earlier on the same track — proves the appended clip participates
    // in the same edit model as any other clip.
    const moved = executeCommand(trimmed, {
      type: 'move-clip',
      clipId,
      trackId: 'v1',
      startMs: 3000,
    }).doc;
    expect(moved.clips[clipId]!.startMs).toBe(3000);
    runtime.dispose();
  });

  it('returns null when the asset has no usable duration', async () => {
    const runtime = new EditorRuntime({ urlProvider: new StaticUrlProvider({ a1: 'u1' }) });
    // Stub the probe so it resolves without a duration (e.g. probe couldn't read
    // metadata) instead of hitting a real <video>/network in jsdom.
    (runtime.probeService as unknown as { probe: () => Promise<unknown> }).probe = async () => ({
      assetId: 'a1',
      durationMs: 0,
      container: 'unknown',
      hasAudio: false,
      previewClass: 'requires-direct',
      thumbnailMode: 'deferred',
      warnings: [],
    });
    const clipId = await runtime.insertFromRef({ ref: asset('a1') });
    expect(clipId).toBeNull();
    runtime.dispose();
  });
});

describe('EditorRuntime segment sources', () => {
  it('a segment ref inserts just its window of the media', async () => {
    const runtime = new EditorRuntime({ urlProvider: new StaticUrlProvider({ a1: 'u1' }) });
    seedReadyAsset(runtime, 'a1', 60_000);
    const ref = segment('a1', 12_000, 3_500);
    const clipId = (await runtime.insertFromRef({ ref }))!;
    const clip = runtime.store.getDocument().clips[clipId]!;
    expect(clip.source).toEqual(ref);
    expect([clip.sourceInMs, clip.sourceOutMs]).toEqual([12_000, 15_500]);
    expect([clip.startMs, clip.endMs]).toEqual([0, 3_500]);
    runtime.dispose();
  });

  it('clamps a window that runs past the media, and refuses one wholly outside it', async () => {
    const runtime = new EditorRuntime({ urlProvider: new StaticUrlProvider({ a1: 'u1' }) });
    seedReadyAsset(runtime, 'a1', 10_000);
    const clipId = (await runtime.insertFromRef({ ref: segment('a1', 9_000, 5_000) }))!;
    expect(runtime.store.getDocument().clips[clipId]!.sourceOutMs).toBe(10_000);
    expect(await runtime.insertFromRef({ ref: segment('a1', 20_000, 1_000) })).toBeNull();
    runtime.dispose();
  });

  it('refuses a segment that is not a time range', async () => {
    const runtime = new EditorRuntime({ urlProvider: new StaticUrlProvider({ a1: 'u1' }) });
    seedReadyAsset(runtime, 'a1', 10_000);
    const point = {
      kind: 'asset_segment' as const,
      assetId: 'a1',
      extent: { kind: 'time_point' as const, time: { value: 1, rate: 1 } },
    };
    expect(await runtime.insertFromRef({ ref: point })).toBeNull();
    runtime.dispose();
  });

  it('a mixed drop inserts in the given order, each after the last', async () => {
    const runtime = new EditorRuntime({
      urlProvider: new StaticUrlProvider({ a1: 'u1', a2: 'u2' }),
    });
    seedReadyAsset(runtime, 'a1', 60_000);
    seedReadyAsset(runtime, 'a2', 2_000);
    const ids = await runtime.insertFromRefs([
      { ref: segment('a1', 30_000, 1_000) },
      { ref: asset('a2') },
      { ref: segment('a1', 0, 500) },
    ]);
    expect(ids.every(Boolean)).toBe(true);
    const doc = runtime.store.getDocument();
    const clips = getTrackClips(doc, getFirstVideoTrack(doc)!.id);
    expect(clips.map((c) => [c.startMs, c.endMs, c.sourceInMs])).toEqual([
      [0, 1_000, 30_000],
      [1_000, 3_000, 0],
      [3_000, 3_500, 0],
    ]);
    runtime.dispose();
  });

  it('insert lane: one clip per row, in row order', async () => {
    const runtime = new EditorRuntime({ urlProvider: new StaticUrlProvider({ a1: 'u1' }) });
    seedReadyAsset(runtime, 'a1', 60_000);
    const sources = laneRowSources('a1', [
      { startMs: 1_000, endMs: 2_000 },
      { startMs: 5_000, endMs: 5_000 }, // empty row: skipped
      { startMs: 8_000, endMs: 9_500 },
    ]);
    expect(sources).toHaveLength(2);
    await runtime.insertFromRefs(sources.map((ref) => ({ ref })));
    const doc = runtime.store.getDocument();
    const clips = getTrackClips(doc, getFirstVideoTrack(doc)!.id);
    expect(clips.map((c) => [c.sourceInMs, c.sourceOutMs])).toEqual([
      [1_000, 2_000],
      [8_000, 9_500],
    ]);
    runtime.dispose();
  });

  it('documents are version 2', () => {
    expect(createEmptyDocument().version).toBe(EDITOR_DOCUMENT_VERSION);
    expect(EDITOR_DOCUMENT_VERSION).toBe(2);
  });
});
