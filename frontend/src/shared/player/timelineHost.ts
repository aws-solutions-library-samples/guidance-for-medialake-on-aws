/**
 * Timeline host — a narrow port for driving the Omakase Player v1.1 TIMELINE
 * (the reference player's bottom zone: scrubber lane + marker lanes) without
 * handing consumers the raw player instance.
 *
 * Same design as {@link ./markerBarHost}: library classes are injected (the
 * player module is ~1 MB and loads lazily; a static import here would pull it
 * into every bundle that touches the port), and the port's identity is tied to
 * one player instance's lifetime.
 *
 * v1.1 model (differs from the 0.x reference player's MarkerLane/PeriodMarker):
 * a `MarkerTrack` holds timed items whose `temporal` is a SPAN with
 * seconds-as-string endpoints; a `MarkerTrackLane` renders a track on the
 * timeline with draggable in/out handles (editable while the track's items are
 * not locked). Drags call the track's update hook, which emits
 * `TIMED_ITEMS_TRACK_ITEMS_UPDATING/UPDATED` events we surface as ms values.
 */

import { logger } from '@/utils/logger';

/** Minimal Observable structural type (rxjs without importing rxjs). */
interface Obs<T> {
  subscribe: (observer: {
    next?: (value: T) => void;
    error?: (error: unknown) => void;
    complete?: () => void;
  }) => {
    unsubscribe: () => void;
  };
}

/** Milliseconds → the numeric seconds string the library's timebase parses. */
export function msToTemporalSeconds(ms: number): string {
  return (Math.max(0, ms) / 1000).toFixed(3);
}

/** A SPAN temporal (or a whole timed item state) → integer milliseconds, or null. */
export function temporalSpanToMs(
  temporal: { start?: unknown; end?: unknown } | undefined
): { startMs: number; endMs: number } | null {
  if (!temporal) return null;
  const start = Number.parseFloat(String(temporal.start));
  const end = Number.parseFloat(String(temporal.end));
  if (!Number.isFinite(start) || !Number.isFinite(end)) return null;
  return { startMs: Math.round(start * 1000), endMs: Math.round(end * 1000) };
}

/** The events a marker track emits that mean "an item's temporal moved". */
const SPAN_CHANGE_EVENT_TYPES = new Set([
  'TIMED_ITEMS_TRACK_ITEMS_UPDATING',
  'TIMED_ITEMS_TRACK_ITEMS_UPDATED',
]);

// Injected library surface (structural, see MarkerBarHostDeps for rationale)

interface TimedItemLike {
  id: string;
  temporal?: { type?: unknown; start?: unknown; end?: unknown };
}

interface MarkerTrackLike {
  id: string;
  addTimedItems: (items: unknown[]) => void;
  updateTimedItem: (id: string, attrs: { temporal?: unknown }) => void;
  timedItems?: ReadonlyArray<TimedItemLike>;
  onEvent$?: Obs<{ type: string }>;
  areTimedItemsLocked?: boolean;
}

interface MarkerTrackLaneLike {
  addTrack: (track: unknown) => void;
}

interface TimelineApiLike {
  addTimelineLane: (lane: unknown) => unknown;
  getScrubberLane?: () => {
    style: Record<string, unknown>;
    setStyle?: (style: Record<string, unknown>) => void;
  };
  destroy: () => void;
}

/** The slice of the OmakasePlayer instance this port needs. */
export interface TimelinePlayer {
  createTimeline: (configAndStyle?: Record<string, unknown>) => Obs<TimelineApiLike>;
}

export interface TimelineHostDeps {
  MarkerTrack: new (args?: Record<string, unknown>) => MarkerTrackLike;
  MarkerTrackLane: new (configAndStyle?: Record<string, unknown>) => MarkerTrackLaneLike;
  /** `TimedItemTemporalType.SPAN`. */
  spanType: unknown;
  onError?: (message: string, error: unknown) => void;
}

// Public port surface

export interface SpanMs {
  startMs: number;
  endMs: number;
}

/** One marker lane holding a single editable span (the trim range). */
export interface TrimMarkerLaneHandle {
  /**
   * Create (first call) or move (subsequent calls) the span marker.
   * Programmatic moves do NOT echo through {@link onSpanChange}.
   */
  setSpan: (span: SpanMs, label?: string) => void;
  /** Current span as the library knows it, or null before creation. */
  getSpan: () => SpanMs | null;
  /**
   * Subscribe to handle drags (fires during and at the end of a drag).
   * Returns an unsubscribe function.
   */
  onSpanChange: (callback: (span: SpanMs) => void) => () => void;
}

