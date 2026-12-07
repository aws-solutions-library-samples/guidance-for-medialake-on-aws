/** What a moment card on a live-source asset loads (see `SegmentPreview`). */
import type { TamsLoad } from '@/shared/player';
import { toTamsTimestamp } from '@/features/asset-detail/api/playback';

/** How much of a live-source asset a moment card loads from its in point. */
export const MOMENT_TAMS_SECONDS = 300;

/** The TAMS load for a moment at `startMs` into an asset whose time 0 is `originSeconds`. */
export function momentTamsLoad(originSeconds: number, startMs: number | undefined): TamsLoad {
  const from = originSeconds + (startMs ?? 0) / 1000;
  return { timerange: `[${toTamsTimestamp(from)}_${toTamsTimestamp(from + MOMENT_TAMS_SECONDS)})` };
}
