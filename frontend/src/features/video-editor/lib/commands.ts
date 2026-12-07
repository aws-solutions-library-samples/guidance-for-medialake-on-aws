import type {
  Clip,
  EditorDocument,
  MediaAssetRef,
  OverlayItem,
  PreviewClass,
  Track,
} from './model';

/**
 * All mutations flow through semantic commands. React components dispatch
 * commands; they never mutate the document directly.
 */
export type EditorCommand =
  | { type: 'register-asset'; asset: MediaAssetRef }
  | {
      type: 'set-asset-probe';
      assetId: string;
      probeStatus: MediaAssetRef['probeStatus'];
      previewClass?: PreviewClass;
      durationMs?: number;
    }
  | { type: 'add-track'; track: Track; index?: number }
  | { type: 'remove-track'; trackId: string }
  | {
      type: 'set-track-flags';
      trackId: string;
      locked?: boolean;
      hidden?: boolean;
      muted?: boolean;
    }
  | { type: 'insert-clip'; clip: Clip }
  | { type: 'move-clip'; clipId: string; trackId: string; startMs: number }
  | { type: 'trim-start'; clipId: string; startMs: number; sourceInMs: number }
  | { type: 'trim-end'; clipId: string; endMs: number; sourceOutMs: number }
  | { type: 'split-clip'; clipId: string; atMs: number }
  | { type: 'delete-clip'; clipId: string; ripple: boolean }
  | { type: 'add-overlay'; overlay: OverlayItem }
  | { type: 'update-overlay'; overlayId: string; patch: Partial<Omit<OverlayItem, 'id'>> }
  | { type: 'delete-overlay'; overlayId: string }
  | { type: 'set-playhead'; timeMs: number }
  | { type: 'set-selection'; ids: string[] };

/**
 * Every document mutation returns invalidation hints so the preview subsystem
 * can rebuild incrementally instead of reloading the whole session.
 */
export interface CommandResult {
  doc: EditorDocument;
  invalidation: {
    previewFromMs?: number;
    thumbnailClipIds?: string[];
  };
}

export class CommandError extends Error {
  constructor(
    readonly code:
      | 'CLIP_NOT_FOUND'
      | 'TRACK_NOT_FOUND'
      | 'ASSET_NOT_FOUND'
      | 'OVERLAY_NOT_FOUND'
      | 'INVALID_RANGE'
      | 'TRACK_LOCKED'
      | 'CLIP_OVERLAP'
      | 'SPLIT_OUT_OF_RANGE'
      | 'STRETCH_NOT_SUPPORTED'
      | 'SOURCE_OUT_OF_BOUNDS',
    message: string
  ) {
    super(message);
    this.name = 'CommandError';
  }
}
