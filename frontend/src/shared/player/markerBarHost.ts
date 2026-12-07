/**
 * Builds a {@link MarkerBarHost} over a live Omakase player, so `MarkerBarRegistry`
 * stays free of the library and testable against a fake. The library's shape —
 * Observables where the registry wants promises, a two-step create, a track registry
 * separate from the chroming — is confined here.
 *
 * Bars are created from a `Source` carrying a `trackId`, which the library resolves out
 * of its own track repository rather than fetching. The public `addMarkerBar` overloads
 * take a url or a `Source`; a `(trackId, destination, config)` form exists only on the
 * library's internal chroming classes and is not reachable through `player.chroming`.
 * Calling it binds to the url overload and fails. `markerBarHost.test.ts` pins the
 * signature, which is the only place it is checked — the registry's own tests use a fake.
 *
 * `options` is `undefined` on purpose: the library then resolves its own defaults, so the
 * `trackType` it validates against cannot drift from a value hardcoded here. Both
 * overloads resolve to the HANDLER, so create needs no `getMarkerBar` round-trip.
 *
 * Colour is a style rule, not a bar property. `ChromingMarkerBarConfig` is `{id, visible}`
 * and the handler has no style method. The library resolves a marker's style along
 * `{id: markerId} → {id: trackId} → .MarkerOnChroming → .MarkerTrack → .Marker`, merging
 * ancestors, then class rules, then own-ID rules — so an ID rule on the TRACK beats every
 * class default and scopes to one bar. Reached through `player.ui`, not
 * `MarkerTrack.updateAttrs`, whose updateable attrs are `label` and `customAttrs`.
 *
 * `addMarker` installs a live style subscription (verified against the 1.1.0 bundle), so
 * an `updateStyleRule` repaints an existing marker and `setMarkerActive` works after the
 * markers exist. The re-add in `_restyle` is therefore heavier than it needs to be.
 */

import type { MarkerArgs } from '@byomakase/omakase-player';
import type { MarkerBarHandle, MarkerBarHost, MarkerTrackHandle } from './MarkerBarRegistry';

/** Minimal shape of an rxjs-like Observable, as the player returns them. */
interface Sub {
  unsubscribe: () => void;
}
interface Obs<T> {
  subscribe: (observer: {
    next?: (value: T) => void;
    error?: (error: unknown) => void;
    complete?: () => void;
  }) => Sub;
}

/** The slice of the player this adapter touches. */
export interface MarkerBarPlayer {
  chroming: {
    /**
     * The public `ChromingApi` overload: a `Source` (or url) first, `options`
     * third, `config` fourth. Resolves to the bar's handler.
     */
    addMarkerBar: (
      source: unknown,
      destination: string,
      options?: unknown,
      config?: { id?: string; visible?: boolean }
    ) => Obs<MarkerBarHandlerLike>;
    getMarkerBar: (barId: string) => MarkerBarHandlerLike | undefined;
    /**
     * Remove a bar from the chroming entirely.
     *
     * Optional so a player build without it still works (it just cannot recycle a
     * bar id). Load-bearing: without this call the chroming keeps the bar under
     * its `config.id` forever, and re-adding that id later fails with
     * "Marker track with id <id> already exists" — which is how hiding a lane
     * used to make it unrecoverable until a page reload. See `removeBar`.
     */
    deleteMarkerBar?: (barId: string) => Obs<void>;
  };
  track: {
    add: (track: unknown) => { id: string };
    delete: (id: string) => boolean;
  };
  /**
   * `UiApi` — the library's style engine. See `setTrackColor` below.
   *
   * Optional so a player build without it degrades to default-coloured bars
   * rather than throwing on every lane.
   */
  ui?: {
    updateStyleRule: (rule: { id: string; style: Record<string, unknown> }) => unknown;
    removeStyleRules: (
      predicate: (rule: { id?: string; className?: string }) => boolean
    ) => unknown;
  };
}

interface MarkerBarHandlerLike {
  onEvent$: Obs<{ type: string; data?: Record<string, unknown> }>;
  setVisibility: (visible: boolean) => Obs<void>;
  removeTrack: (trackId: string) => Obs<void>;
}

/** A constructed marker track, as far as this adapter needs. */
interface MarkerTrackLike {
  id: string;
  addTimedItems: (items: MarkerArgs[]) => void;
  deleteTimedItems: (ids: string[]) => void;
  /**
   * The items currently on the track, WITH the ids the library minted for them.
   *
   * `data` is surfaced too so a caller can match an item back to the row it came
   * from rather than trusting insertion order — the library is free to keep this
   * collection sorted.
   */
  timedItems?: ReadonlyArray<{ id: string; data?: unknown }>;
}

/**
 * The library's `MarkerTrack` and `TrackSource` constructors plus the destination
 * enum, injected.
 *
 * Passed in rather than imported so this module stays free of a top-level
 * library import: the player module is ~1 MB and is already loaded lazily, and
 * importing it here statically would pull it into any bundle that touches marker
 * bars.
 */
