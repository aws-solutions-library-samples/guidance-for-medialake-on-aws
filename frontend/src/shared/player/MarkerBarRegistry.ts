/**
 * Owns every marker bar and track on a player, and is the only thing that drives them.
 *
 * Talks to the player through {@link MarkerBarHost}, a five-method port — the real
 * adapter lives with the hook, tests drive a fake. That keeps the library calls in one
 * place and the lifecycle rules below testable without a browser.
 *
 * Three rules, each pinned by a test:
 *
 * 1. Every async continuation re-checks {@link epoch} and returns without touching state
 *    if it has moved, so a track resolving for a superseded source cannot overwrite the
 *    current one.
 * 2. Subscriptions are held per bar in `this._bars` and torn down from the live map, not
 *    appended to an array captured from an earlier run.
 * 3. Pending work is capped by {@link MAX_PENDING_MARKER_SETS}, dropping the OLDEST —
 *    the newest projection is the one worth applying.
 *
 * `setMarkers` tolerates a bar that does not exist yet. Marker feeds are driven by the
 * SELECTION, not by this registry, so a feed can resolve while {@link sync} is still
 * awaiting `createBar` for an earlier spec (bars are created one at a time). A push for
 * an unknown bar is held in `_preRegistration` and flushed when the bar registers; the
 * feed's effect would never fire again on its own. Bounded by pruning to the wanted set
 * on every {@link sync}.
 *
 * Style is held per TRACK: `MarkerUpdateableAttrs` exposes `label` only, so there is no
 * per-marker restyle, and the resolved colour is stored against the bar at creation.
 */

import type { MarkerArgs } from '@byomakase/omakase-player';
import { provisionalMarkerColor } from '@/config/marker-colors';

/**
 * The colour a bar actually paints with.
 *
 * The lane's resolved colour is its identity and is stored untreated; a candidate
 * bar paints a ghosted variant of that same colour so it reads as "this lane,
 * unapproved" instead of as a second approved lane. Kept in one
 * function so creation and restyle cannot disagree, which is how a treatment
 * silently gets lost on a theme change.
 */
function paintedColor(spec: { color: string; provisional?: boolean }): string {
  return spec.provisional ? provisionalMarkerColor(spec.color) : spec.color;
}

/** Cap on queued marker sets per bar. The newest projection is the useful one. */
export const MAX_PENDING_MARKER_SETS = 1;

/** What the registry needs a bar to be. A projection of the server's `MarkerBar`. */
export interface MarkerBarSpec {
  /** Server-assigned, deterministic, opaque. The registry's primary key. */
  id: string;
  /** Rendered lane name — becomes the track label. */
  label: string;
  /** Already resolved to a concrete colour string (Konva cannot read a CSS var). */
  color: string;
  /** Whether the bar should be mounted visible. Candidate bars arrive `false`. */
  visible: boolean;
  /**
   * This bar shows unapproved (candidate) content.
   *
   * Drives the provisional treatment the canvas needs. Kept as a flag
   * rather than a pre-treated colour so `color` stays the lane's real identity
   * and the treatment stays in one place — a caller cannot forget to apply it and
   * a restyle cannot lose it.
   */
  provisional?: boolean;
}

/** A marker track, as far as the registry cares. */
export interface MarkerTrackHandle {
  readonly id: string;
  addTimedItems(items: MarkerArgs[]): void;
  deleteTimedItems(ids: string[]): void;
  /** Current items, used to clear a track (there is no `removeAllMarkers`). */
  readonly timedItems: ReadonlyArray<{ id: string; data?: unknown }>;
}

/** A created bar's handler. */
export interface MarkerBarHandle {
  setVisibility(visible: boolean): void;
  /** Subscribe to bar events; returns an unsubscribe function. */
  subscribe(listener: (event: MarkerBarEvent) => void): () => void;
}

/** The only bar event the registry acts on. */
export interface MarkerBarEvent {
  type: 'item-click';
  /** The marker's `data` payload, unparsed — the registry does not interpret it. */
  data: unknown;
}

