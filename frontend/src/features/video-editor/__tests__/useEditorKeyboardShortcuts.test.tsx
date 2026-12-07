/**
 * useEditorKeyboardShortcuts — verifies each Premiere-style binding invokes the
 * matching *existing* editor action, that ripple/modifier variants are honoured,
 * and that keystrokes are ignored while a form field is focused. The hook adds
 * no editing behaviour of its own, so every assertion here is about wiring: a
 * key press must produce exactly the same effect as the corresponding
 * transport-bar / timeline control.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import { EditorRuntime } from '../lib';
import { useEditorKeyboardShortcuts } from '../hooks/useEditorKeyboardShortcuts';

/** A runtime with one video track holding a single clip spanning 0–1000ms. */
function makeRuntime(): EditorRuntime {
  const runtime = new EditorRuntime();
  runtime.store.dispatch({
    type: 'register-asset',
    asset: { id: 'a1', kind: 'video', source: 'remote', urlRef: 'u', probeStatus: 'ready' },
  });
  runtime.store.dispatch({ type: 'add-track', track: { id: 't1', kind: 'video', clipIds: [] } });
  runtime.store.dispatch({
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
  });
  return runtime;
}

interface PressInit {
  target?: EventTarget;
  metaKey?: boolean;
  ctrlKey?: boolean;
  shiftKey?: boolean;
  altKey?: boolean;
}

function press(key: string, { target, ...init }: PressInit = {}) {
  const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init });
  (target ?? document.body).dispatchEvent(event);
  return event;
}

function clipCount(runtime: EditorRuntime): number {
  return Object.keys(runtime.store.getState().doc.clips).length;
}

let current: EditorRuntime | null = null;
function mount(runtime: EditorRuntime) {
  current = runtime;
  return renderHook(() => useEditorKeyboardShortcuts(runtime));
}

afterEach(() => {
  current?.dispose();
  current = null;
  document.body.innerHTML = '';
  vi.restoreAllMocks();
});

describe('transport bindings', () => {
  it('Space toggles play when idle, pause when playing', () => {
    const runtime = makeRuntime();
    const play = vi.spyOn(runtime.preview, 'play').mockResolvedValue(undefined);
    const pause = vi.spyOn(runtime.preview, 'pause').mockImplementation(() => {});
    mount(runtime);

    press(' ');
    expect(play).toHaveBeenCalledOnce();

    vi.spyOn(runtime.preview, 'getState').mockReturnValue({
      ...runtime.preview.getState(),
      status: 'playing',
    });
    press(' ');
    expect(pause).toHaveBeenCalledOnce();
  });

  it('L plays and K pauses', () => {
    const runtime = makeRuntime();
    const play = vi.spyOn(runtime.preview, 'play').mockResolvedValue(undefined);
    const pause = vi.spyOn(runtime.preview, 'pause').mockImplementation(() => {});
    mount(runtime);

    press('l');
    expect(play).toHaveBeenCalledOnce();
    press('k');
    expect(pause).toHaveBeenCalledOnce();
  });

  it('Home seeks to 0 and End seeks to the document duration', () => {
    const runtime = makeRuntime();
    const seek = vi.spyOn(runtime, 'seek').mockImplementation(() => {});
    mount(runtime);

    press('Home');
    expect(seek).toHaveBeenLastCalledWith(0);

    press('End');
    expect(seek).toHaveBeenLastCalledWith(runtime.store.getState().doc.durationMs);
  });
});

describe('editing bindings', () => {
  it('S splits the clip under the playhead', () => {
    const runtime = makeRuntime();
    runtime.store.dispatch({ type: 'set-playhead', timeMs: 500 });
    mount(runtime);

    expect(clipCount(runtime)).toBe(1);
    press('s');
    expect(clipCount(runtime)).toBe(2);
  });

  it('⌘/Ctrl+K also splits the clip under the playhead', () => {
    const runtime = makeRuntime();
    runtime.store.dispatch({ type: 'set-playhead', timeMs: 500 });
    mount(runtime);

    press('k', { metaKey: true });
    expect(clipCount(runtime)).toBe(2);
  });

  it('Delete removes the selected clips and clears the selection', () => {
    const runtime = makeRuntime();
    runtime.store.dispatch({ type: 'set-selection', ids: ['c1'] });
    mount(runtime);

    press('Delete');
    expect(clipCount(runtime)).toBe(0);
    expect(runtime.store.getState().selection).toEqual([]);
  });

  it('Shift+Delete requests a ripple delete (existing ripple option)', () => {
    const runtime = makeRuntime();
    runtime.store.dispatch({ type: 'set-selection', ids: ['c1'] });
    const dispatch = vi.spyOn(runtime.store, 'dispatch');
    mount(runtime);

    press('Delete', { shiftKey: true });
    expect(dispatch).toHaveBeenCalledWith({ type: 'delete-clip', clipId: 'c1', ripple: true });
  });
});

describe('history bindings', () => {
  it('⌘/Ctrl+Z undoes and ⌘/Ctrl+Shift+Z redoes', () => {
    const runtime = makeRuntime();
    runtime.store.dispatch({ type: 'set-selection', ids: ['c1'] });
    mount(runtime);

    press('Delete');
    expect(clipCount(runtime)).toBe(0);

    press('z', { metaKey: true });
    expect(clipCount(runtime)).toBe(1); // undo restored the clip

    press('z', { metaKey: true, shiftKey: true });
    expect(clipCount(runtime)).toBe(0); // redo re-applied the delete
  });

  it('⌘/Ctrl+Y redoes', () => {
    const runtime = makeRuntime();
    runtime.store.dispatch({ type: 'set-selection', ids: ['c1'] });
    mount(runtime);

    press('Delete');
    press('z', { metaKey: true });
    expect(clipCount(runtime)).toBe(1);
    press('y', { ctrlKey: true });
    expect(clipCount(runtime)).toBe(0);
  });
});

describe('guards', () => {
  it('ignores shortcuts while a form field is focused', () => {
    const runtime = makeRuntime();
    runtime.store.dispatch({ type: 'set-selection', ids: ['c1'] });
    mount(runtime);

    const input = document.createElement('input');
    document.body.appendChild(input);
    press('Delete', { target: input });
    expect(clipCount(runtime)).toBe(1);
  });

  it('stops dispatching after unmount', () => {
    const runtime = makeRuntime();
    runtime.store.dispatch({ type: 'set-selection', ids: ['c1'] });
    const { unmount } = mount(runtime);
    unmount();

    press('Delete');
    expect(clipCount(runtime)).toBe(1);
  });
});
