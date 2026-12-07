import { CommandError, type CommandResult, type EditorCommand } from './commands';
import {
  clipDurationMs,
  computeDurationMs,
  type Clip,
  type EditorDocument,
  type Track,
  clipAssetId,
} from './model';

/** Commands that mutate the document (participate in history). */
export type DocumentCommand = Exclude<
  EditorCommand,
  { type: 'set-playhead' } | { type: 'set-selection' }
>;

export function isDocumentCommand(command: EditorCommand): command is DocumentCommand {
  return command.type !== 'set-playhead' && command.type !== 'set-selection';
}

function requireClip(doc: EditorDocument, clipId: string): Clip {
  const clip = doc.clips[clipId];
  if (!clip) throw new CommandError('CLIP_NOT_FOUND', `Clip not found: ${clipId}`);
  return clip;
}

function requireTrack(doc: EditorDocument, trackId: string): Track {
  const track = doc.tracks[trackId];
  if (!track) throw new CommandError('TRACK_NOT_FOUND', `Track not found: ${trackId}`);
  return track;
}

function assertUnlocked(track: Track): void {
  if (track.locked) throw new CommandError('TRACK_LOCKED', `Track is locked: ${track.id}`);
}

function assertValidClipRange(
  clip: Pick<Clip, 'startMs' | 'endMs' | 'sourceInMs' | 'sourceOutMs' | 'playbackRate'>
): void {
  if (clip.endMs <= clip.startMs)
    throw new CommandError('INVALID_RANGE', 'Clip endMs must be greater than startMs');
  if (clip.sourceOutMs <= clip.sourceInMs)
    throw new CommandError('INVALID_RANGE', 'Clip sourceOutMs must be greater than sourceInMs');
  if (clip.startMs < 0 || clip.sourceInMs < 0)
    throw new CommandError('INVALID_RANGE', 'Clip times must be non-negative');
  // Trim-only editing: assets are never time-stretched. A clip's timeline
  // duration must equal its consumed source duration, at rate 1.
  if (clip.playbackRate !== 1) {
    throw new CommandError(
      'STRETCH_NOT_SUPPORTED',
      'Clips always play at 1x; time-stretching assets is not supported'
    );
  }
  if (clip.endMs - clip.startMs !== clip.sourceOutMs - clip.sourceInMs) {
    throw new CommandError(
      'STRETCH_NOT_SUPPORTED',
      'Clip timeline duration must equal its source duration (trim-only editing)'
    );
  }
}

/**
 * A clip can never consume more media than its asset contains: trimming out
 * past the end of the file (or in before its start) is rejected. Skipped when
 * the asset's duration is unknown (not yet probed) or for still images.
 */
function assertWithinSourceBounds(doc: EditorDocument, clip: Clip): void {
  const asset = doc.assets[clipAssetId(clip)];
  if (!asset || asset.kind === 'image' || asset.durationMs === undefined || asset.durationMs <= 0)
    return;
  if (clip.sourceOutMs > asset.durationMs) {
    throw new CommandError(
      'SOURCE_OUT_OF_BOUNDS',
      `Clip source range ends at ${clip.sourceOutMs}ms but asset ${asset.id} is only ${asset.durationMs}ms long`
    );
  }
}

function assertNoOverlap(
  doc: EditorDocument,
  trackId: string,
  startMs: number,
  endMs: number,
  ignoreClipId?: string
): void {
  const track = requireTrack(doc, trackId);
  for (const otherId of track.clipIds) {
    if (otherId === ignoreClipId) continue;
    const other = doc.clips[otherId];
    if (!other) continue;
    if (startMs < other.endMs && endMs > other.startMs) {
      throw new CommandError('CLIP_OVERLAP', `Clip overlaps ${otherId} on track ${trackId}`);
    }
  }
}

/** Keep a track's clipIds ordered by timeline start. */
function sortTrackClipIds(doc: EditorDocument, clipIds: string[]): string[] {
  return [...clipIds].sort((a, b) => (doc.clips[a]?.startMs ?? 0) - (doc.clips[b]?.startMs ?? 0));
}

function withDuration(doc: EditorDocument): EditorDocument {
  return { ...doc, durationMs: computeDurationMs(doc) };
}

let idCounter = 0;
export function generateId(prefix: string): string {
  idCounter += 1;
  return `${prefix}-${Date.now().toString(36)}-${idCounter.toString(36)}`;
}

/**
 * Execute a document command. Pure: returns a new document, never mutates.
 * Throws CommandError on invalid input.
 */