/**
 * The player surface the registry drives.
 *
 * `createBar` is async because the library's is (`Observable<barId>`); everything
 * else is synchronous. Keeping the async boundary at exactly one method is what
 * makes the epoch discipline auditable — there is one place a continuation can
 * come back late.
 */
export interface MarkerBarHost {
  /** Build an in-memory track and register it with the player. */
  createTrack(label: string): MarkerTrackHandle;
  /**
   * Set the colour every marker on this TRACK paints with.
   *
   * Per-track, not per-marker, and not part of `createBar`: the chroming's bar
   * config carries only `{id, visible}`, so colour is not a bar property at all —
   * it is a style rule the library resolves per marker, and the track id is the
   * nearest handle in that resolution chain. See `markerBarHost.ts`.
   *
   * Must be applied BEFORE markers are added, and again to repaint.
   */
  setTrackColor(trackId: string, color: string): void;
  /**
   * Override the colour of ONE marker, beating its track's rule.
   *
   * Separate from `setTrackColor` because it is only reachable after the marker
   * exists — the library mints the id on add. Used for per-entity colour, where a
   * lane's markers carry different colours for different speakers/faces.
   */
  setMarkerColor(markerId: string, color: string): void;
  /**
   * Mark ONE marker as the selected/active one.
   *
   * `MarkerOnChromingStyle` carries an `active` flag alongside `markerColor`, and
   * the chroming's own CSS keys a treatment off it. Selection therefore costs
   * nothing from the colour channel — which matters, because colour is fully
   * spoken for: the token is the lane's identity and the hues within it are the
   * per-entity identity, so recolouring the selected marker would stop it saying
   * which lane and which person it belongs to.
   *
   * Set `false` to deselect rather than dropping the rule: the marker's colour
   * rule shares its id, so removing by id would take the per-entity colour with
   * it.
   */
  setMarkerActive(markerId: string, active: boolean): void;
  /** Drop the style rules for these markers. Rules outlive their markers. */
  clearMarkerStyles(markerIds: readonly string[]): void;
  /**
   * Drop this track's style rule.
   *
   * Style rules live in a list the library never prunes, and a track is created
   * per bar per source. Without this, every source switch would leak a rule for a
   * track that no longer exists.
   */
  clearTrackStyle(trackId: string): void;
  /** Create a bar from an already-registered track. Resolves to its handler. */
  createBar(
    trackId: string,
    // `label` is the lane's name, for surfaces that draw one beside the bar (the
    // standalone control bar). The chroming's bars have no label and ignore it.
    config: { id: string; visible: boolean; color: string; label?: string }
  ): Promise<MarkerBarHandle | undefined>;
  /** Remove a bar from the chroming. */
  removeBar(barId: string): void;
  /** Unregister a track from the player. */
  removeTrack(trackId: string): void;
}

interface RegisteredBar {
  spec: MarkerBarSpec;
  track: MarkerTrackHandle;
  handle: MarkerBarHandle | undefined;
  unsubscribe: (() => void) | undefined;
  /** Marker set queued while the bar was still being created. */
  pending: MarkerArgs[][];
  /** Resolved at creation, re-applied by {@link MarkerBarRegistry.restyle}. */
  color: string;
  visible: boolean;
  /**
   * The last marker set applied to this bar.
   *
   * Kept so a RESTYLE or a recreate can re-apply the markers without the feed
   * running again. Necessary rather than convenient: the chroming resolves a
   * marker's style once, when the marker is ADDED, so repainting means re-adding
   * — and the feed that produced the markers has no reason to re-run for a theme
   * switch. Before this, a colour change tore the bar down and rebuilt it with
   * nothing on it: a theme switch EMPTIED every lane.
   */
  lastMarkers: MarkerArgs[];
  /**
   * Marker ids this bar has written a style rule for.
   *
   * Tracked so the rules can be dropped when their markers are replaced or the bar
   * is torn down — the library keeps rules in a list it never prunes, and at marker
   * granularity that is one rule per marker per projection.
   */
  markerStyleIds: string[];
}

export interface MarkerBarRegistryOptions {
  host: MarkerBarHost;
  /** Called when a marker is clicked. Receives the marker's raw `data`. */
  onMarkerClick?: (data: unknown) => void;
  /** Reports failures without letting one bar take out the rest. */
  onError?: (message: string, error: unknown) => void;
}

