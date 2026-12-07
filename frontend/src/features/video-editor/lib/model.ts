/**
 * Editor document model.
 *
 * The editor timeline document is the single source of truth for editorial
 * state. Playback elements never own edit semantics. All times are integer
 * milliseconds; editing math is time-based, not frame-based.
 */

import type { AssetRef, AssetSegmentRef } from '@/shared/types/ref';

export type PreviewClass = 'compatible-sequence' | 'requires-direct' | 'unknown';

/**
 * Document schema version. 2: clips name their source as a `Ref`.
 * Documents of another version are not loaded — there is no migration.
 */
export const EDITOR_DOCUMENT_VERSION = 2;

export interface EditorDocument {
  version: typeof EDITOR_DOCUMENT_VERSION;
  fps: number;
  canvas: {
    width: number;
    height: number;
  };
  assets: Record<string, MediaAssetRef>;
  tracks: Record<string, Track>;
  clips: Record<string, Clip>;
  overlays: Record<string, OverlayItem>;
  trackOrder: string[];
  durationMs: number;
}

export interface MediaAssetRef {
  id: string;
  kind: 'video' | 'audio' | 'image';
  source: 'remote' | 'local';
  /** Opaque reference resolved through an AssetUrlProvider (e.g. an asset id). */
  urlRef: string;
  displayName?: string;
  /** Intrinsic media duration when known (filled by probing). */
  durationMs?: number;
  probeStatus: 'pending' | 'ready' | 'failed';
  previewClass?: PreviewClass;
}

export interface Track {
  id: string;
  kind: 'video' | 'audio' | 'overlay';
  clipIds: string[];
  locked?: boolean;
  hidden?: boolean;
  muted?: boolean;
}

/** What a clip was cut from: a whole asset, or a segment of one. */
export type ClipSource = AssetRef | AssetSegmentRef;

export interface Clip {
  id: string;
  /**
   * The clip's source. A segment's extent is in the asset's media time — the same
   * timebase as `sourceInMs`/`sourceOutMs` — so it never needs resolving; the media is
   * always the owning asset's (`clipAssetId`).
   */
  source: ClipSource;
  trackId: string;
  /** Timeline placement (editorial time). */
  startMs: number;
  endMs: number;
  /** Source media range consumed by this clip. */
  sourceInMs: number;
  sourceOutMs: number;
  /**
   * Always 1: this editor is trim-and-assemble only, assets are never
   * time-stretched. Kept in the model so the contract stays stable if
   * stretching is ever added.
   */
  playbackRate: number;
  muted?: boolean;
  volume?: number;
}

export interface OverlayItem {
  id: string;
  type: 'text' | 'shape' | 'image' | 'caption';
  startMs: number;
  endMs: number;
  props: Record<string, unknown>;
}

/** Runtime editor state: document plus ephemeral (non-persisted) UI state. */
export interface EditorState {
  doc: EditorDocument;
  playheadMs: number;
  selection: string[];
}

export function createEmptyDocument(
  init?: Partial<Pick<EditorDocument, 'fps' | 'canvas'>>
): EditorDocument {
  return {
    version: EDITOR_DOCUMENT_VERSION,
    fps: init?.fps ?? 30,
    canvas: init?.canvas ?? { width: 1920, height: 1080 },
    assets: {},
    tracks: {},
    clips: {},
    overlays: {},
    trackOrder: [],
    durationMs: 0,
  };
}

/** The asset whose media a clip plays (the `doc.assets` key). */
export function clipAssetId(clip: Pick<Clip, 'source'>): string {
  return clip.source.assetId;
}

export function clipDurationMs(clip: Pick<Clip, 'startMs' | 'endMs'>): number {
  return clip.endMs - clip.startMs;
}

/** Map an editorial timeline instant inside a clip to source media time (1:1, trim-only). */
export function mapTimelineToSource(clip: Clip, timelineMs: number): number {
  const offset = Math.max(0, Math.min(timelineMs - clip.startMs, clipDurationMs(clip)));
  return clip.sourceInMs + offset;
}

/** Recompute document duration from clip and overlay extents. */
export function computeDurationMs(doc: EditorDocument): number {
  let max = 0;
  for (const clip of Object.values(doc.clips)) {
    if (clip.endMs > max) max = clip.endMs;
  }
  for (const overlay of Object.values(doc.overlays)) {
    if (overlay.endMs > max) max = overlay.endMs;
  }
  return max;
}
