/**
 * Adapter over Omakase's standalone `ControlBar` (library 1.3+), so the control bar and
 * its marker bars can be created without this module importing the ~1 MB player bundle.
 *
 * WHAT A CONTROL BAR IS
 * The player's own chroming draws its controls over the picture. A `ControlBar` renders
 * the same controls anywhere on the page from an HTML template, wired to the player with
 * no extra code. The asset-detail page uses one below the video so the controls stop
 * covering the picture; the in-player bar stays available for fullscreen, where only the
 * player's own element is visible.
 *
 * MARKER BARS
 * `controlBar.markerBar.addMarkerBar` is the control bar's counterpart of
 * `player.chroming.addMarkerBar`: it shows marker TRACKS (already registered with the
 * player) on an `<omakase-marker-bars>` element of the template. That is the same job the
 * registry's {@link MarkerBarHost} port abstracts, so the control bar variant is a host
 * that reuses track creation and colour handling from the chroming host and replaces only
 * the two bar methods. `MarkerBarRegistry` is unchanged.
 *
 * Differences from the chroming API that this file absorbs:
 * - `addMarkerBar` is synchronous and returns the handler, not an Observable of an id.
 * - The bar is placed by a query selector for the `<omakase-marker-bars>` element, which
 *   must exist in the control bar's template (the library throws otherwise).
 * - Events are named `CONTROL_BAR_MARKER_BAR_*` (the chroming's are `CHROMING_*`); the
 *   payload (`data.item.data`) is the same.
 * - `setVisibility` returns void.
 * - A bar is removed with `deleteMarkerBar(id)`, which also detaches its tracks.
 *
 * LANE NAMES
 * `<omakase-marker-bar>` draws markers only; it has no label, and the handler does not
 * expose its element. `addMarkerBar` appends the new element as the last child of the
 * `<omakase-marker-bars>` it was given, so the element is read back from there right
 * after the call and named with `data-lane-label` (plus `title`/`aria-label`). The
 * stylesheet turns that attribute into a label column beside the bars and indents the
 * scrubber by the same width, so lanes and scrubber share one time axis.
 */

import type { MarkerBarHandle, MarkerBarHost } from './MarkerBarRegistry';

/** Minimal shape of an rxjs-like Observable, as the player returns them. */
interface Sub {
  unsubscribe: () => void;
}
interface Obs<T> {
  subscribe: (observer: { next?: (value: T) => void; error?: (error: unknown) => void }) => Sub;
}

/** The control bar's per-bar handler, as far as this adapter needs. */
interface ControlBarMarkerBarHandlerLike {
  // `data` is `object`, not a record: the library's event payload interfaces carry no
  // index signature, so a record type would make the real class unassignable here.
  onEvent$: Obs<{ type: string; data?: object }>;
  setVisibility: (visible: boolean) => void;
}

/** The slice of a `ControlBar` instance this adapter touches. */
export interface ControlBarLike {
  markerBar: {
    addMarkerBar: (
      markerBars: string,
      tracks: string,
      config: { id: string; visible: boolean }
    ) => ControlBarMarkerBarHandlerLike;
    getMarkerBar: (id: string) => ControlBarMarkerBarHandlerLike | undefined;
    deleteMarkerBar: (id: string) => void;
  };
  destroy: () => void;
}

/** What a caller says about the control bar it wants. */
export interface ControlBarOptions {
  /** Id of the element the control bar renders into. */
  containerId: string;
  /** Id of the `<template>` (or element) holding the control bar's content. */
  templateId: string;
  /**
   * Whether the library's own keyboard shortcuts are active.
   *
   * Off by default here: the asset-detail page owns its shortcuts (JKL shuttle, frame
   * stepping, panel toggles) and two handlers on `Space` would toggle playback twice.
   */
  keyboardShortcutsEnabled?: boolean;
  /** `'DEFAULT'` or `'OMAKASE'`; when absent the template's `theme` attribute decides. */
  theme?: 'DEFAULT' | 'OMAKASE';
}

export interface ControlBarHandle {
  /** Marker bars drawn on the control bar's `<omakase-marker-bars>` element. */
  readonly markerBarHost: MarkerBarHost;
  /** Remove the control bar from the page. Safe to call more than once. */
  destroy: () => void;
}

export interface ControlBarHost {
  /** Build a control bar. Throws when the container element is missing. */
  create: (options: ControlBarOptions) => ControlBarHandle;
  /** Destroy every control bar this host created. Called before the player goes. */
  disposeAll: () => void;
}