export class MarkerBarRegistry {
  private readonly _host: MarkerBarHost;
  private readonly _onMarkerClick: ((data: unknown) => void) | undefined;
  private readonly _onError: ((message: string, error: unknown) => void) | undefined;

  /** barId -> registration. Insertion order is the mount order. */
  private readonly _bars = new Map<string, RegisteredBar>();
  /** trackId -> barId. The reverse lookup an event needs. */
  private readonly _trackToBar = new Map<string, string>();
  /**
   * Markers pushed for a bar that is not registered yet.
   *
   * One set per bar id — the newest projection is the useful one. Pruned to the
   * wanted set on every {@link sync}, so this cannot outgrow the mount budget.
   */
  private readonly _preRegistration = new Map<string, MarkerArgs[]>();

  private _epoch = 0;
  private _disposed = false;
  /**
   * True while the registry is writing to the player.
   *
   * Programmatic changes echo back as events. Without this flag, a visibility
   * write would arrive at the click/visibility handler indistinguishable from a
   * user gesture, and the handler would write again — a loop whose only natural
   * end is a stack overflow.
   */
  private _applyingProjection = false;
  /**
   * The marker the reader has selected, in the caller's OWN terms.
   *
   * Held as `(barId, segmentId)` rather than as a library marker id, because the
   * library mints a fresh id every time a lane re-adds its markers — which happens
   * on every refetch and every restyle. Keeping the durable identity here means a
   * refetch cannot silently move the selection to a different segment or lose it.
   */
  private _selection: { barId: string; segmentId: string } | null = null;
  /**
   * The library-minted id currently carrying the `active` flag, if any.
   *
   * Tracked separately from {@link _selection} because it is the only handle for
   * turning the flag back OFF, and because it can legitimately be null while a
   * selection exists: the selected lane may be unmounted (hidden, or a candidate
   * the reader has not opted into), in which case there is nothing to mark.
   */
  private _activeMarkerId: string | null = null;

  constructor(options: MarkerBarRegistryOptions) {
    this._host = options.host;
    this._onMarkerClick = options.onMarkerClick;
    this._onError = options.onError;
  }

  /** The current generation. Async continuations compare against this. */
  get epoch(): number {
    return this._epoch;
  }

  /** True while the registry is mid-write. Event handlers check this. */
  get isApplyingProjection(): boolean {
    return this._applyingProjection;
  }

  /** Mounted bar ids, in mount order. */
  get barIds(): string[] {
    return [...this._bars.keys()];
  }

  /** The resolved colour a bar was created with (per-TRACK style). */
  colorOf(barId: string): string | undefined {
    return this._bars.get(barId)?.color;
  }

  /**
   * Invalidate every in-flight continuation.
   *
   * Called before a source switch and by {@link dispose}. Anything that resolves
   * after this sees a changed epoch and does nothing.
   */
  bumpEpoch(): number {
    this._epoch += 1;
    return this._epoch;
  }

  /**
   * Bring the mounted bars in line with `specs`, in order.
   *
   * Bars absent from `specs` are removed; new ones are created. A bar whose COLOUR
   * changed is restyled in place — a theme switch must not destroy and
   * rebuild every bar. A bar whose LABEL changed is recreated, because the label is
   * the track's, fixed at construction; its markers are carried across. A bar that
   * is merely toggling visibility is NOT recreated — that would rebuild every
   * marker on it, which is the reason visibility is a property rather than a mount
   * decision.
   */
  async sync(specs: readonly MarkerBarSpec[]): Promise<void> {
    if (this._disposed) return;
    const epoch = this._epoch;
    const wanted = new Map(specs.map((spec) => [spec.id, spec]));

    // Drop buffered markers for bars nobody wants any more. Without this a lane
    // the user hid would keep its projection alive for the player's lifetime.
    for (const barId of [...this._preRegistration.keys()]) {
      if (!wanted.has(barId)) this._preRegistration.delete(barId);
    }

    for (const barId of [...this._bars.keys()]) {
      const spec = wanted.get(barId);
      if (!spec) {
        this._teardownBar(barId);
        continue;
      }
      const existing = this._bars.get(barId)!;
      if (existing.spec.label !== spec.label) {
        this._recreateBar(barId);
        continue;
      }
      if (existing.color !== spec.color || existing.spec.provisional !== spec.provisional) {
        this._restyle(existing, spec.color, spec.provisional);
      }
      if (existing.visible !== spec.visible) this.setVisible(barId, spec.visible);
      existing.spec = spec;
    }

    for (const spec of specs) {
      if (this._bars.has(spec.id)) continue;
      await this._createBar(spec, epoch);
      // Re-check AFTER the await: a source switch during creation must not leave
      // the rest of the loop building bars for an asset nobody is watching.
      if (this._isStale(epoch)) return;
    }
  }

