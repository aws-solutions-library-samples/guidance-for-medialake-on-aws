import { getActiveVideoClipAt } from '../../selectors';
import { clipAssetId } from '../../model';
import type { EditorDocument } from '../../model';
import type { AssetUrlProvider } from '../../url-provider';

export interface PlaybackSegment {
  clipId: string;
  assetId: string;
  assetUrl: string;
  sourceInMs: number;
  sourceOutMs: number;
  timelineStartMs: number;
  timelineEndMs: number;
}

/**
 * MsePlanner: flatten the active video sequence into ordered playback
 * segments. Overlapping tracks resolve to the topmost visible video clip per
 * interval; gaps produce no segment (the engine skips over them).
 */
export async function buildPlaybackSegments(
  doc: EditorDocument,
  urlProvider: AssetUrlProvider
): Promise<PlaybackSegment[]> {
  // Collect every boundary where the active clip could change.
  const points = new Set<number>([0, doc.durationMs]);
  for (const clip of Object.values(doc.clips)) {
    const asset = doc.assets[clipAssetId(clip)];
    if (asset?.kind !== 'video') continue;
    points.add(clip.startMs);
    points.add(clip.endMs);
  }
  const sorted = [...points].sort((a, b) => a - b);

  const segments: PlaybackSegment[] = [];
  for (let i = 0; i < sorted.length - 1; i++) {
    const startMs = sorted[i]!;
    const endMs = sorted[i + 1]!;
    if (endMs <= startMs) continue;
    const clip = getActiveVideoClipAt(doc, startMs);
    if (!clip) continue;

    // Trim-only editing: timeline time maps 1:1 onto source time.
    const sourceInMs = clip.sourceInMs + (startMs - clip.startMs);
    const sourceOutMs = clip.sourceInMs + (endMs - clip.startMs);
    const last = segments[segments.length - 1];
    if (
      last &&
      last.clipId === clip.id &&
      last.timelineEndMs === startMs &&
      Math.abs(last.sourceOutMs - sourceInMs) < 1
    ) {
      // Merge contiguous intervals of the same clip.
      last.timelineEndMs = endMs;
      last.sourceOutMs = sourceOutMs;
    } else {
      segments.push({
        clipId: clip.id,
        assetId: clipAssetId(clip),
        assetUrl: await urlProvider.get(clipAssetId(clip)),
        sourceInMs,
        sourceOutMs,
        timelineStartMs: startMs,
        timelineEndMs: endMs,
      });
    }
  }
  return segments;
}

/** Segments intersecting [fromMs, +inf) — used for incremental rebuilds. */
export function segmentsFrom(segments: PlaybackSegment[], fromMs: number): PlaybackSegment[] {
  return segments.filter((s) => s.timelineEndMs > fromMs);
}