export interface MarkerBarHostDeps {
  MarkerTrack: new (args?: { label?: string }) => MarkerTrackLike;
  /**
   * `TrackSource` — wraps an already-registered track id so `addMarkerBar`
   * resolves it from the player's own track repository instead of fetching a URL.
   */
  TrackSource: { of: (trackId: string) => unknown };
  /** `ChromingTrackDestination.MARKER_BARS`. */
  destination: string;
  onError?: (message: string, error: unknown) => void;
}

/** Await one Observable emission as a promise. */
function first<T>(observable: Obs<T>): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    let settled = false;
    const sub = observable.subscribe({
      next: (value) => {
        if (settled) return;
        settled = true;
        resolve(value);
        // Unsubscribe AFTER settling: a synchronous emission would otherwise
        // reference `sub` before the assignment completes.
        queueMicrotask(() => sub.unsubscribe());
      },
      error: (error) => {
        if (settled) return;
        settled = true;
        reject(error instanceof Error ? error : new Error(String(error)));
      },
      complete: () => {
        // Completing without emitting is a real outcome for these APIs and must
        // not leave the caller hanging forever.
        if (settled) return;
        settled = true;
        reject(new Error('observable completed without emitting'));
      },
    });
  });
}

/** Fire an Observable we do not need the result of, without leaking its sub. */
function fire(observable: Obs<unknown> | undefined, onError?: (e: unknown) => void): void {
  if (!observable) return;
  try {
    const sub = observable.subscribe({
      next: () => queueMicrotask(() => sub.unsubscribe()),
      error: (error) => {
        onError?.(error);
        queueMicrotask(() => sub.unsubscribe());
      },
      complete: () => queueMicrotask(() => sub.unsubscribe()),
    });
  } catch (error) {
    onError?.(error);
  }
}