export function executeCommand(doc: EditorDocument, command: DocumentCommand): CommandResult {
  switch (command.type) {
    case 'register-asset': {
      const next = { ...doc, assets: { ...doc.assets, [command.asset.id]: command.asset } };
      return { doc: next, invalidation: {} };
    }

    case 'set-asset-probe': {
      const asset = doc.assets[command.assetId];
      if (!asset) throw new CommandError('ASSET_NOT_FOUND', `Asset not found: ${command.assetId}`);
      const next = {
        ...doc,
        assets: {
          ...doc.assets,
          [command.assetId]: {
            ...asset,
            probeStatus: command.probeStatus,
            previewClass: command.previewClass ?? asset.previewClass,
            durationMs: command.durationMs ?? asset.durationMs,
          },
        },
      };
      return { doc: next, invalidation: {} };
    }

    case 'add-track': {
      const trackOrder = [...doc.trackOrder];
      const index = command.index ?? trackOrder.length;
      trackOrder.splice(index, 0, command.track.id);
      const next = {
        ...doc,
        tracks: { ...doc.tracks, [command.track.id]: command.track },
        trackOrder,
      };
      return { doc: next, invalidation: {} };
    }

    case 'remove-track': {
      const track = requireTrack(doc, command.trackId);
      const clips = { ...doc.clips };
      let earliest: number | undefined;
      for (const clipId of track.clipIds) {
        const clip = clips[clipId];
        if (clip)
          earliest = earliest === undefined ? clip.startMs : Math.min(earliest, clip.startMs);
        delete clips[clipId];
      }
      const tracks = { ...doc.tracks };
      delete tracks[command.trackId];
      const next = withDuration({
        ...doc,
        tracks,
        clips,
        trackOrder: doc.trackOrder.filter((id) => id !== command.trackId),
      });
      return { doc: next, invalidation: { previewFromMs: earliest ?? 0 } };
    }

    case 'set-track-flags': {
      const track = requireTrack(doc, command.trackId);
      const next = {
        ...doc,
        tracks: {
          ...doc.tracks,
          [command.trackId]: {
            ...track,
            locked: command.locked ?? track.locked,
            hidden: command.hidden ?? track.hidden,
            muted: command.muted ?? track.muted,
          },
        },
      };
      const visualChange = command.hidden !== undefined || command.muted !== undefined;
      return { doc: next, invalidation: visualChange ? { previewFromMs: 0 } : {} };
    }

    case 'insert-clip': {
      const { clip } = command;
      const track = requireTrack(doc, clip.trackId);
      assertUnlocked(track);
      if (!doc.assets[clipAssetId(clip)])
        throw new CommandError('ASSET_NOT_FOUND', `Asset not found: ${clipAssetId(clip)}`);
      assertValidClipRange(clip);
      assertWithinSourceBounds(doc, clip);
      assertNoOverlap(doc, clip.trackId, clip.startMs, clip.endMs);
      const clips = { ...doc.clips, [clip.id]: clip };
      const nextDoc: EditorDocument = { ...doc, clips };
      const tracks = {
        ...doc.tracks,
        [clip.trackId]: {
          ...track,
          clipIds: sortTrackClipIds(nextDoc, [...track.clipIds, clip.id]),
        },
      };
      const next = withDuration({ ...nextDoc, tracks });
      return {
        doc: next,
        invalidation: { previewFromMs: clip.startMs, thumbnailClipIds: [clip.id] },
      };
    }

    case 'move-clip': {
      const clip = requireClip(doc, command.clipId);
      const fromTrack = requireTrack(doc, clip.trackId);
      const toTrack = requireTrack(doc, command.trackId);
      assertUnlocked(fromTrack);
      assertUnlocked(toTrack);
      const duration = clipDurationMs(clip);
      const startMs = Math.max(0, command.startMs);
      const endMs = startMs + duration;
      assertNoOverlap(doc, command.trackId, startMs, endMs, clip.id);
      const moved: Clip = { ...clip, trackId: command.trackId, startMs, endMs };
      const clips = { ...doc.clips, [clip.id]: moved };
      const nextDoc: EditorDocument = { ...doc, clips };
      const tracks = { ...doc.tracks };
      if (fromTrack.id === toTrack.id) {
        tracks[fromTrack.id] = {
          ...fromTrack,
          clipIds: sortTrackClipIds(nextDoc, fromTrack.clipIds),
        };
      } else {
        tracks[fromTrack.id] = {
          ...fromTrack,
          clipIds: fromTrack.clipIds.filter((id) => id !== clip.id),
        };
        tracks[toTrack.id] = {
          ...toTrack,
          clipIds: sortTrackClipIds(nextDoc, [...toTrack.clipIds, clip.id]),
        };
      }
      const next = withDuration({ ...nextDoc, tracks });
      return {
        doc: next,
        invalidation: {
          previewFromMs: Math.min(clip.startMs, startMs),
          thumbnailClipIds: [clip.id],
        },
      };
    }

    case 'trim-start': {
      const clip = requireClip(doc, command.clipId);
      assertUnlocked(requireTrack(doc, clip.trackId));
      const trimmed: Clip = { ...clip, startMs: command.startMs, sourceInMs: command.sourceInMs };
      assertValidClipRange(trimmed);
      assertWithinSourceBounds(doc, trimmed);
      assertNoOverlap(doc, clip.trackId, trimmed.startMs, trimmed.endMs, clip.id);
      const clips = { ...doc.clips, [clip.id]: trimmed };
      const nextDoc: EditorDocument = { ...doc, clips };
      const track = requireTrack(doc, clip.trackId);
      const tracks = {
        ...doc.tracks,
        [track.id]: { ...track, clipIds: sortTrackClipIds(nextDoc, track.clipIds) },
      };
      const next = withDuration({ ...nextDoc, tracks });
      return {
        doc: next,
        invalidation: {
          previewFromMs: Math.min(clip.startMs, trimmed.startMs),
          thumbnailClipIds: [clip.id],
        },
      };
    }

    case 'trim-end': {
      const clip = requireClip(doc, command.clipId);
      assertUnlocked(requireTrack(doc, clip.trackId));
      const trimmed: Clip = { ...clip, endMs: command.endMs, sourceOutMs: command.sourceOutMs };
      assertValidClipRange(trimmed);
      assertWithinSourceBounds(doc, trimmed);
      assertNoOverlap(doc, clip.trackId, trimmed.startMs, trimmed.endMs, clip.id);
      const next = withDuration({ ...doc, clips: { ...doc.clips, [clip.id]: trimmed } });
      return {
        doc: next,
        invalidation: { previewFromMs: clip.startMs, thumbnailClipIds: [clip.id] },
      };
    }

    case 'split-clip': {
      const clip = requireClip(doc, command.clipId);
      const track = requireTrack(doc, clip.trackId);
      assertUnlocked(track);
      if (command.atMs <= clip.startMs || command.atMs >= clip.endMs) {
        throw new CommandError(
          'SPLIT_OUT_OF_RANGE',
          `Split point ${command.atMs} outside clip range`
        );
      }
      const sourceAt = clip.sourceInMs + (command.atMs - clip.startMs);
      const left: Clip = { ...clip, endMs: command.atMs, sourceOutMs: sourceAt };
      const right: Clip = {
        ...clip,
        id: generateId('clip'),
        startMs: command.atMs,
        sourceInMs: sourceAt,
      };
      const clips = { ...doc.clips, [left.id]: left, [right.id]: right };
      const nextDoc: EditorDocument = { ...doc, clips };
      const tracks = {
        ...doc.tracks,
        [track.id]: { ...track, clipIds: sortTrackClipIds(nextDoc, [...track.clipIds, right.id]) },
      };
      const next = withDuration({ ...nextDoc, tracks });
      return {
        doc: next,
        invalidation: { previewFromMs: clip.startMs, thumbnailClipIds: [left.id, right.id] },
      };
    }

    case 'delete-clip': {
      const clip = requireClip(doc, command.clipId);
      const track = requireTrack(doc, clip.trackId);
      assertUnlocked(track);
      const clips = { ...doc.clips };
      delete clips[command.clipId];
      const removedLength = clipDurationMs(clip);
      if (command.ripple) {
        for (const otherId of track.clipIds) {
          const other = clips[otherId];
          if (other && other.startMs >= clip.endMs) {
            clips[otherId] = {
              ...other,
              startMs: other.startMs - removedLength,
              endMs: other.endMs - removedLength,
            };
          }
        }
      }
      const nextDoc: EditorDocument = { ...doc, clips };
      const tracks = {
        ...doc.tracks,
        [track.id]: {
          ...track,
          clipIds: sortTrackClipIds(
            nextDoc,
            track.clipIds.filter((id) => id !== command.clipId)
          ),
        },
      };
      const next = withDuration({ ...nextDoc, tracks });
      return { doc: next, invalidation: { previewFromMs: clip.startMs } };
    }

    case 'add-overlay': {
      if (command.overlay.endMs <= command.overlay.startMs) {
        throw new CommandError('INVALID_RANGE', 'Overlay endMs must be greater than startMs');
      }
      const next = withDuration({
        ...doc,
        overlays: { ...doc.overlays, [command.overlay.id]: command.overlay },
      });
      return { doc: next, invalidation: { previewFromMs: command.overlay.startMs } };
    }

    case 'update-overlay': {
      const overlay = doc.overlays[command.overlayId];
      if (!overlay)
        throw new CommandError('OVERLAY_NOT_FOUND', `Overlay not found: ${command.overlayId}`);
      const updated = { ...overlay, ...command.patch, id: overlay.id };
      if (updated.endMs <= updated.startMs)
        throw new CommandError('INVALID_RANGE', 'Overlay endMs must be greater than startMs');
      const next = withDuration({ ...doc, overlays: { ...doc.overlays, [overlay.id]: updated } });
      return {
        doc: next,
        invalidation: { previewFromMs: Math.min(overlay.startMs, updated.startMs) },
      };
    }

    case 'delete-overlay': {
      const overlay = doc.overlays[command.overlayId];
      if (!overlay)
        throw new CommandError('OVERLAY_NOT_FOUND', `Overlay not found: ${command.overlayId}`);
      const overlays = { ...doc.overlays };
      delete overlays[command.overlayId];
      const next = withDuration({ ...doc, overlays });
      return { doc: next, invalidation: { previewFromMs: overlay.startMs } };
    }
  }
}