  /**
   * Repaint one bar in place — the theme repaint.
   *
   * Two steps, and the second is not optional. Updating the track's style rule
   * changes what the library WOULD resolve, but the chroming resolves a marker's
   * style when the marker is added and never again, so the existing markers must be
   * re-added for the new colour to reach the DOM.
   *
   * A bar still being created needs neither: its rule is set before its markers
   * exist, so it will resolve the new colour on its own.
   */
  private _restyle(registration: RegisteredBar, color: string, provisional?: boolean): void {
    registration.color = color;
    try {
      this._host.setTrackColor(registration.track.id, paintedColor({ color, provisional }));
    } catch (error) {
      this._onError?.(`failed to restyle marker bar ${registration.spec.id}`, error);
      return;
    }
    if (!registration.handle || registration.lastMarkers.length === 0) return;
    this._applyMarkers(registration, registration.lastMarkers);
  }

  private async _createBar(spec: MarkerBarSpec, epoch: number): Promise<void> {
    let track: MarkerTrackHandle;
    try {
      track = this._host.createTrack(spec.label);
    } catch (error) {
      this._onError?.(`failed to create marker track for ${spec.id}`, error);
      return;
    }

    // BEFORE any marker exists. The chroming resolves a marker's colour when the
    // marker is added, so a rule set afterwards would leave the first projection
    // painted in the library's default (teal) until something re-added it.
    try {
      this._host.setTrackColor(track.id, paintedColor(spec));
    } catch (error) {
      // A bar in the wrong colour still shows its data — better than no bar.
      this._onError?.(`failed to colour marker bar ${spec.id}`, error);
    }

    // Registered BEFORE the await so a marker set arriving mid-creation has
    // somewhere to queue rather than being dropped.
    const registration: RegisteredBar = {
      spec,
      track,
      handle: undefined,
      unsubscribe: undefined,
      pending: [],
      color: spec.color,
      visible: spec.visible,
      lastMarkers: [],
      markerStyleIds: [],
    };
    // Adopt anything pushed before this bar existed. Sequential creation means a
    // later spec's feed can resolve while an earlier spec is still awaiting.
    const buffered = this._preRegistration.get(spec.id);
    if (buffered) {
      this._preRegistration.delete(spec.id);
      registration.pending.push(buffered);
    }
    this._bars.set(spec.id, registration);
    this._trackToBar.set(track.id, spec.id);

    let handle: MarkerBarHandle | undefined;
    try {
      handle = await this._host.createBar(track.id, {
        id: spec.id,
        visible: spec.visible,
        color: spec.color,
        label: spec.label,
      });
    } catch (error) {
      this._onError?.(`failed to create marker bar ${spec.id}`, error);
      this._teardownBar(spec.id);
      return;
    }

    // The guard that v1 lacked. A bar resolving for a superseded source must not
    // attach a subscription or flush markers onto the new asset's player.
    if (this._isStale(epoch) || this._bars.get(spec.id) !== registration) {
      // Detach the player resources AND drop the bookkeeping. Detaching alone
      // would leave a registration with no handle in `_bars`, which a later sync
      // would see as already-mounted and skip recreating — a bar that can never
      // be driven again. Only remove the map entries if they are still OURS: if
      // another registration replaced this one, they belong to it.
      this._detach(registration);
      if (this._bars.get(spec.id) === registration) this._bars.delete(spec.id);
      if (this._trackToBar.get(track.id) === spec.id) this._trackToBar.delete(track.id);
      return;
    }

    if (!handle) {
      // The player accepted the track but produced no handler. Nothing can drive
      // this bar, so it is torn down rather than left as an invisible husk that
      // later syncs would keep believing in.
      this._onError?.(`marker bar ${spec.id} produced no handler`, undefined);
      this._teardownBar(spec.id);
      return;
    }

    registration.handle = handle;
    registration.unsubscribe = handle.subscribe((event) => this._onBarEvent(event));

    const queued = registration.pending.pop();
    registration.pending.length = 0;
    if (queued) this._applyMarkers(registration, queued);
  }