export interface TimelineHandle {
  /** Add a marker lane for the trim span. */
  addTrimLane: (options?: {
    description?: string;
    /** Marker + lane styling overrides (library `MarkerTrackLaneStyle`). */
    style?: Record<string, unknown>;
    /** Render handles as non-editable. */
    locked?: boolean;
  }) => TrimMarkerLaneHandle;
  destroy: () => void;
}

export interface TimelineHost {
  /**
   * Create the timeline into the container with the given element id (the
   * element must be in the DOM). One timeline per call; destroy the handle
   * before creating another.
   */
  create: (options: {
    htmlElementId: string;
    /** Library `TimelineConfig` overrides (zoom, scrubber behavior…). */
    config?: Record<string, unknown>;
    /** Library `TimelineStyle` overrides (colors, pane widths…). */
    style?: Record<string, unknown>;
    /** Library `ScrubberLaneStyle` overrides applied to the built-in scrubber lane. */
    scrubberStyle?: Record<string, unknown>;
  }) => Promise<TimelineHandle>;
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
        queueMicrotask(() => sub.unsubscribe());
      },
      error: (error) => {
        if (settled) return;
        settled = true;
        reject(error instanceof Error ? error : new Error(String(error)));
      },
      complete: () => {
        if (settled) return;
        settled = true;
        reject(new Error('observable completed without emitting'));
      },
    });
  });
}

export function createTimelineHost(player: TimelinePlayer, deps: TimelineHostDeps): TimelineHost {
  const { MarkerTrack, MarkerTrackLane, spanType, onError } = deps;
  const reportError =
    onError ?? ((message: string, error: unknown) => logger.warn(message, { error }));

  return {
    async create({ htmlElementId, config, style, scrubberStyle }) {
      const timeline = await first(
        player.createTimeline({
          htmlElementId,
          zoomWheelEnabled: false,
          ...config,
          style,
        })
      );

      if (scrubberStyle) {
        try {
          const scrubberLane = timeline.getScrubberLane?.();
          // v1.1 lanes: `style` is getter-only; mutation goes through setStyle.
          scrubberLane?.setStyle?.(scrubberStyle);
        } catch (error) {
          reportError('[timelineHost] scrubber lane styling failed', error);
        }
      }

      let destroyed = false;

      const handle: TimelineHandle = {
        addTrimLane(options = {}) {
          const track = new MarkerTrack();
          if (options.locked && 'areTimedItemsLocked' in track) {
            track.areTimedItemsLocked = true;
          }
          const lane = new MarkerTrackLane({
            description: options.description,
            style: options.style,
          });
          timeline.addTimelineLane(lane);
          lane.addTrack(track);

          let markerId: string | null = null;
          /** Depth counter: ignore track events caused by our own setSpan. */
          let applying = 0;
          const listeners = new Set<(span: SpanMs) => void>();

          const readSpan = (): SpanMs | null => {
            const item = markerId
              ? track.timedItems?.find((i) => i.id === markerId)
              : track.timedItems?.[0];
            return temporalSpanToMs(item?.temporal ?? undefined);
          };

          const trackSub = track.onEvent$?.subscribe({
            next: (event) => {
              if (!SPAN_CHANGE_EVENT_TYPES.has(event.type) || applying > 0) return;
              const span = readSpan();
              if (!span) return;
              listeners.forEach((listener) => listener(span));
            },
            error: (error) => reportError('[timelineHost] marker track event stream failed', error),
          });
          // Tie the subscription to the timeline's life.
          const previousDestroy = handle.destroy;
          handle.destroy = () => {
            try {
              trackSub?.unsubscribe();
            } catch {
              /* already closed */
            }
            previousDestroy();
          };

          return {
            setSpan(span, label) {
              const temporal = {
                type: spanType,
                start: msToTemporalSeconds(span.startMs),
                end: msToTemporalSeconds(span.endMs),
              };
              applying += 1;
              try {
                if (markerId === null) {
                  track.addTimedItems([{ temporal, label }]);
                  markerId = track.timedItems?.[0]?.id ?? null;
                } else {
                  track.updateTimedItem(markerId, { temporal });
                }
              } catch (error) {
                reportError('[timelineHost] failed to set trim span', error);
              } finally {
                applying -= 1;
              }
            },
            getSpan: readSpan,
            onSpanChange(callback) {
              listeners.add(callback);
              return () => listeners.delete(callback);
            },
          };
        },
        destroy() {
          if (destroyed) return;
          destroyed = true;
          try {
            timeline.destroy();
          } catch (error) {
            reportError('[timelineHost] timeline destroy failed', error);
          }
        },
      };

      return handle;
    },
  };
}
