/**
 * The adapter between `MarkerBarRegistry` and the real Omakase `ControlBar` (1.3+).
 *
 * Like `markerBarHost.test.ts`, the fake is strict about what the library really does:
 * `addMarkerBar` is SYNCHRONOUS and takes a selector for an `<omakase-marker-bars>` in the
 * template, a track (id) and `{id, visible}`; it throws for an unknown track or a duplicate
 * bar id; events are named `CONTROL_BAR_MARKER_BAR_*`. The first test also pins the adapter's
 * structural contract to the library's own declarations, so a signature change in a later
 * release fails the typecheck rather than a browser session.
 */

import { describe, expect, it, vi } from 'vitest';
import type { ControlBar } from '@byomakase/omakase-player';
import type { MarkerBarHost } from '../MarkerBarRegistry';
import { createControlBarHost, labelNewestBar, type ControlBarLike } from '../controlBarHost';

// Compile-time only: the real class must satisfy the slice the adapter depends on.
type RealIsAssignable = ControlBar extends ControlBarLike ? true : never;
const realIsAssignable: RealIsAssignable = true;

interface BarEvent {
  type: string;
  data?: object;
}

class FakeControlBar implements ControlBarLike {
  static instances: FakeControlBar[] = [];
  readonly config: Record<string, unknown>;
  readonly player: unknown;
  readonly bars = new Map<
    string,
    { trackId: string; visible: boolean; emit: (e: BarEvent) => void }
  >();
  destroyed = false;
  destroyThrows = false;

  constructor(config: Record<string, unknown>, player: unknown) {
    this.config = config;
    this.player = player;
    FakeControlBar.instances.push(this);
  }

  markerBar = {
    addMarkerBar: vi.fn(
      (selector: string, trackId: string, config: { id: string; visible: boolean }) => {
        if (selector !== 'omakase-marker-bars') {
          throw new Error(`<omakase-marker-bars> "${selector}" not found in the control bar`);
        }
        if (this.bars.has(config.id)) {
          throw new Error(`Marker bar with id ${config.id} already exists`);
        }
        const listeners = new Set<(e: BarEvent) => void>();
        const entry = {
          trackId,
          visible: config.visible,
          emit: (e: BarEvent) => listeners.forEach((l) => l(e)),
        };
        this.bars.set(config.id, entry);
        return {
          onEvent$: {
            subscribe: (o: { next?: (e: BarEvent) => void }) => {
              if (o.next) listeners.add(o.next);
              return { unsubscribe: () => o.next && listeners.delete(o.next) };
            },
          },
          setVisibility: (visible: boolean) => {
            entry.visible = visible;
          },
        };
      }
    ),
    getMarkerBar: vi.fn((id: string) => {
      const entry = this.bars.get(id);
      if (!entry) return undefined;
      return {
        onEvent$: { subscribe: () => ({ unsubscribe: () => {} }) },
        setVisibility: (visible: boolean) => {
          entry.visible = visible;
        },
      };
    }),
    deleteMarkerBar: vi.fn((id: string) => {
      this.bars.delete(id);
    }),
  };

  destroy() {
    if (this.destroyThrows) throw new Error('player already destroyed');
    this.destroyed = true;
  }
}

function baseHost(): MarkerBarHost {
  return {
    createTrack: vi.fn(() => ({
      id: 'track-1',
      addTimedItems: vi.fn(),
      deleteTimedItems: vi.fn(),
      timedItems: [],
    })),
    setTrackColor: vi.fn(),
    setMarkerColor: vi.fn(),
    setMarkerActive: vi.fn(),
    clearMarkerStyles: vi.fn(),
    clearTrackStyle: vi.fn(),
    createBar: vi.fn(async () => undefined),
    removeBar: vi.fn(),
    removeTrack: vi.fn(),
  };
}

function setup() {
  FakeControlBar.instances = [];
  const player = { id: 'player' };
  const base = baseHost();
  const onError = vi.fn();
  const host = createControlBarHost(player, {
    ControlBar: FakeControlBar,
    baseMarkerBarHost: base,
    onError,
  });
  return { player, base, onError, host };
}

const OPTIONS = { containerId: 'c', templateId: 't' };