  /**
   * Replace a bar's markers.
   *
   * Queued if the bar is still being created. The queue holds ONE set: if two
   * projections land during creation the newer one is correct, so the older is
   * dropped rather than applied and immediately overwritten.
   */
  setMarkers(barId: string, markers: MarkerArgs[]): void {
    if (this._disposed) return;
    const registration = this._bars.get(barId);
    if (!registration) {
      // The bar does not exist yet. Hold the newest projection so `_createBar`
      // can adopt it — returning here is what silently emptied a lane.
      this._preRegistration.set(barId, markers);
      return;
    }
    if (!registration.handle) {
      registration.pending.push(markers);
      while (registration.pending.length > MAX_PENDING_MARKER_SETS) {
        registration.pending.shift();
      }
      return;
    }
    this._applyMarkers(registration, markers);
  }

  private _applyMarkers(registration: RegisteredBar, markers: MarkerArgs[]): void {
    // Remembered even if the apply below throws: a restyle re-applying the set the
    // caller last ASKED for is more useful than re-applying nothing.
    registration.lastMarkers = markers;
    this._applyingProjection = true;
    try {
      // There is no `removeAllMarkers()` in 1.1.0 — clearing is an explicit
      // delete of the current ids. Snapshotted first because deleting mutates
      // the collection being read.
      const existing = registration.track.timedItems.map((item) => item.id);
      if (existing.length > 0) registration.track.deleteTimedItems(existing);
      // Style rules outlive the markers they were written for, so the outgoing
      // set's rules go with it. Without this a lane leaks one rule per marker per
      // refetch into a list the library never prunes.
      this._releaseMarkerStyles(registration);
      if (markers.length > 0) registration.track.addTimedItems(markers);
      this._paintMarkerColors(registration, markers);
      // Re-adding MINTS NEW IDS, so any selection on this lane now points at a
      // marker that no longer exists. `_releaseMarkerStyles` above has already
      // dropped the dead flag; this resolves the selection against the incoming
      // set. Without it a refetch silently loses the treatment while the panel
      // still shows the row as selected.
      if (this._selection?.barId === registration.spec.id) this._applySelection();
    } catch (error) {
      this._onError?.(`failed to apply markers to ${registration.spec.id}`, error);
    } finally {
      this._applyingProjection = false;
    }
  }

  /**
   * Give individually-coloured markers their own style rule.
   *
   * Per-entity colour reached the Segment Metadata tab but never the
   * canvas: every marker on a lane painted the track colour, so two faces that the
   * tab showed in two colours were one colour on the bar. The plan recorded that as
   * unreachable — "the only per-marker handle is a minted uuid" — but the id is readable straight after `addTimedItems` via the track's
   * own `timedItems`, so the handle was there all along.
   *
   * Matched on `data.segmentId`, NOT on insertion order. The library owns this
   * collection and is free to keep it sorted; index correspondence would silently
   * paint the wrong marker the day it does. A marker whose id cannot be matched
   * keeps the lane colour, which is the honest fallback.
   */
  private _paintMarkerColors(registration: RegisteredBar, markers: MarkerArgs[]): void {
    const wanted = new Map<string, string>();
    for (const marker of markers) {
      const data = marker.data as { segmentId?: string; entityColor?: string } | undefined;
      if (data?.segmentId && data.entityColor) wanted.set(data.segmentId, data.entityColor);
    }
    if (wanted.size === 0) return;

    const painted: string[] = [];
    for (const item of registration.track.timedItems) {
      const segmentId = (item.data as { segmentId?: string } | undefined)?.segmentId;
      const color = segmentId ? wanted.get(segmentId) : undefined;
      if (!color) continue;
      try {
        this._host.setMarkerColor(item.id, color);
        painted.push(item.id);
      } catch (error) {
        // One marker in the lane colour is a cosmetic loss; failing the whole
        // projection over it would cost the lane its data.
        this._onError?.(`failed to colour marker ${item.id}`, error);
      }
    }
    registration.markerStyleIds = painted;
  }

