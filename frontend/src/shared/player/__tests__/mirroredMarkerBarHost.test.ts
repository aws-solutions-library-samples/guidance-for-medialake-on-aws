/**
 * One lane, two drawings: the control bar's (primary) and the fullscreen chroming's
 * (mirror). Both are built on the same track.
 */
import { describe, expect, it, vi } from 'vitest';
import type { MarkerBarHandle, MarkerBarHost } from '../MarkerBarRegistry';
import { createMirroredMarkerBarHost } from '../mirroredMarkerBarHost';

function fakeHandle() {
  const listeners = new Set<(e: { type: 'item-click'; data: unknown }) => void>();
  const handle: MarkerBarHandle & { emit: (data: unknown) => void } = {
    setVisibility: vi.fn(),
    subscribe: vi.fn((l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    }),
    emit: (data) => listeners.forEach((l) => l({ type: 'item-click', data })),
  };
  return handle;
}

function fakeHost(handle?: MarkerBarHandle, fail?: Error): MarkerBarHost {
  return {
    createTrack: vi.fn(() => ({
      id: 't',
      addTimedItems: vi.fn(),
      deleteTimedItems: vi.fn(),
      timedItems: [],
    })),
    setTrackColor: vi.fn(),
    setMarkerColor: vi.fn(),
    setMarkerActive: vi.fn(),
    clearMarkerStyles: vi.fn(),
    clearTrackStyle: vi.fn(),
    createBar: vi.fn(async () => {
      if (fail) throw fail;
      return handle;
    }),
    removeBar: vi.fn(),
    removeTrack: vi.fn(),
  };
}

const CONFIG = { id: 'bar', visible: true, color: '#f80' };

describe('mirrored marker bar host', () => {
  it('builds tracks and styles once, on the primary', () => {
    const primary = fakeHost(fakeHandle());
    const mirror = fakeHost(fakeHandle());
    const host = createMirroredMarkerBarHost(primary, mirror);
    host.createTrack('Lane');
    host.setTrackColor('t', '#fff');
    host.setMarkerActive('m', true);
    host.removeTrack('t');
    expect(primary.createTrack).toHaveBeenCalledTimes(1);
    expect(primary.setTrackColor).toHaveBeenCalledWith('t', '#fff');
    expect(primary.setMarkerActive).toHaveBeenCalledWith('m', true);
    expect(primary.removeTrack).toHaveBeenCalledWith('t');
    expect(mirror.createTrack).not.toHaveBeenCalled();
    expect(mirror.removeTrack).not.toHaveBeenCalled();
  });

  it('creates the bar on both surfaces from the same track and fans out to them', async () => {
    const a = fakeHandle();
    const b = fakeHandle();
    const primary = fakeHost(a);
    const mirror = fakeHost(b);
    const host = createMirroredMarkerBarHost(primary, mirror);
    const handle = await host.createBar('t', CONFIG);
    expect(primary.createBar).toHaveBeenCalledWith('t', CONFIG);
    expect(mirror.createBar).toHaveBeenCalledWith('t', CONFIG);

    handle!.setVisibility(false);
    expect(a.setVisibility).toHaveBeenCalledWith(false);
    expect(b.setVisibility).toHaveBeenCalledWith(false);

    const listener = vi.fn();
    const off = handle!.subscribe(listener);
    a.emit({ from: 'control-bar' });
    b.emit({ from: 'fullscreen' });
    expect(listener).toHaveBeenNthCalledWith(1, {
      type: 'item-click',
      data: { from: 'control-bar' },
    });
    expect(listener).toHaveBeenNthCalledWith(2, {
      type: 'item-click',
      data: { from: 'fullscreen' },
    });
    off();
    a.emit({});
    expect(listener).toHaveBeenCalledTimes(2);

    host.removeBar('bar');
    expect(primary.removeBar).toHaveBeenCalledWith('bar');
    expect(mirror.removeBar).toHaveBeenCalledWith('bar');
  });

  it('keeps the lane when only the fullscreen copy fails, and reports it', async () => {
    const a = fakeHandle();
    const onError = vi.fn();
    const host = createMirroredMarkerBarHost(
      fakeHost(a),
      fakeHost(undefined, new Error('x')),
      onError
    );
    const handle = await host.createBar('t', CONFIG);
    handle!.setVisibility(true);
    expect(a.setVisibility).toHaveBeenCalledWith(true);
    expect(onError).toHaveBeenCalledWith('mirror marker bar failed for bar', expect.any(Error));
  });

  it('fails like the primary does, and drops an orphan fullscreen copy', async () => {
    const mirror = fakeHost(fakeHandle());
    const host = createMirroredMarkerBarHost(
      fakeHost(undefined, new Error('primary down')),
      mirror
    );
    await expect(host.createBar('t', CONFIG)).rejects.toThrow('primary down');
    expect(mirror.removeBar).toHaveBeenCalledWith('bar');
  });
});