describe('control bar host', () => {
  it('is structurally compatible with the real ControlBar class', () => {
    expect(realIsAssignable).toBe(true);
  });

  it('builds a ControlBar from ids, with the library shortcuts off unless asked', () => {
    const { host, player } = setup();
    host.create({ ...OPTIONS, theme: 'DEFAULT' });
    const [bar] = FakeControlBar.instances;
    expect(bar.player).toBe(player);
    expect(bar.config).toEqual({
      controlBarHTMLElementId: 'c',
      templateHTMLElementId: 't',
      keyboardShortcutsEnabled: false,
      theme: 'DEFAULT',
    });
    host.create({ ...OPTIONS, keyboardShortcutsEnabled: true });
    expect(FakeControlBar.instances[1].config).toEqual({
      controlBarHTMLElementId: 'c',
      templateHTMLElementId: 't',
      keyboardShortcutsEnabled: true,
    });
  });

  it('keeps track creation and colouring from the base host', () => {
    const { host, base } = setup();
    const { markerBarHost } = host.create(OPTIONS);
    markerBarHost.createTrack('Lane');
    markerBarHost.setTrackColor('track-1', '#fff');
    markerBarHost.removeTrack('track-1');
    expect(base.createTrack).toHaveBeenCalledWith('Lane');
    expect(base.setTrackColor).toHaveBeenCalledWith('track-1', '#fff');
    expect(base.removeTrack).toHaveBeenCalledWith('track-1');
  });

  it("creates a bar on the template's <omakase-marker-bars>, synchronously, by track id", async () => {
    const { host, base } = setup();
    const { markerBarHost } = host.create(OPTIONS);
    const handle = await markerBarHost.createBar('track-1', {
      id: 'bar-1',
      visible: true,
      color: '#abc',
    });
    const [bar] = FakeControlBar.instances;
    expect(bar.markerBar.addMarkerBar).toHaveBeenCalledWith('omakase-marker-bars', 'track-1', {
      id: 'bar-1',
      visible: true,
    });
    expect(handle).toBeDefined();
    // The chroming path must not be touched: it would add the bar to the hidden player UI.
    expect(base.createBar).not.toHaveBeenCalled();
    handle?.setVisibility(false);
    expect(bar.bars.get('bar-1')?.visible).toBe(false);
  });

  it('forwards marker clicks with the marker payload, and nothing else', async () => {
    const { host } = setup();
    const { markerBarHost } = host.create(OPTIONS);
    const handle = await markerBarHost.createBar('track-1', {
      id: 'b',
      visible: true,
      color: '#0',
    });
    const listener = vi.fn();
    const off = handle?.subscribe(listener);
    const [bar] = FakeControlBar.instances;
    const emit = bar.bars.get('b')!.emit;

    emit({ type: 'CONTROL_BAR_MARKER_BAR_ITEM_MOUSE_ENTER', data: { item: { data: { x: 1 } } } });
    emit({ type: 'CONTROL_BAR_MARKER_BAR_CHANGE', data: {} });
    expect(listener).not.toHaveBeenCalled();

    emit({ type: 'CONTROL_BAR_MARKER_BAR_ITEM_CLICK', data: { item: { data: { x: 1 } } } });
    expect(listener).toHaveBeenCalledWith({ type: 'item-click', data: { x: 1 } });

    off?.();
    emit({ type: 'CONTROL_BAR_MARKER_BAR_ITEM_CLICK', data: { item: { data: { x: 2 } } } });
    expect(listener).toHaveBeenCalledTimes(1);
  });

  it('removes a bar through deleteMarkerBar and not through the chroming', async () => {
    const { host, base } = setup();
    const { markerBarHost } = host.create(OPTIONS);
    await markerBarHost.createBar('track-1', { id: 'b', visible: true, color: '#0' });
    markerBarHost.removeBar('b');
    const [bar] = FakeControlBar.instances;
    expect(bar.markerBar.deleteMarkerBar).toHaveBeenCalledWith('b');
    expect(bar.bars.has('b')).toBe(false);
    expect(base.removeBar).not.toHaveBeenCalled();
  });

  it('reuses a bar the control bar still holds instead of losing the lane', async () => {
    const { host, onError } = setup();
    const { markerBarHost } = host.create(OPTIONS);
    await markerBarHost.createBar('track-1', { id: 'dup', visible: true, color: '#0' });
    const again = await markerBarHost.createBar('track-1', {
      id: 'dup',
      visible: false,
      color: '#0',
    });
    expect(again).toBeDefined();
    // The surviving bar takes the visibility the new spec asked for.
    expect(FakeControlBar.instances[0].bars.get('dup')?.visible).toBe(false);
    expect(onError).toHaveBeenCalledWith(
      'reused an existing marker bar for dup',
      expect.any(Error)
    );
  });

  it('propagates any other library refusal so the registry reports it', async () => {
    const { host } = setup();
    const { markerBarHost } = host.create(OPTIONS);
    FakeControlBar.instances[0].markerBar.addMarkerBar.mockImplementationOnce(() => {
      throw new Error('Marker track track-x not found');
    });
    await expect(
      markerBarHost.createBar('track-x', { id: 'b', visible: true, color: '#0' })
    ).rejects.toThrow('not found');
  });

  it('destroys once, then stops calling into the library', async () => {
    const { host } = setup();
    const handle = host.create(OPTIONS);
    await handle.markerBarHost.createBar('track-1', { id: 'b', visible: true, color: '#0' });
    const [bar] = FakeControlBar.instances;
    handle.destroy();
    handle.destroy();
    expect(bar.destroyed).toBe(true);

    // A registry disposing after the control bar is gone must not call into it.
    handle.markerBarHost.removeBar('b');
    expect(bar.markerBar.deleteMarkerBar).not.toHaveBeenCalled();
    expect(
      await handle.markerBarHost.createBar('track-1', { id: 'c', visible: true, color: '#0' })
    ).toBeUndefined();
  });

  it('reports a failed destroy instead of throwing', () => {
    const { host, onError } = setup();
    const handle = host.create(OPTIONS);
    FakeControlBar.instances[0].destroyThrows = true;
    expect(() => handle.destroy()).not.toThrow();
    expect(onError).toHaveBeenCalledWith('control bar destroy failed', expect.any(Error));
  });

  it('disposeAll destroys every live control bar and only those', () => {
    const { host } = setup();
    const a = host.create(OPTIONS);
    host.create({ containerId: 'c2', templateId: 't2' });
    a.destroy();
    host.disposeAll();
    expect(FakeControlBar.instances.map((b) => b.destroyed)).toEqual([true, true]);
  });
});

