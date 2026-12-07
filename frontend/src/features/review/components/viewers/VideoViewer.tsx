/**
 * VideoViewer — Omakase-backed video viewer.
 *
 * Reuses the asset-detail Omakase integration (`useOmakasePlayer`) without
 * modifying asset-detail files. Exposes the one {@link AssetViewerHandle}:
 * `seekTo(ms)` drives playback (one-way), `onTimeUpdate` emits the current
 * position upward, `getFrameContext()` reports {frameRate, frameRateMode,
 * dropFrame} for frame-accurate video annotations, and `stepFrame`
 * nudges by one frame. `getContentRect()` returns the letterboxed video pixels.
 */

import { useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useOmakasePlayer, usePlayerCurrentTime } from '@/shared/player';
import { toOmakaseFileFormat } from '@/shared/player/fileFormat';
import { containRect, fromNormalized, toNormalized } from './geometry';
import { createContentRectNotifier } from './contentRectNotifier';
import type {
  AssetViewerHandle,
  AssetViewerProps,
  ContentRect,
  FrameContext,
  ViewerCapabilities,
} from './types';

/** Default frame rate hint (matches asset-detail's fallback for timecode). */
const DEFAULT_FRAME_RATE = 25;

const CAPABILITIES: ViewerCapabilities = {
  timeline: true,
  zoomPan: false,
  pages: false,
  frameStepping: true,
  regionDrawing: true,
  textSelection: false,
  anchorKinds: ['TIME_RANGE'],
};

/** Format seconds as HH:MM:SS:FF using the frame rate (timecode display). */
function formatTimecode(seconds: number, frameRate: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) seconds = 0;
  const total = Math.floor(seconds);
  const ff = Math.floor((seconds - total) * frameRate);
  const s = total % 60;
  const m = Math.floor(total / 60) % 60;
  const h = Math.floor(total / 3600);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(h)}:${pad(m)}:${pad(s)}:${pad(ff)}`;
}

export function VideoViewer({ asset, events, handleRef, className }: AssetViewerProps) {
  const { t } = useI18n('review');
  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const [dims, setDims] = useState<{ w: number; h: number } | null>(null);
  const frameRate = DEFAULT_FRAME_RATE;

  const playerId = useMemo(() => `review-video-${asset.assetId}`, [asset.assetId]);

  const { containerRef, controls, timeStore, isReady, isLoading, error } = useOmakasePlayer({
    url: asset.url,
    autoPlay: false,
    playerId,
    theme: 'default',
    frameRate,
    // The resolver's reported container, so the player skips probing the bytes for it.
    fileFormat: toOmakaseFileFormat(asset.format),
    events: {
      onTimeUpdate: (time) => events?.onTimeUpdate?.(Math.round(time * 1000)),
      onReady: () => events?.onReady?.(),
      onError: (e) => logger.warn('[VideoViewer] player error', { error: e }),
    },
  });
  // Ticking currentTime lives in the per-player time store (not PlayerState) —
  // subscribe here for the timecode display; imperative reads go through
  // `timeStore.getState()`.
  const currentTime = usePlayerCurrentTime(timeStore);

  // Discover the intrinsic video size from the <video> element the player mounts.
  // The read is deferred to the next frame so the state update happens outside
  // the effect body (avoids a synchronous cascading render).
  useEffect(() => {
    if (!isReady) return;
    const raf = requestAnimationFrame(() => {
      const el = containerRef.current?.querySelector('video');
      if (el && el.videoWidth) {
        setDims({ w: el.videoWidth, h: el.videoHeight });
      }
    });
    return () => cancelAnimationFrame(raf);
  }, [isReady, containerRef]);

  const computeContentRect = useCallback((): ContentRect | null => {
    const wrapper = wrapperRef.current;
    if (!wrapper) return null;
    const cb = wrapper.getBoundingClientRect();
    // Fall back to the container box when intrinsic dims are unknown.
    if (!dims) return { left: cb.left, top: cb.top, width: cb.width, height: cb.height };
    const base = containRect(cb.width, cb.height, dims.w, dims.h);
    return {
      left: cb.left + base.left,
      top: cb.top + base.top,
      width: base.width,
      height: base.height,
    };
  }, [dims]);

  // Keep the latest closures/values in a ref so the imperative handle can be
  // STABLE (deps []) — the shell reads the handle at render time, so it must not
  // be recreated every frame. currentTime is read imperatively from the
  // time store (never stale, no per-tick re-render).
  const latest = useRef({
    computeContentRect,
    controls,
    timeStore,
    frameRate,
  });
  useEffect(() => {
    latest.current = { computeContentRect, controls, timeStore, frameRate };
  }, [computeContentRect, controls, timeStore, frameRate]);

  // Discovering the intrinsic size switches the rect from the container box to
  // the letterboxed video — a change no resize/scroll event announces.
  const [rectNotifier] = useState(createContentRectNotifier);
  useEffect(() => {
    rectNotifier.notify();
  }, [computeContentRect, rectNotifier]);

  useImperativeHandle(
    handleRef,
    (): AssetViewerHandle => ({
      capabilities: CAPABILITIES,
      getContentRect: () => latest.current.computeContentRect(),
      toNormalized: (point) => {
        const rect = latest.current.computeContentRect();
        return rect ? toNormalized(rect, point) : { x: 0, y: 0 };
      },
      fromNormalized: (point) => {
        const rect = latest.current.computeContentRect();
        return rect ? fromNormalized(rect, point) : { x: 0, y: 0 };
      },
      seekTo: (positionMs) => latest.current.controls.seek(positionMs / 1000),
      getFrameContext: (): FrameContext => ({
        frameRate: latest.current.frameRate,
        frameRateMode: 'constant',
        dropFrame: false,
      }),
      stepFrame: (direction) =>
        latest.current.controls.seek(
          latest.current.timeStore.getState().currentTime + direction / latest.current.frameRate
        ),
      subscribeContentRect: rectNotifier.subscribe,
    }),
    [rectNotifier]
  );

  return (
    <div className={clsx('relative flex h-full w-full flex-col', className)}>
      <div
        ref={wrapperRef}
        className="relative flex flex-1 items-center justify-center overflow-hidden"
      >
        <div ref={containerRef} id={playerId} className="h-full w-full" />
        {isLoading && (
          <div className="absolute inset-0 flex items-center justify-center" role="status">
            <Spinner size="lg" />
            <span className="sr-only">{t('WORKSPACE.VIEWER.LOADING')}</span>
          </div>
        )}
        {error && (
          <div className="absolute inset-0 flex items-center justify-center p-4 text-center text-sm text-text-secondary">
            {t('WORKSPACE.VIEWER.LOAD_ERROR')}
          </div>
        )}
      </div>
      {/* Timecode + frame stepping. */}
      <div className="flex items-center justify-center gap-2 border-t border-border px-3 py-2">
        <Button
          variant="ghost"
          size="sm"
          onPress={() => controls.seek(timeStore.getState().currentTime - 1 / frameRate)}
          aria-label={t('WORKSPACE.VIEWER.FRAME_BACK')}
        >
          <ChevronLeft size={16} />
        </Button>
        <span className="font-mono text-sm tabular-nums text-text" aria-live="off">
          {formatTimecode(currentTime, frameRate)}
        </span>
        <Button
          variant="ghost"
          size="sm"
          onPress={() => controls.seek(timeStore.getState().currentTime + 1 / frameRate)}
          aria-label={t('WORKSPACE.VIEWER.FRAME_FORWARD')}
        >
          <ChevronRight size={16} />
        </Button>
      </div>
    </div>
  );
}

export default VideoViewer;
