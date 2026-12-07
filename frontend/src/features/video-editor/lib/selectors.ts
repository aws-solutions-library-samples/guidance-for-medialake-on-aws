import { mapTimelineToSource, type Clip, type EditorDocument, type Track } from './model';

/** Clips of a track ordered by timeline start. */
export function getTrackClips(doc: EditorDocument, trackId: string): Clip[] {
  const track = doc.tracks[trackId];
  if (!track) return [];
  return track.clipIds.map((id) => doc.clips[id]).filter((c): c is Clip => !!c);
}

/** Tracks in display order. */
export function getOrderedTracks(doc: EditorDocument): Track[] {
  return doc.trackOrder.map((id) => doc.tracks[id]).filter((t): t is Track => !!t);
}

/** The first video track in display order, if any. */
export function getFirstVideoTrack(doc: EditorDocument): Track | undefined {
  return getOrderedTracks(doc).find((t) => t.kind === 'video');
}

/**
 * The concatenation point of a track: the largest clip `endMs` on it (0 when
 * empty). Appending a clip here places it immediately after the existing
 * content with no gap and no overlap.
 */
export function getTrackEndMs(doc: EditorDocument, trackId: string): number {
  let end = 0;
  for (const clip of getTrackClips(doc, trackId)) {
    if (clip.endMs > end) end = clip.endMs;
  }
  return end;
}

/** Visible video tracks in display order (topmost first). */
export function getVisibleVideoTracks(doc: EditorDocument): Track[] {
  return getOrderedTracks(doc).filter((t) => t.kind === 'video' && !t.hidden);
}

/** The clip covering a timeline instant on a given track, if any. */
export function getClipAtTime(
  doc: EditorDocument,
  trackId: string,
  timeMs: number
): Clip | undefined {
  return getTrackClips(doc, trackId).find((c) => timeMs >= c.startMs && timeMs < c.endMs);
}

/**
 * The video clip that should be visible at a timeline instant: topmost
 * visible video track wins.
 */
export function getActiveVideoClipAt(doc: EditorDocument, timeMs: number): Clip | undefined {
  for (const track of getVisibleVideoTracks(doc)) {
    const clip = getClipAtTime(doc, track.id, timeMs);
    if (clip) return clip;
  }
  return undefined;
}

/** The next clip boundary strictly after a timeline instant, if any. */
export function getNextEditPointAfter(doc: EditorDocument, timeMs: number): number | undefined {
  let next: number | undefined;
  for (const clip of Object.values(doc.clips)) {
    for (const t of [clip.startMs, clip.endMs]) {
      if (t > timeMs && (next === undefined || t < next)) next = t;
    }
  }
  return next;
}

/** All clip boundaries (used for snapping). */
export function getSnapPoints(doc: EditorDocument, extra: number[] = []): number[] {
  const points = new Set<number>(extra);
  points.add(0);
  points.add(doc.durationMs);
  for (const clip of Object.values(doc.clips)) {
    points.add(clip.startMs);
    points.add(clip.endMs);
  }
  return [...points].sort((a, b) => a - b);
}

/** Snap a time to the nearest snap point within a threshold, else identity. */
export function snapTime(timeMs: number, points: number[], thresholdMs: number): number {
  let best = timeMs;
  let bestDist = thresholdMs + 1;
  for (const p of points) {
    const dist = Math.abs(p - timeMs);
    if (dist < bestDist) {
      best = p;
      bestDist = dist;
    }
  }
  return bestDist <= thresholdMs ? best : timeMs;
}

export interface ResolvedTimelinePosition {
  clip?: Clip;
  /** Source media time inside the clip's asset (only when clip is set). */
  sourceTimeMs?: number;
  /** True when the instant falls in a gap (no active video clip). */
  isGap: boolean;
}

/** Map a timeline instant to the active clip and its source media time. */
export function resolveTimelinePosition(
  doc: EditorDocument,
  timeMs: number
): ResolvedTimelinePosition {
  const clip = getActiveVideoClipAt(doc, timeMs);
  if (!clip) return { isGap: true };
  return { clip, sourceTimeMs: mapTimelineToSource(clip, timeMs), isGap: false };
}

/** Overlays active at a timeline instant. */
export function getActiveOverlaysAt(doc: EditorDocument, timeMs: number) {
  return Object.values(doc.overlays).filter((o) => timeMs >= o.startMs && timeMs < o.endMs);
}
