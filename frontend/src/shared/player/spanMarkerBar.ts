/**
 * A player's own playback span as a marker bar: one spanning marker from the in point to
 * the out point (or to the end of the file), so the viewer sees which slice of the media
 * this surface is about. Same shape as the search-match bar (`searchMatchBar`), driven
 * through the same `MarkerBarRegistry`.
 */

import type { MarkerArgs } from '@byomakase/omakase-player';
import { resolveMarkerColor } from '@/config/marker-colors';
import type { MarkerTokenPalette } from '@/config/marker-tokens';
import type { MarkerBarSpec } from './MarkerBarRegistry';
import { TEMPORAL_SPAN } from './omakaseTemporal';
import type { PlaybackSpan } from './playbackSpan';

export const SPAN_BAR_ID = 'client:playback-span';

export function spanMarkerBarSpec(label: string, palette: MarkerTokenPalette): MarkerBarSpec {
  return {
    id: SPAN_BAR_ID,
    label,
    // A slice the page chose, not a pipeline lane: `scenes` reads as "a section of the
    // programme" and stays distinct from the search-match `annotations` colour.
    color: resolveMarkerColor({ colorToken: 'scenes' }, palette),
    visible: true,
  };
}

/**
 * The span's single marker. `duration` closes a span that runs to the end of the file;
 * without it (media not loaded yet) there is no end to draw and the result is `null`.
 */
export function spanMarker(
  span: PlaybackSpan,
  label: string,
  duration: number | null
): MarkerArgs | null {
  const end = span.end ?? (duration !== null && duration > span.start ? duration : null);
  if (end === null) return null;
  return {
    temporal: {
      type: TEMPORAL_SPAN,
      // Strings with three decimals: the library's timebase is seconds and it takes
      // formatted values (see `searchMatchMarker`).
      start: span.start.toFixed(3),
      end: end.toFixed(3),
    },
    data: {
      segmentId: SPAN_BAR_ID,
      barId: SPAN_BAR_ID,
      startMs: Math.round(span.start * 1000),
    },
    label,
  };
}
