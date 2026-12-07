/**
 * Drag-and-drop contract for dragging an asset (today: from the asset bin)
 * onto the video-editor timeline.
 *
 * A custom MIME type is used so the timeline only reacts to our own drags and
 * never to arbitrary files, text or images dropped onto the page. The payload
 * is intentionally tiny (a ref + display name + kind per source): the timeline
 * resolves the playable URL and probes duration itself via the editor runtime,
 * exactly like the asset that opened the editor. A segment ref carries its extent
 * in the asset's media time, so it needs no resolving either.
 *
 * This lives in `@/shared/dnd` (a neutral location) rather than inside the
 * video-editor feature so the asset bin — which is always mounted in the app
 * shell — can produce the payload without importing the editor bundle. Its only
 * dependency is the shared `Ref` model.
 */

import { parseRef, type AssetRef, type AssetSegmentRef, type Ref } from '@/shared/types/ref';

/** DataTransfer type key for a timeline asset drag. */
export const TIMELINE_ASSET_DRAG_MIME = 'application/x-medialake-timeline-asset';

/** Compact asset union carried by the drag (mirrors the bin's BinAssetType kinds). */
export type TimelineAssetDragKind = 'image' | 'video' | 'audio' | 'document' | 'other';

/** One source in a drag: an asset, or a segment of one. */
export interface TimelineAssetDragItem {
  /** What to cut the clip from; the media always resolves through the owning asset. */
  ref: AssetRef | AssetSegmentRef;
  /** Display name shown on the resulting clip; optional. */
  name?: string;
  /**
   * Source kind. Only `video` is droppable today; the kind is carried so the drop
   * target can reject non-video sources with a clear message rather than silently
   * failing to probe them.
   */
  kind: TimelineAssetDragKind;
}

/** A drag carries one or more sources, inserted in the order given. */
export interface TimelineAssetDragPayload {
  items: TimelineAssetDragItem[];
}

/** Serialize a payload for `DataTransfer.setData`. */
export function serializeTimelineAssetDrag(payload: TimelineAssetDragPayload): string {
  return JSON.stringify(payload);
}

function parseKind(raw: unknown): TimelineAssetDragKind {
  return raw === 'video' || raw === 'audio' || raw === 'image' || raw === 'document'
    ? raw
    : 'other';
}

function parseItem(raw: unknown): TimelineAssetDragItem | null {
  if (!raw || typeof raw !== 'object') return null;
  const item = raw as { ref?: unknown; name?: unknown; kind?: unknown };
  let ref: Ref;
  try {
    ref = parseRef(item.ref);
  } catch {
    return null;
  }
  if (ref.kind !== 'asset' && ref.kind !== 'asset_segment') return null;
  return {
    ref,
    name: typeof item.name === 'string' ? item.name : undefined,
    kind: parseKind(item.kind),
  };
}

/**
 * Parse a raw drag string; returns null when it is not a valid payload. Items with an
 * invalid ref are dropped; a payload with none left is invalid.
 */
export function parseTimelineAssetDrag(
  raw: string | null | undefined
): TimelineAssetDragPayload | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as { items?: unknown };
    if (!parsed || !Array.isArray(parsed.items)) return null;
    const items = parsed.items.map(parseItem).filter((i): i is TimelineAssetDragItem => i !== null);
    return items.length > 0 ? { items } : null;
  } catch {
    return null;
  }
}

/**
 * True when a DataTransfer carries a timeline-asset drag. Uses `types` because
 * `getData` returns '' during `dragover` for security — only `drop` exposes the
 * actual data.
 */
export function dragHasTimelineAsset(dataTransfer: DataTransfer | null): boolean {
  if (!dataTransfer) return false;
  return Array.from(dataTransfer.types).includes(TIMELINE_ASSET_DRAG_MIME);
}

/** Read and parse our payload from a DataTransfer on `drop`, if present. */
export function readTimelineAssetDrag(
  dataTransfer: DataTransfer | null
): TimelineAssetDragPayload | null {
  if (!dataTransfer) return null;
  return parseTimelineAssetDrag(dataTransfer.getData(TIMELINE_ASSET_DRAG_MIME));
}
