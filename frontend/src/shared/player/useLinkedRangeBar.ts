/**
 * The linked range (a search match, an interview's span, a card's segment) on the theme's
 * own scrubber.
 *
 * Drawn through `useOmakasePlayer`'s `progressBarHost` (`PROGRESS_BAR`), so the marker sits
 * inside Omakase's `<omakase-time-range>`: nothing is laid over the picture or the controls.
 * One hook for every player that shows a range (the asset page, the embedded player, the
 * live player and every card), so they all draw it the same way.
 *
 * WHY THE REGISTRY IS KEYED ON `mediaLoadId`
 * Omakase clears the chroming's marker tracks on every main media load
 * (`clearMarkerTracks()` and `_timeRange.removeAllMarkers()` in `loadMainMedia`), including
 * an in-place reload of the same source: a live hour closing and reloading as complete, or
 * a presigned URL refresh. A registry that outlived the load would still believe its bar
 * exists, and `sync` never recreates a bar it believes exists, so the range would vanish
 * for good. Rebuilding the registry per completed load re-adds the bar and its markers.
 *
 * Kept out of lane selection, budget and visibility, so hiding a lane cannot hide the
 * moment the reader navigated to see. A click on a marker seeks to its part's start in
 * the span's own time (`onSeek`); it names no segment, so it selects nothing.
 *
 * An interview link that opens at the guest's first turn carries `guestJoinsSeconds`;
 * the hook then adds a "guest joins" moment to the same bar, so every player that uses
 * it (asset page, card players, live player) marks where the guest starts.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { logger } from '@/utils/logger';
import { MarkerBarRegistry, type MarkerBarHost } from './MarkerBarRegistry';
import { readMarkerPayload } from './markerBarProjection';
import { useMarkerPalette } from './useMarkerPalette';
import {
  guestJoinsMarker,
  LINKED_RANGE_BAR_ID,
  linkedRangeBarSpec,
  linkedRangeMarkers,
  type SearchMatchSpan,
} from './searchMatchBar';

export interface UseLinkedRangeBarOptions {
  /** `useOmakasePlayer`'s `progressBarHost`; null before a player exists. */
  progressHost: MarkerBarHost | null;
  /** The range to mark, or null for none (the bar is removed). */
  span: SearchMatchSpan | null | undefined;
  /** The bar's and its markers' label (already translated). */
  label: string;
  /**
   * Seconds added to the span to place it in player time. 0 for a file; a TAMS load's
   * time 0 is its first segment, not the asset's start.
   */
  offsetSeconds?: number;
  /** True once the media is loaded and its time mapping is known. */
  enabled: boolean;
  /** `useOmakasePlayer`'s `mediaLoadId`: a new value rebuilds the bar (see the header). */
  mediaLoadId?: number;
  /** Seek, in the span's own time (the unshifted part start). */
  onSeek?: (seconds: number) => void;
  /**
   * The "guest joins" mark's label (already translated). The mark is drawn whenever the
   * span has `guestJoinsSeconds`; without a label it falls back to the range's label.
   */
  guestLabel?: string;
}

export function useLinkedRangeBar({
  progressHost,
  span,
  label,
  offsetSeconds = 0,
  enabled,
  mediaLoadId = 0,
  onSeek,
  guestLabel,
}: UseLinkedRangeBarOptions): void {
  const palette = useMarkerPalette();
  const onSeekRef = useRef(onSeek);
  useEffect(() => {
    // Synced in an effect, never during render: React Compiler forbids a render-phase
    // ref mutation.
    onSeekRef.current = onSeek;
  }, [onSeek]);

  const [registry, setRegistry] = useState<MarkerBarRegistry | null>(null);
  useEffect(() => {
    if (!progressHost || !enabled) return;
    const created = new MarkerBarRegistry({
      host: progressHost,
      onMarkerClick: (data) => {
        const payload = readMarkerPayload(data);
        if (payload) onSeekRef.current?.(payload.startMs / 1000);
      },
      onError: (message, error) =>
        logger.warn(`[useLinkedRangeBar] ${message}`, {
          error: error instanceof Error ? error.message : String(error),
        }),
    });
    setRegistry(created);
    return () => {
      created.dispose();
      setRegistry((current) => (current === created ? null : current));
    };
  }, [progressHost, enabled, mediaLoadId]);

  const specs = useMemo(
    () => (span ? [linkedRangeBarSpec(label, palette)] : []),
    [span, label, palette]
  );
  useEffect(() => {
    if (!registry) return;
    void registry.sync(specs);
  }, [registry, specs]);

  // Separate from the sync because `sync` creates bars ASYNCHRONOUSLY: a push issued here
  // can land before the bar exists, and the registry holds it until it does. Depends on
  // `specs` so a push always follows the sync that a label change triggers.
  // The guest joins mark goes after the range markers, so it draws on top of them; a click
  // on it seeks to the guest's first turn like any other marker on the bar.
  useEffect(() => {
    if (!registry || !span) return;
    const markers = linkedRangeMarkers(span, label, offsetSeconds);
    const guest = guestJoinsMarker(span, guestLabel ?? label, palette, offsetSeconds);
    registry.setMarkers(LINKED_RANGE_BAR_ID, guest ? [...markers, guest] : markers);
  }, [registry, specs, span, label, guestLabel, palette, offsetSeconds]);
}