  /** Drop the marker-level style rules this bar currently owns. */
  private _releaseMarkerStyles(registration: RegisteredBar): void {
    const ids = [...registration.markerStyleIds];
    // The selection flag is a marker-level rule too, and its marker is going away
    // with the rest of them. Dropped here rather than set to `false`: `false` is
    // the right move for a LIVE marker (it preserves the per-entity colour rule
    // sharing that id), but for a deleted one there is no colour left to protect
    // and the rule would just sit in a list the library never prunes — one entry
    // per lane per refetch.
    if (this._selection?.barId === registration.spec.id && this._activeMarkerId) {
      ids.push(this._activeMarkerId);
      this._activeMarkerId = null;
    }
    if (ids.length === 0) return;
    try {
      this._host.clearMarkerStyles(ids);
    } catch (error) {
      this._onError?.(`failed to clear marker styles for ${registration.spec.id}`, error);
    }
    registration.markerStyleIds = [];
  }

  /**
   * Mark which marker the reader has selected, or clear it.
   *
   * Idempotent: re-sending the current selection does nothing, so a component that
   * re-renders on every playhead tick cannot churn style rules.
   *
   * Tolerates a selection whose lane is not mounted. That is a normal state, not an
   * error — a reader can select a marker and then hide its lane, and the treatment
   * has to reappear when the lane comes back rather than being lost.
   */
  setSelection(selection: { barId: string; segmentId: string } | null): void {
    if (this._disposed) return;
    const current = this._selection;
    if (current?.barId === selection?.barId && current?.segmentId === selection?.segmentId) {
      return;
    }
    this._clearActiveMarker();
    this._selection = selection;
    this._applySelection();
  }

  /**
   * Turn the `active` flag off wherever it currently is.
   *
   * Writes `false` rather than dropping the rule — the marker's per-entity COLOUR
   * rule is keyed on the same id, and the host's clear matches by id, so removing
   * would take the colour with it.
   */
  private _clearActiveMarker(): void {
    if (!this._activeMarkerId) return;
    try {
      this._host.setMarkerActive(this._activeMarkerId, false);
    } catch (error) {
      this._onError?.(`failed to deselect marker ${this._activeMarkerId}`, error);
    }
    this._activeMarkerId = null;
  }

  /**
   * Resolve the current selection to a live marker and mark it.
   *
   * Matched on `data.segmentId`, exactly like `_paintMarkerColors`, and for the
   * same reason: the library owns `timedItems` and is free to keep it sorted, so
   * index correspondence would eventually mark the wrong marker.
   */
  private _applySelection(): void {
    const selection = this._selection;
    if (!selection) return;
    const registration = this._bars.get(selection.barId);
    if (!registration) return;
    let markerId: string | undefined;
    for (const item of registration.track.timedItems) {
      const segmentId = (item.data as { segmentId?: string } | undefined)?.segmentId;
      if (segmentId === selection.segmentId) {
        markerId = item.id;
        break;
      }
    }
    if (!markerId) return;
    try {
      this._host.setMarkerActive(markerId, true);
      this._activeMarkerId = markerId;
    } catch (error) {
      this._onError?.(`failed to select marker ${markerId}`, error);
    }
  }

  /** Show or hide a bar. One property — never a mount decision. */
  setVisible(barId: string, visible: boolean): void {
    if (this._disposed) return;
    const registration = this._bars.get(barId);
    if (!registration) return;
    registration.visible = visible;
    if (!registration.handle) return;
    this._applyingProjection = true;
    try {
      registration.handle.setVisibility(visible);
    } catch (error) {
      this._onError?.(`failed to set visibility on ${barId}`, error);
    } finally {
      this._applyingProjection = false;
    }
  }