export function createMarkerBarHost(
  player: MarkerBarPlayer,
  deps: MarkerBarHostDeps
): MarkerBarHost {
  const { MarkerTrack, TrackSource, destination, onError } = deps;
  /** barId -> the track it was built from, so `removeBar` can detach it. */
  const trackOfBar = new Map<string, string>();

  return {
    createTrack(label: string): MarkerTrackHandle {
      const track = new MarkerTrack({ label });
      // `add` is synchronous and returns the registered track; the id it carries
      // is the library's own uuid, which is why the registry keeps a bar-id map
      // rather than trying to name tracks itself.
      const registered = player.track.add(track);
      const id = registered?.id ?? track.id;
      return {
        id,
        addTimedItems: (items) => track.addTimedItems(items),
        deleteTimedItems: (ids) => track.deleteTimedItems(ids),
        // A track with no `timedItems` accessor reports empty rather than
        // throwing: the registry only reads this to decide what to clear, and
        // clearing nothing is the safe answer.
        get timedItems() {
          return track.timedItems ?? [];
        },
      };
    },

    setTrackColor(trackId: string, color: string): void {
      // Colour is NOT a bar property. `ChromingMarkerBarConfig` is `{id, visible}`
      // and the handler API has no style method, so passing a colour to
      // `addMarkerBar` was never possible — every bar painted the library default
      // (`markerColor: 'teal'`) until this existed.
      //
      // What the library actually does: each chroming marker resolves its style
      // through an element chain
      //   {id: markerId} → {id: trackId} → class MarkerOnChroming → MarkerTrack → Marker
      // and `resolveStyle` merges ancestors first, then the element's own id rules.
      // So an ID rule on the TRACK wins over every class default and covers exactly
      // one bar — which is the per-track style granularity the registry already
      // keys on.
      if (!player.ui) return;
      try {
        player.ui.updateStyleRule({ id: trackId, style: { markerColor: color } });
      } catch (error) {
        onError?.(`updateStyleRule failed for track ${trackId}`, error);
      }
    },

    setMarkerColor(markerId: string, color: string): void {
      // The LEFTMOST link in the chain above, so this beats the track rule for
      // exactly one marker. Reachable only after the marker exists, because its id
      // is minted by the library on add — which is what the original plan read as
      // "no per-marker handle" There IS one: the track
      // exposes `timedItems`, so the ids can be read back straight after adding.
      if (!player.ui) return;
      try {
        player.ui.updateStyleRule({ id: markerId, style: { markerColor: color } });
      } catch (error) {
        onError?.(`updateStyleRule failed for marker ${markerId}`, error);
      }
    },

    setMarkerActive(markerId: string, active: boolean): void {
      // `MarkerOnChromingStyle` = `MarkerTrackStyle` + `active`, so this rides the
      // SAME id-rule mechanism as `setMarkerColor` and lands on the same leftmost
      // link of the resolution chain. The library never sets this itself — verified
      // against a test deployment: clicking a marker seeks and leaves `.active-marker` at zero
      // — so selection feedback is entirely ours to drive.
      //
      // Deselect writes `false` instead of dropping the rule, because the marker's
      // per-entity COLOUR rule is keyed on this same id and `removeStyleRules`
      // matches by id: removing would silently strip the colour too.
      if (!player.ui) return;
      try {
        player.ui.updateStyleRule({ id: markerId, style: { active } });
      } catch (error) {
        onError?.(`updateStyleRule failed for marker ${markerId} active=${active}`, error);
      }
    },

    clearMarkerStyles(markerIds: readonly string[]): void {
      // Marker rules must be dropped when their markers are, or the library's rule
      // list grows by one per marker per projection — and a lane re-projects on
      // every refetch. The track-rule leak this mirrors is what `clearTrackStyle`
      // exists for; this is the same hazard at marker granularity, which is a much
      // higher count.
      if (!player.ui || markerIds.length === 0) return;
      const doomed = new Set(markerIds);
      try {
        player.ui.removeStyleRules((rule) => !!rule?.id && doomed.has(rule.id));
      } catch (error) {
        onError?.('removeStyleRules failed for marker styles', error);
      }
    },

    clearTrackStyle(trackId: string): void {
      // `updateStyleRule` appends to a list the library never prunes, and a track
      // exists per bar per source. Matching on the id is safe here because the id
      // is the library's own track uuid — nothing else can carry it.
      if (!player.ui) return;
      try {
        player.ui.removeStyleRules((rule) => rule?.id === trackId);
      } catch (error) {
        onError?.(`removeStyleRules failed for track ${trackId}`, error);
      }
    },

    async createBar(trackId, config): Promise<MarkerBarHandle | undefined> {
      // `options` is `undefined` on purpose — see the module docstring. `config`
      // is the FOURTH argument on the public overload; passing it third is what
      // used to make the library reject the call as a bad `TrackLoadOptions`.
      let handler: MarkerBarHandlerLike | undefined;
      try {
        handler = await first(
          player.chroming.addMarkerBar(TrackSource.of(trackId), destination, undefined, {
            id: config.id,
            visible: config.visible,
          })
        );
      } catch (error) {
        // A bar id the chroming still holds cannot be added again. That is
        // recoverable — the bar is right there — and recovering matters because the
        // alternative is a lane that never comes back. Reusing the surviving
        // handler is strictly better than surfacing a warning and rendering
        // nothing, which is exactly what a hidden-then-shown lane used to do.
        handler = player.chroming.getMarkerBar(config.id);
        if (!handler) throw error;
        onError?.(`reused an existing marker bar for ${config.id}`, error);
      }
      if (!handler) return undefined;
      trackOfBar.set(config.id, trackId);
      // Set explicitly rather than trusting the add config: on the reuse path
      // above the bar keeps whatever visibility it had before.
      fire(handler.setVisibility(config.visible), (error) =>
        onError?.(`setVisibility failed for ${config.id}`, error)
      );

      return {
        setVisibility: (visible) => {
          fire(handler.setVisibility(visible), (error) =>
            onError?.(`setVisibility failed for ${config.id}`, error)
          );
        },
        subscribe: (listener) => {
          const sub = handler.onEvent$.subscribe({
            next: (event) => {
              // One event stream carries every bar concern; the registry only
              // acts on clicks, and the marker's own `data` is what identifies
              // it (`MarkerArgs` has no settable id).
              if (event?.type !== 'CHROMING_MARKER_BAR_ITEM_CLICK') return;
              const item = event.data?.item as { data?: unknown } | undefined;
              listener({ type: 'item-click', data: item?.data });
            },
            error: (error) => onError?.(`marker bar ${config.id} event stream failed`, error),
          });
          return () => sub.unsubscribe();
        },
      };
    },

    removeBar(barId: string): void {
      const handler = player.chroming.getMarkerBar(barId);
      const trackId = trackOfBar.get(barId);
      trackOfBar.delete(barId);
      // Detach the track from the bar before the track itself is unregistered.
      // The reverse order leaves the bar holding a track id the registry has
      // already deleted, which is the state that renders an empty ghost lane.
      if (handler && trackId) {
        fire(handler.removeTrack(trackId), (error) =>
          onError?.(`removeTrack failed for ${barId}`, error)
        );
      }
      // THEN drop the bar itself. Detaching the track is not removing the bar:
      // the chroming still holds `barId`, so the next `addMarkerBar` for this lane
      // fails with "already exists". That is what made a hidden lane
      // unrecoverable — hide tore the track off, show could not re-add the bar,
      // and the failure was only a console warning over an empty lane.
      if (player.chroming.deleteMarkerBar) {
        fire(player.chroming.deleteMarkerBar(barId), (error) =>
          onError?.(`deleteMarkerBar failed for ${barId}`, error)
        );
      }
    },

    removeTrack(trackId: string): void {
      try {
        player.track.delete(trackId);
      } catch (error) {
        onError?.(`track.delete failed for ${trackId}`, error);
      }
    },
  };
}