export interface ControlBarHostDeps {
  /** The library's `ControlBar` constructor, injected like `MarkerTrack` is elsewhere. */
  ControlBar: new (config: Record<string, unknown>, player: unknown) => ControlBarLike;
  /** Track creation and colour handling; its bar methods are replaced here. */
  baseMarkerBarHost: MarkerBarHost;
  /** Selector of the `<omakase-marker-bars>` element in the template. */
  markerBarsSelector?: string;
  onError?: (message: string, error: unknown) => void;
}

/**
 * Name the bar `addMarkerBar` just appended. Best effort: a missing element only costs
 * the label, never the lane.
 */
export function labelNewestBar(containerId: string, markerBarsSelector: string, label: string) {
  const bars = document.getElementById(containerId)?.querySelector(markerBarsSelector);
  const element = bars?.lastElementChild;
  if (!(element instanceof HTMLElement) || element.localName !== 'omakase-marker-bar') return;
  element.dataset.laneLabel = label;
  element.title = label;
  element.setAttribute('aria-label', label);
}

/** The only bar event the registry acts on. */
const ITEM_CLICK = 'CONTROL_BAR_MARKER_BAR_ITEM_CLICK';

export function createControlBarHost(player: unknown, deps: ControlBarHostDeps): ControlBarHost {
  const {
    ControlBar,
    baseMarkerBarHost,
    markerBarsSelector = 'omakase-marker-bars',
    onError,
  } = deps;
  const handles = new Set<ControlBarHandle>();

  const create = (options: ControlBarOptions): ControlBarHandle => {
    const controlBar = new ControlBar(
      {
        controlBarHTMLElementId: options.containerId,
        templateHTMLElementId: options.templateId,
        keyboardShortcutsEnabled: options.keyboardShortcutsEnabled ?? false,
        ...(options.theme ? { theme: options.theme } : {}),
      },
      player
    );
    let destroyed = false;

    const markerBarHost: MarkerBarHost = {
      ...baseMarkerBarHost,

      async createBar(trackId, config): Promise<MarkerBarHandle | undefined> {
        if (destroyed) return undefined;
        let handler: ControlBarMarkerBarHandlerLike;
        try {
          handler = controlBar.markerBar.addMarkerBar(markerBarsSelector, trackId, {
            id: config.id,
            visible: config.visible,
          });
          if (config.label) labelNewestBar(options.containerId, markerBarsSelector, config.label);
        } catch (error) {
          // Same recovery as the chroming host: a bar id the control bar still holds
          // cannot be added again, and reusing the surviving bar beats losing the lane.
          // Anything else (a missing <omakase-marker-bars>, an unknown track) rethrows.
          const existing = controlBar.markerBar.getMarkerBar(config.id);
          if (!existing) throw error;
          onError?.(`reused an existing marker bar for ${config.id}`, error);
          handler = existing;
          handler.setVisibility(config.visible);
        }
        return {
          setVisibility: (visible) => {
            if (destroyed) return;
            try {
              handler.setVisibility(visible);
            } catch (error) {
              onError?.(`setVisibility failed for ${config.id}`, error);
            }
          },
          subscribe: (listener) => {
            const sub = handler.onEvent$.subscribe({
              next: (event) => {
                if (event?.type !== ITEM_CLICK) return;
                const item = (event.data as { item?: { data?: unknown } } | undefined)?.item;
                listener({ type: 'item-click', data: item?.data });
              },
              error: (error) => onError?.(`marker bar ${config.id} event stream failed`, error),
            });
            return () => sub.unsubscribe();
          },
        };
      },

      removeBar(barId: string): void {
        // Nothing to remove once the control bar is gone: its destroy already dropped
        // every bar, and calling into a destroyed instance is what would throw.
        if (destroyed) return;
        try {
          controlBar.markerBar.deleteMarkerBar(barId);
        } catch (error) {
          onError?.(`deleteMarkerBar failed for ${barId}`, error);
        }
      },
    };

    const handle: ControlBarHandle = {
      markerBarHost,
      destroy: () => {
        if (destroyed) return;
        destroyed = true;
        handles.delete(handle);
        try {
          controlBar.destroy();
        } catch (error) {
          // A control bar destroyed after its player (or twice) is already gone.
          onError?.('control bar destroy failed', error);
        }
      },
    };
    handles.add(handle);
    return handle;
  };

  return {
    create,
    disposeAll: () => {
      for (const handle of [...handles]) handle.destroy();
    },
  };
}