describe('lane names on control-bar marker bars', () => {
  /** The DOM the library builds: bars appended to <omakase-marker-bars> in the container. */
  function dom(bars: number) {
    document.body.innerHTML = `<div id="c"><omakase-marker-bars>${'<omakase-marker-bar></omakase-marker-bar>'.repeat(bars)}</omakase-marker-bars></div>`;
    return [...document.querySelectorAll<HTMLElement>('omakase-marker-bar')];
  }

  it('names the bar addMarkerBar just appended, and only that one', () => {
    const [first, second] = dom(2);
    labelNewestBar('c', 'omakase-marker-bars', 'Speakers');
    expect(second.dataset.laneLabel).toBe('Speakers');
    expect(second.title).toBe('Speakers');
    expect(second.getAttribute('aria-label')).toBe('Speakers');
    expect(first.dataset.laneLabel).toBeUndefined();
  });

  it('does nothing when there is no bar to name', () => {
    document.body.innerHTML =
      '<div id="c"><omakase-marker-bars><span></span></omakase-marker-bars></div>';
    expect(() => labelNewestBar('c', 'omakase-marker-bars', 'X')).not.toThrow();
    expect(() => labelNewestBar('missing', 'omakase-marker-bars', 'X')).not.toThrow();
    expect(document.querySelector('span')?.getAttribute('data-lane-label')).toBeNull();
  });

  it('labels a bar created through the host with the label the registry passed', async () => {
    const { host } = setup();
    const handle = host.create({ containerId: 'c', templateId: 't' });
    const [bar] = FakeControlBar.instances;
    // The fake appends an element as the library does.
    const add = bar.markerBar.addMarkerBar.getMockImplementation()!;
    bar.markerBar.addMarkerBar.mockImplementation((selector, trackId, config) => {
      const result = add(selector, trackId, config);
      document
        .querySelector('omakase-marker-bars')!
        .appendChild(document.createElement('omakase-marker-bar'));
      return result;
    });
    dom(0);
    await handle.markerBarHost.createBar('track-1', {
      id: 'lane',
      visible: true,
      color: '#fff',
      label: 'Transcript',
    });
    expect(document.querySelector<HTMLElement>('omakase-marker-bar')?.dataset.laneLabel).toBe(
      'Transcript'
    );
  });
});