  private _onBarEvent(event: MarkerBarEvent): void {
    // A programmatic write echoing back is not user intent.
    if (this._applyingProjection || this._disposed) return;
    if (event.type === 'item-click') this._onMarkerClick?.(event.data);
  }

  private _isStale(epoch: number): boolean {
    return this._disposed || epoch !== this._epoch;
  }

  /** Release a registration's player resources without touching the maps. */
  private _detach(registration: RegisteredBar): void {
    try {
      registration.unsubscribe?.();
    } catch (error) {
      this._onError?.('failed to unsubscribe a marker bar', error);
    }
    registration.unsubscribe = undefined;
    try {
      this._host.removeBar(registration.spec.id);
    } catch (error) {
      this._onError?.(`failed to remove marker bar ${registration.spec.id}`, error);
    }
    try {
      this._host.removeTrack(registration.track.id);
    } catch (error) {
      this._onError?.(`failed to remove marker track ${registration.track.id}`, error);
    }
    // The style rule outlives the track unless it is dropped: the library keeps
    // rules in a list it never prunes, and a track is created per bar per source.
    // Given this whole effort started from a 14 GB leak, a per-source-switch leak
    // of one rule per lane is not acceptable even though each is small.
    try {
      this._host.clearTrackStyle(registration.track.id);
    } catch (error) {
      this._onError?.(`failed to clear style for track ${registration.track.id}`, error);
    }
    // Same hazard, higher count — see `_releaseMarkerStyles`, which also drops the
    // selection flag when the selected marker belongs to this bar. `_selection`
    // itself is KEPT: the lane may be coming straight back (a recreate for a label
    // change, or a hidden lane being reshown), and the treatment should return with
    // it rather than needing the reader to click again.
    this._releaseMarkerStyles(registration);
    registration.handle = undefined;
    registration.pending.length = 0;
  }

  private _teardownBar(barId: string): void {
    const registration = this._bars.get(barId);
    if (!registration) return;
    this._detach(registration);
    this._bars.delete(barId);
    this._preRegistration.delete(barId);
    this._trackToBar.delete(registration.track.id);
  }

  /**
   * Tear a bar down but KEEP its markers for the bar that replaces it.
   *
   * Used when a spec change forces a recreate (a changed label — the label is the
   * track's, set at construction). Without this the recreated bar came up empty:
   * the marker feed has no reason to re-run for a label change, and `setMarkers`
   * had already been called.
   */
  private _recreateBar(barId: string): void {
    const registration = this._bars.get(barId);
    if (!registration) return;
    // The newest projection this bar has been GIVEN, applied or not. A bar still
    // being created holds its markers in `pending` (nothing can be applied before
    // the handle exists) and `lastMarkers` is still empty — and `_detach` clears
    // `pending`. Reading only `lastMarkers` therefore lost the markers whenever a
    // label change raced bar creation, which is precisely when a rename happens:
    // the projection and the bar list arrive together.
    const markers =
      registration.pending[registration.pending.length - 1] ?? registration.lastMarkers;
    this._teardownBar(barId);
    if (markers.length > 0) this._preRegistration.set(barId, markers);
  }

  /**
   * Tear everything down. Idempotent, and safe to call from a React cleanup.
   *
   * Bumps the epoch FIRST so a creation already in flight cannot re-register a bar
   * behind the teardown — the sequence, not just the set of steps, is what makes
   * "zero bars after a source switch" hold.
   */
  dispose(): void {
    this.bumpEpoch();
    this._disposed = true;
    for (const barId of [...this._bars.keys()]) this._teardownBar(barId);
    this._bars.clear();
    this._trackToBar.clear();
    this._preRegistration.clear();
    // `_teardownBar` already forgot the marker id; drop the durable selection too,
    // so a registry rebuilt over the same player does not resurrect a stale one.
    this._selection = null;
    this._activeMarkerId = null;
  }

  /** Test/diagnostic view: is anything still registered? */
  get isEmpty(): boolean {
    return this._bars.size === 0 && this._trackToBar.size === 0 && this._preRegistration.size === 0;
  }
}
