/**
 * EditorTimeline: reads from the editor selectors and dispatches semantic
 * commands. Drags render a local ghost and commit a single command on
 * release, so history stays clean and preview rebuilds happen on drag end.
 *
 * Coordinate discipline: header cells, ruler zero and the playhead share one
 * origin (Tailwind preflight is border-box, keeping widths literal).
 */

import { clipAssetId } from '../lib/model';
import {
  useEffect,
  useMemo,
  useState,
  useRef,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import { clsx } from 'clsx';
import { Minus, Plus } from 'lucide-react';
import { useI18n } from '@/i18n';
import { toast } from '@/shared/components/ui/primitives';
import { dragHasTimelineAsset, readTimelineAssetDrag } from '@/shared/dnd';
import {
  clipDurationMs,
  getOrderedTracks,
  getSnapPoints,
  getTrackClips,
  planClipThumbnails,
  snapTime,
  type Clip,
  type EditorDocument,
  type Thumbnail,
  type Track,
} from '../lib';
import { useEditorRuntime, useEditorState } from '../hooks/EditorRuntimeContext';
import { planFilmstripTiles, useAssetFilmstrip } from '../hooks/useAssetFilmstrip';
import { formatTimecode } from './format';
import { describeExtent } from '@/features/asset-bin/utils/toBinItem';

const TRACK_HEIGHT = 56;
const HEADER_WIDTH = 112;
const RULER_HEIGHT = 24;
const SNAP_THRESHOLD_PX = 8;
/** Minimum clip length a trim can leave behind. */
const MIN_CLIP_MS = 50;
/**
 * Zoom bounds (px per ms). Wide on purpose: fully zoomed in one source second
 * spans 2000px (room for several repeated thumbnail tiles), fully zoomed out a
 * ten-minute timeline fits in ~600px.
 */
const MIN_PX_PER_MS = 0.001;
const MAX_PX_PER_MS = 2;

interface DragState {
  kind: 'move' | 'trim-start' | 'trim-end';
  clipId: string;
  originClientX: number;
  originClientY: number;
  clip: Clip;
  deltaMs: number;
  targetTrackId: string;
}

/**
 * Trim limits for a clip: a trim can never consume media outside the source
 * file. Earliest possible start pulls sourceIn to 0; latest possible end
 * pushes sourceOut to the asset's duration (unbounded while unprobed).
 */
function getTrimBounds(doc: EditorDocument, clip: Clip): { minStartMs: number; maxEndMs: number } {
  const asset = doc.assets[clipAssetId(clip)];
  const minStartMs = Math.max(0, clip.startMs - clip.sourceInMs);
  const maxEndMs =
    asset && asset.kind !== 'image' && asset.durationMs !== undefined && asset.durationMs > 0
      ? clip.endMs + (asset.durationMs - clip.sourceOutMs)
      : Number.POSITIVE_INFINITY;
  return { minStartMs, maxEndMs };
}

export function EditorTimeline() {
  const runtime = useEditorRuntime();
  const { doc, playheadMs, selection } = useEditorState();
  const [pxPerMs, setPxPerMs] = useState(0.05);
  const [drag, setDrag] = useState<DragState | null>(null);
  const [dropActive, setDropActive] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const { t } = useI18n(['assets']);

  const tracks = getOrderedTracks(doc);
  const contentWidth = Math.max((doc.durationMs + 5_000) * pxPerMs, 600);
  const snapPoints = useMemo(() => getSnapPoints(doc, [playheadMs]), [doc, playheadMs]);
  const snapThresholdMs = SNAP_THRESHOLD_PX / pxPerMs;

  const commitDrag = (d: DragState) => {
    try {
      if (d.kind === 'move') {
        const startMs = snapTime(
          Math.max(0, d.clip.startMs + d.deltaMs),
          snapPoints,
          snapThresholdMs
        );
        if (startMs !== d.clip.startMs || d.targetTrackId !== d.clip.trackId) {
          runtime.store.dispatch({
            type: 'move-clip',
            clipId: d.clipId,
            trackId: d.targetTrackId,
            startMs,
          });
        }
      } else if (d.kind === 'trim-start') {
        const { minStartMs } = getTrimBounds(doc, d.clip);
        const maxStart = d.clip.endMs - MIN_CLIP_MS;
        const startMs = Math.max(
          Math.min(snapTime(d.clip.startMs + d.deltaMs, snapPoints, snapThresholdMs), maxStart),
          minStartMs
        );
        const sourceInMs = d.clip.sourceInMs + (startMs - d.clip.startMs);
        runtime.store.dispatch({ type: 'trim-start', clipId: d.clipId, startMs, sourceInMs });
      } else {
        const { maxEndMs } = getTrimBounds(doc, d.clip);
        const minEnd = d.clip.startMs + MIN_CLIP_MS;
        const endMs = Math.min(
          Math.max(snapTime(d.clip.endMs + d.deltaMs, snapPoints, snapThresholdMs), minEnd),
          maxEndMs
        );
        const sourceOutMs = d.clip.sourceOutMs + (endMs - d.clip.endMs);
        runtime.store.dispatch({ type: 'trim-end', clipId: d.clipId, endMs, sourceOutMs });
      }
    } catch {
      // Invalid drop (overlap/locked track): drop the gesture, keep the doc.
      runtime.diagnostics.warning('EDIT_REJECTED', 'Edit rejected (overlap or locked track)');
    }
  };

  const onClipPointerDown = (e: ReactPointerEvent, clip: Clip, kind: DragState['kind']) => {
    e.stopPropagation();
    e.preventDefault();
    (e.target as Element).setPointerCapture(e.pointerId);
    const additive = e.shiftKey;
    const selected = selection.includes(clip.id);
    if (!selected) {
      runtime.store.dispatch({
        type: 'set-selection',
        ids: additive ? [...selection, clip.id] : [clip.id],
      });
    }
    setDrag({
      kind,
      clipId: clip.id,
      originClientX: e.clientX,
      originClientY: e.clientY,
      clip,
      deltaMs: 0,
      targetTrackId: clip.trackId,
    });
  };

  const onPointerMove = (e: ReactPointerEvent) => {
    if (!drag) return;
    const deltaMs = (e.clientX - drag.originClientX) / pxPerMs;
    let targetTrackId = drag.targetTrackId;
    if (drag.kind === 'move') {
      const trackDelta = Math.round((e.clientY - drag.originClientY) / TRACK_HEIGHT);
      const fromIndex = tracks.findIndex((tr) => tr.id === drag.clip.trackId);
      const toIndex = Math.max(0, Math.min(tracks.length - 1, fromIndex + trackDelta));
      const candidate = tracks[toIndex];
      if (candidate && candidate.kind === tracks[fromIndex]?.kind && !candidate.locked)
        targetTrackId = candidate.id;
    }
    setDrag({ ...drag, deltaMs, targetTrackId });
  };

  const onPointerUp = () => {
    if (!drag) return;
    if (Math.abs(drag.deltaMs) > 1 || drag.targetTrackId !== drag.clip.trackId) commitDrag(drag);
    setDrag(null);
  };

  const scrubTo = (clientX: number) => {
    const scroller = scrollRef.current;
    if (!scroller) return;
    const rect = scroller.getBoundingClientRect();
    const x = clientX - rect.left + scroller.scrollLeft - HEADER_WIDTH;
    runtime.seek(Math.max(0, x / pxPerMs));
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    // Clip deletion is handled globally by useEditorKeyboardShortcuts (so it
    // works regardless of focus); the timeline only owns its local zoom, bound
    // here to the same +/- controls as the toolbar buttons.
    if (e.key === '=' || e.key === '+') {
      e.preventDefault();
      setPxPerMs((z) => Math.min(z * 1.5, MAX_PX_PER_MS));
    } else if (e.key === '-' || e.key === '_') {
      e.preventDefault();
      setPxPerMs((z) => Math.max(z / 1.5, MIN_PX_PER_MS));
    }
  };

  // --- Drag-and-drop from the asset bin -------------------------------------
  // A video dragged from the bin is appended as a new clip, concatenated after
  // the timeline's existing content. Only our custom-typed drags are accepted.
  const onDragOver = (e: React.DragEvent) => {
    if (!dragHasTimelineAsset(e.dataTransfer)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
    if (!dropActive) setDropActive(true);
  };

  const onDragLeave = (e: React.DragEvent) => {
    // Ignore leaves that only move to a descendant of the timeline.
    if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
    setDropActive(false);
  };

  const onDrop = (e: React.DragEvent) => {
    if (!dragHasTimelineAsset(e.dataTransfer)) return;
    e.preventDefault();
    setDropActive(false);
    const payload = readTimelineAssetDrag(e.dataTransfer);
    if (!payload) return;
    const videos = payload.items.filter((item) => item.kind === 'video');
    if (videos.length < payload.items.length) toast.error(t('EDITOR.DROP_VIDEO_ONLY'));
    if (videos.length === 0) return;
    const nameOf = (item: (typeof videos)[number]) => item.name ?? item.ref.assetId;
    // Sources insert in drag (bin) order, each after the last.
    void runtime
      .insertFromRefs(videos.map((item) => ({ ref: item.ref, displayName: item.name })))
      .then((clipIds) => {
        clipIds.forEach((clipId, i) => {
          const name = nameOf(videos[i]!);
          const item = videos[i]!;
          if (clipId)
            toast.success(
              item.ref.kind === 'asset_segment'
                ? t('EDITOR.SEGMENT_ADDED', { extent: describeExtent(item.ref.extent), name })
                : t('EDITOR.ASSET_ADDED', { name })
            );
          else toast.error(t('EDITOR.ASSET_ADD_FAILED', { name }));
        });
      })
      .catch(() =>
        toast.error(t('EDITOR.ASSET_ADD_FAILED', { name: videos.map(nameOf).join(', ') }))
      );
  };

  return (
    <div
      className={clsx(
        'relative flex h-full min-h-0 flex-col overflow-hidden',
        'rounded-xl bg-surface border border-border',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
        dropActive && 'ring-2 ring-primary'
      )}
      tabIndex={0}
      onKeyDown={onKeyDown}
      onDragEnter={onDragOver}
      onDragOver={onDragOver}
      onDragLeave={onDragLeave}
      onDrop={onDrop}
      role="region"
      aria-label={t('EDITOR.TIMELINE')}
      data-onboarding="editor-timeline"
    >
      {/* Toolbar */}
      <div className="flex flex-shrink-0 items-center gap-2 border-b border-border px-3 py-1">
        <span className="text-xs text-text-secondary">{t('EDITOR.TIMELINE')}</span>
        <div className="flex-1" />
        <button
          type="button"
          className="rounded p-1 text-text-secondary hover:bg-surface hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          onClick={() => setPxPerMs((z) => Math.max(z / 1.5, MIN_PX_PER_MS))}
          aria-label={t('EDITOR.ZOOM_OUT')}
          title={t('EDITOR.ZOOM_OUT')}
        >
          <Minus className="h-3.5 w-3.5" />
        </button>
        <span className="min-w-[52px] text-center text-xs text-text-secondary tabular-nums">
          {t('EDITOR.ZOOM_VALUE', { value: Math.round(pxPerMs * 1000) })}
        </span>
        <button
          type="button"
          className="rounded p-1 text-text-secondary hover:bg-surface hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          onClick={() => setPxPerMs((z) => Math.min(z * 1.5, MAX_PX_PER_MS))}
          aria-label={t('EDITOR.ZOOM_IN')}
          data-onboarding="editor-zoom-in"
          title={t('EDITOR.ZOOM_IN')}
        >
          <Plus className="h-3.5 w-3.5" />
        </button>
      </div>

      {/* Scrollable lane area */}
      <div
        ref={scrollRef}
        className="min-h-0 flex-1 overflow-auto"
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
      >
        <div className="relative min-w-full" style={{ width: HEADER_WIDTH + contentWidth }}>
          {/* Ruler */}
          <div
            className="sticky top-0 z-30 flex border-b border-border bg-surface"
            style={{ height: RULER_HEIGHT }}
            onPointerDown={(e) => scrubTo(e.clientX)}
          >
            <div className="flex-shrink-0 border-r border-border" style={{ width: HEADER_WIDTH }} />
            <TimelineRuler pxPerMs={pxPerMs} widthPx={contentWidth} />
          </div>

          {/* Tracks */}
          {tracks.map((track) => (
            <TimelineTrackRow
              key={track.id}
              track={track}
              pxPerMs={pxPerMs}
              contentWidth={contentWidth}
              drag={drag}
              snapPoints={snapPoints}
              snapThresholdMs={snapThresholdMs}
              onClipPointerDown={onClipPointerDown}
            />
          ))}
          {tracks.length === 0 && (
            <div className="p-4 text-xs text-text-secondary">{t('EDITOR.EMPTY')}</div>
          )}

          {/* Playhead */}
          <div
            className="pointer-events-none absolute bottom-0 top-0 z-20 w-px bg-primary"
            style={{ left: HEADER_WIDTH + playheadMs * pxPerMs }}
          />
        </div>
      </div>

      {/* Drop hint overlay — shown while dragging a bin video over the timeline */}
      {dropActive && (
        <div className="pointer-events-none absolute inset-0 z-40 flex items-center justify-center bg-primary/10">
          <span className="rounded-lg border border-primary bg-surface px-3 py-1.5 text-sm text-text shadow-lg">
            {t('EDITOR.DROP_HINT')}
          </span>
        </div>
      )}
    </div>
  );
}

function TimelineRuler({ pxPerMs, widthPx }: { pxPerMs: number; widthPx: number }) {
  const targetSpacingPx = 80;
  const steps = [100, 250, 500, 1000, 2000, 5000, 10_000, 30_000, 60_000];
  const stepMs = steps.find((s) => s * pxPerMs >= targetSpacingPx) ?? 60_000;
  const count = Math.ceil(widthPx / (stepMs * pxPerMs)) + 1;
  return (
    <div className="relative flex-1 cursor-ew-resize">
      {Array.from({ length: count }, (_, i) => (
        <span
          key={i}
          className="absolute h-full border-l border-border pl-1 text-[10px] text-text-secondary tabular-nums"
          style={{ left: i * stepMs * pxPerMs }}
        >
          {formatTimecode(i * stepMs)}
        </span>
      ))}
    </div>
  );
}

interface TimelineTrackRowProps {
  track: Track;
  pxPerMs: number;
  contentWidth: number;
  drag: DragState | null;
  snapPoints: number[];
  snapThresholdMs: number;
  onClipPointerDown: (e: ReactPointerEvent, clip: Clip, kind: DragState['kind']) => void;
}

function TimelineTrackRow({
  track,
  pxPerMs,
  contentWidth,
  drag,
  snapPoints,
  snapThresholdMs,
  onClipPointerDown,
}: TimelineTrackRowProps) {
  const { doc, selection } = useEditorState();
  const { t } = useI18n(['assets']);
  const clips = getTrackClips(doc, track.id);

  const kindLabel =
    track.kind === 'video'
      ? t('EDITOR.TRACK_VIDEO')
      : track.kind === 'audio'
        ? t('EDITOR.TRACK_AUDIO')
        : t('EDITOR.TRACK_OVERLAY');

  return (
    <div className="flex border-b border-border" style={{ height: TRACK_HEIGHT }}>
      <div
        className="sticky left-0 z-10 flex-shrink-0 border-r border-border bg-surface px-2 py-1"
        style={{ width: HEADER_WIDTH }}
      >
        <span className="text-xs text-text-secondary">{kindLabel}</span>
      </div>
      <div className="relative" style={{ width: contentWidth }}>
        {clips.map((clip) => (
          <TimelineClip
            key={clip.id}
            clip={clip}
            pxPerMs={pxPerMs}
            selected={selection.includes(clip.id)}
            drag={drag?.clipId === clip.id ? drag : null}
            snapPoints={snapPoints}
            snapThresholdMs={snapThresholdMs}
            onPointerDown={onClipPointerDown}
          />
        ))}
      </div>
    </div>
  );
}

interface TimelineClipProps {
  clip: Clip;
  pxPerMs: number;
  selected: boolean;
  drag: DragState | null;
  snapPoints: number[];
  snapThresholdMs: number;
  onPointerDown: (e: ReactPointerEvent, clip: Clip, kind: DragState['kind']) => void;
}

function TimelineClip({
  clip,
  pxPerMs,
  selected,
  drag,
  snapPoints,
  snapThresholdMs,
  onPointerDown,
}: TimelineClipProps) {
  const runtime = useEditorRuntime();
  const { doc } = useEditorState();
  const { t } = useI18n(['assets']);
  const asset = doc.assets[clipAssetId(clip)];
  const [thumbs, setThumbs] = useState<Thumbnail[]>([]);

  // Ghost geometry while dragging, clamped to the source media bounds so the
  // handle visibly stops where the file ends — a clip can never be stretched
  // beyond the media it references.
  let startMs = clip.startMs;
  let endMs = clip.endMs;
  if (drag) {
    if (drag.kind === 'move') {
      startMs = snapTime(Math.max(0, clip.startMs + drag.deltaMs), snapPoints, snapThresholdMs);
      endMs = startMs + clipDurationMs(clip);
    } else if (drag.kind === 'trim-start') {
      const { minStartMs } = getTrimBounds(doc, clip);
      startMs = Math.max(
        Math.min(
          snapTime(clip.startMs + drag.deltaMs, snapPoints, snapThresholdMs),
          clip.endMs - MIN_CLIP_MS
        ),
        minStartMs
      );
    } else {
      const { maxEndMs } = getTrimBounds(doc, clip);
      endMs = Math.min(
        Math.max(
          snapTime(clip.endMs + drag.deltaMs, snapPoints, snapThresholdMs),
          clip.startMs + MIN_CLIP_MS
        ),
        maxEndMs
      );
    }
  }
  const widthPx = (endMs - startMs) * pxPerMs;
  const baseWidthPx = clipDurationMs(clip) * pxPerMs;
  const probeReady = asset?.kind === 'video' && asset.probeStatus === 'ready';

  // Resolve the asset's pre-extracted filmstrip only once it is a probed video —
  // an unprobed/non-video clip has nothing to thumbnail, so we skip the resolve.
  const { filmstrip, aspect, noFilmstrip } = useAssetFilmstrip(
    probeReady ? clipAssetId(clip) : undefined
  );

  // Preferred path: tiles anchored to the filmstrip's 1-second cadence, sized so
  // each frame is FULLY visible at the track's fixed height. Zoomed in, a second
  // wider than one frame repeats that frame (CSS repeat-x); zoomed out, tiles
  // sample every Nth second. Re-planned on zoom; stable during a drag (the
  // committed geometry only changes on release).
  const tiles = useMemo(
    () =>
      filmstrip
        ? planFilmstripTiles({
            filmstrip,
            sourceInMs: clip.sourceInMs,
            sourceOutMs: clip.sourceOutMs,
            clipWidthPx: baseWidthPx,
            tileHeightPx: TRACK_HEIGHT - 8,
            aspect,
          })
        : undefined,
    [filmstrip, aspect, clip.sourceInMs, clip.sourceOutMs, baseWidthPx]
  );

  // Fallback capture times — evenly spaced across the clip's consumed source
  // range. Memoised on the source range + tile basis (not the ghost geometry)
  // so a drag never churns the strip.
  const basisPx = Math.min(Math.max(baseWidthPx, 96), 960);
  const times = useMemo(
    () => planClipThumbnails(clip, 96, basisPx),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on the consumed source range + basis, not the identity-unstable clip object
    [clip.sourceInMs, clip.sourceOutMs, basisPx]
  );

  // Fallback only — capture thumbnails from the media element when the asset has
  // no filmstrip (e.g. never pipeline-transcoded). Lazy and best-effort;
  // failures never block editing.
  useEffect(() => {
    if (!probeReady || !noFilmstrip) return;
    let cancelled = false;
    void Promise.all(
      times.map((time) =>
        runtime.thumbnails.request({
          assetId: clipAssetId(clip),
          sourceTimeMs: time,
          width: 96,
          height: 54,
        })
      )
    ).then((results) => {
      if (!cancelled) setThumbs(results.filter((thumb): thumb is Thumbnail => !!thumb));
    });
    return () => {
      cancelled = true;
    };
  }, [runtime, clipAssetId(clip), times, probeReady, noFilmstrip]);

  // Fallback frames: generated data URLs, used only when no filmstrip exists.
  const fallbackUrls = thumbs.map((thumb) => thumb.dataUrl);

  return (
    <div
      className={clsx(
        'absolute bottom-1 top-1 flex cursor-grab items-end overflow-hidden rounded border',
        selected ? 'border-primary bg-primary/20' : 'border-border bg-primary/10',
        drag && 'z-10 opacity-85'
      )}
      style={{ left: startMs * pxPerMs, width: Math.max(widthPx, 4) }}
      onPointerDown={(e) => onPointerDown(e, clip, 'move')}
    >
      {tiles && tiles.length > 0 ? (
        // Filmstrip strip: each tile is positioned by timeline geometry and
        // painted with the frame at its natural aspect, full track height —
        // `repeat-x` fills a wider-than-frame span with copies of the same
        // frame, so zooming in past one slot repeats the second's thumbnail.
        <div className="pointer-events-none absolute inset-0 overflow-hidden">
          {tiles.map((tile, i) => (
            <div
              key={i}
              className="absolute inset-y-0 opacity-60"
              style={{
                left: tile.leftPx,
                width: tile.widthPx,
                backgroundImage: `url("${tile.url}")`,
                backgroundSize: 'auto 100%',
                backgroundRepeat: 'repeat-x',
              }}
            />
          ))}
        </div>
      ) : (
        fallbackUrls.length > 0 && (
          <div className="pointer-events-none absolute inset-0 flex">
            {fallbackUrls.map((src, i) => (
              <img
                key={i}
                src={src}
                alt=""
                className="h-full min-w-0 flex-1 object-cover opacity-60"
              />
            ))}
          </div>
        )
      )}
      <span className="relative truncate px-1.5 pb-0.5 text-[10px] text-text">
        {asset?.displayName ?? clipAssetId(clip)}
      </span>
      {/* Trim handles. No resize cursor: clip length is bounded by the source
          media, so an ew-resize affordance would over-promise. */}
      <div
        className="absolute bottom-0 left-0 top-0 w-2 cursor-default bg-text/20"
        onPointerDown={(e) => onPointerDown(e, clip, 'trim-start')}
        title={t('EDITOR.TRIM_START')}
      />
      <div
        className="absolute bottom-0 right-0 top-0 w-2 cursor-default bg-text/20"
        onPointerDown={(e) => onPointerDown(e, clip, 'trim-end')}
        title={t('EDITOR.TRIM_END')}
      />
    </div>
  );
}
