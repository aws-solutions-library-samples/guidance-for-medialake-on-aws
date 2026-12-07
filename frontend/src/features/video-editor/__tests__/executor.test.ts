import { describe, expect, it } from 'vitest';
import {
  CommandError,
  EditorStore,
  createEmptyDocument,
  executeCommand,
  type Clip,
  type EditorDocument,
  type MediaAssetRef,
  type Track,
} from '../lib';

function baseDoc(): EditorDocument {
  let doc = createEmptyDocument();
  const asset: MediaAssetRef = {
    id: 'a1',
    kind: 'video',
    source: 'remote',
    urlRef: 'u',
    probeStatus: 'ready',
    durationMs: 60_000,
  };
  const track: Track = { id: 't1', kind: 'video', clipIds: [] };
  doc = executeCommand(doc, { type: 'register-asset', asset }).doc;
  doc = executeCommand(doc, { type: 'add-track', track }).doc;
  return doc;
}

const clip = (over: Partial<Clip> = {}): Clip => ({
  id: 'c1',
  source: { kind: 'asset', assetId: 'a1' },
  trackId: 't1',
  startMs: 0,
  endMs: 5000,
  sourceInMs: 0,
  sourceOutMs: 5000,
  playbackRate: 1,
  ...over,
});

describe('executeCommand', () => {
  it('inserts a clip and updates duration + invalidation hints', () => {
    const result = executeCommand(baseDoc(), { type: 'insert-clip', clip: clip() });
    expect(result.doc.clips.c1).toBeDefined();
    expect(result.doc.durationMs).toBe(5000);
    expect(result.doc.tracks.t1!.clipIds).toEqual(['c1']);
    expect(result.invalidation.previewFromMs).toBe(0);
    expect(result.invalidation.thumbnailClipIds).toEqual(['c1']);
  });

  it('rejects overlapping clips on the same track', () => {
    const doc = executeCommand(baseDoc(), { type: 'insert-clip', clip: clip() }).doc;
    expect(() =>
      executeCommand(doc, {
        type: 'insert-clip',
        clip: clip({ id: 'c2', startMs: 4000, endMs: 8000, sourceOutMs: 4000 }),
      })
    ).toThrow(CommandError);
  });

  it('rejects edits on locked tracks', () => {
    let doc = executeCommand(baseDoc(), { type: 'insert-clip', clip: clip() }).doc;
    doc = executeCommand(doc, { type: 'set-track-flags', trackId: 't1', locked: true }).doc;
    expect(() =>
      executeCommand(doc, { type: 'move-clip', clipId: 'c1', trackId: 't1', startMs: 100 })
    ).toThrow(/locked/i);
  });

  it('moves a clip and reports min(oldStart,newStart) as rebuild point', () => {
    const doc = executeCommand(baseDoc(), {
      type: 'insert-clip',
      clip: clip({ startMs: 2000, endMs: 7000 }),
    }).doc;
    const result = executeCommand(doc, {
      type: 'move-clip',
      clipId: 'c1',
      trackId: 't1',
      startMs: 1000,
    });
    expect(result.doc.clips.c1!.startMs).toBe(1000);
    expect(result.doc.clips.c1!.endMs).toBe(6000);
    expect(result.invalidation.previewFromMs).toBe(1000);
  });

  it('splits a clip preserving 1:1 source mapping', () => {
    const doc = executeCommand(baseDoc(), {
      type: 'insert-clip',
      clip: clip({ endMs: 4000, sourceInMs: 500, sourceOutMs: 4500 }),
    }).doc;
    const result = executeCommand(doc, { type: 'split-clip', clipId: 'c1', atMs: 1000 });
    const parts = Object.values(result.doc.clips).sort((a, b) => a.startMs - b.startMs);
    expect(parts).toHaveLength(2);
    expect(parts[0]).toMatchObject({ startMs: 0, endMs: 1000, sourceInMs: 500, sourceOutMs: 1500 });
    expect(parts[1]).toMatchObject({
      startMs: 1000,
      endMs: 4000,
      sourceInMs: 1500,
      sourceOutMs: 4500,
    });
  });

  it('rejects time-stretched clips (trim-only editing)', () => {
    // playbackRate other than 1 is not supported.
    expect(() =>
      executeCommand(baseDoc(), {
        type: 'insert-clip',
        clip: clip({ playbackRate: 2, sourceOutMs: 10_000 }),
      })
    ).toThrow(/1x/);
    // Timeline duration must equal consumed source duration.
    expect(() =>
      executeCommand(baseDoc(), {
        type: 'insert-clip',
        clip: clip({ endMs: 4000, sourceOutMs: 8000 }),
      })
    ).toThrow(/trim-only/);
  });

  it('rejects consuming media beyond the source file bounds', () => {
    // Asset a1 is 60s long. Inserting a clip that reads past 60s is invalid.
    expect(() =>
      executeCommand(baseDoc(), {
        type: 'insert-clip',
        clip: clip({ sourceInMs: 58_000, sourceOutMs: 63_000 }),
      })
    ).toThrow(/only 60000ms/);
    // Trimming the end past the media is invalid too (this would be a stretch).
    const doc = executeCommand(baseDoc(), {
      type: 'insert-clip',
      clip: clip({ sourceInMs: 55_000, sourceOutMs: 60_000 }),
    }).doc;
    expect(() =>
      executeCommand(doc, { type: 'trim-end', clipId: 'c1', endMs: 10_000, sourceOutMs: 65_000 })
    ).toThrow(/only 60000ms/);
    // Trimming within bounds still works.
    const ok = executeCommand(doc, {
      type: 'trim-end',
      clipId: 'c1',
      endMs: 3000,
      sourceOutMs: 58_000,
    });
    expect(ok.doc.clips.c1).toMatchObject({ endMs: 3000, sourceOutMs: 58_000 });
  });

  it('skips the bounds check while asset duration is unknown', () => {
    let doc = createEmptyDocument();
    doc = executeCommand(doc, {
      type: 'register-asset',
      asset: { id: 'a2', kind: 'video', source: 'remote', urlRef: 'u', probeStatus: 'pending' },
    }).doc;
    doc = executeCommand(doc, {
      type: 'add-track',
      track: { id: 't1', kind: 'video', clipIds: [] },
    }).doc;
    const result = executeCommand(doc, {
      type: 'insert-clip',
      clip: clip({
        source: { kind: 'asset', assetId: 'a2' },
        sourceInMs: 90_000,
        sourceOutMs: 95_000,
      }),
    });
    expect(result.doc.clips.c1).toBeDefined();
  });

  it('rejects split outside the clip range', () => {
    const doc = executeCommand(baseDoc(), { type: 'insert-clip', clip: clip() }).doc;
    expect(() => executeCommand(doc, { type: 'split-clip', clipId: 'c1', atMs: 5000 })).toThrow(
      /outside/i
    );
  });

  it('ripple delete shifts later clips left', () => {
    let doc = executeCommand(baseDoc(), { type: 'insert-clip', clip: clip() }).doc;
    doc = executeCommand(doc, {
      type: 'insert-clip',
      clip: clip({ id: 'c2', startMs: 5000, endMs: 9000, sourceOutMs: 4000 }),
    }).doc;
    const result = executeCommand(doc, { type: 'delete-clip', clipId: 'c1', ripple: true });
    expect(result.doc.clips.c1).toBeUndefined();
    expect(result.doc.clips.c2).toMatchObject({ startMs: 0, endMs: 4000 });
    expect(result.doc.durationMs).toBe(4000);
    expect(result.invalidation.previewFromMs).toBe(0);
  });

  it('trim-start keeps source mapping and reorders track clips', () => {
    const doc = executeCommand(baseDoc(), { type: 'insert-clip', clip: clip() }).doc;
    const result = executeCommand(doc, {
      type: 'trim-start',
      clipId: 'c1',
      startMs: 1000,
      sourceInMs: 1000,
    });
    expect(result.doc.clips.c1).toMatchObject({ startMs: 1000, sourceInMs: 1000 });
  });
});

describe('EditorStore', () => {
  it('supports undo/redo of document commands', () => {
    const store = new EditorStore({ doc: baseDoc() });
    store.dispatch({ type: 'insert-clip', clip: clip() });
    expect(store.getDocument().clips.c1).toBeDefined();
    expect(store.undo()).toBe(true);
    expect(store.getDocument().clips.c1).toBeUndefined();
    expect(store.redo()).toBe(true);
    expect(store.getDocument().clips.c1).toBeDefined();
  });

  it('playhead/selection are ephemeral and not undoable', () => {
    const store = new EditorStore({ doc: baseDoc() });
    store.dispatch({ type: 'set-playhead', timeMs: 1234 });
    expect(store.getState().playheadMs).toBe(1234);
    expect(store.canUndo()).toBe(false);
  });

  it('notifies subscribers with invalidation results', () => {
    const store = new EditorStore({ doc: baseDoc() });
    const seen: number[] = [];
    store.subscribe((_, result) => {
      if (result?.invalidation.previewFromMs !== undefined)
        seen.push(result.invalidation.previewFromMs);
    });
    store.dispatch({ type: 'insert-clip', clip: clip({ startMs: 3000, endMs: 8000 }) });
    expect(seen).toEqual([3000]);
  });
});
