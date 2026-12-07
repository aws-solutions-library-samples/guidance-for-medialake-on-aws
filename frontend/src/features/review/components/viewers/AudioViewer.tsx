/**
 * AudioViewer — waveform audio viewer.
 *
 * Reuses the asset-detail Omakase audio integration pattern (`useOmakasePlayer`)
 * for playback + click-to-seek on a waveform. Timeline-capable (TIME_RANGE
 * anchors, timecode annotations) but has no 2-D content region — `getContentRect`
 * returns the waveform box so timecode markers can be projected along X.
 */

import { useCallback, useEffect, useImperativeHandle, useMemo, useRef } from 'react';
import { clsx } from 'clsx';
import { Pause, Play } from 'lucide-react';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useOmakasePlayer, usePlayerCurrentTime } from '@/shared/player';
import { toOmakaseFileFormat } from '@/shared/player/fileFormat';
import { fromNormalized, toNormalized } from './geometry';
import type { AssetViewerHandle, AssetViewerProps, ContentRect, ViewerCapabilities } from './types';

const CAPABILITIES: ViewerCapabilities = {
  timeline: true,
  zoomPan: false,
  pages: false,
  frameStepping: false,
  regionDrawing: false,
  textSelection: false,
  anchorKinds: ['TIME_RANGE'],
};

function formatClock(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) seconds = 0;
  const total = Math.floor(seconds);
  const s = String(total % 60).padStart(2, '0');
  const m = Math.floor(total / 60);
  return `${m}:${s}`;
}

export function AudioViewer({ asset, events, handleRef, className }: AssetViewerProps) {
  const { t } = useI18n('review');
  const waveformRef = useRef<HTMLDivElement | null>(null);
  const playerId = useMemo(() => `review-audio-${asset.assetId}`, [asset.assetId]);

  const { containerRef, state, controls, timeStore, isReady, isLoading, error } = useOmakasePlayer({
    url: asset.url,
    autoPlay: false,
    playerId,
    theme: 'chromeless',
    // The resolver's reported container, so the player skips probing the bytes for it.
    fileFormat: toOmakaseFileFormat(asset.format),
    events: {
      onTimeUpdate: (time) => events?.onTimeUpdate?.(Math.round(time * 1000)),
      onReady: () => events?.onReady?.(),
      onError: (e) => logger.warn('[AudioViewer] player error', { error: e }),
    },
  });
  // Ticking currentTime lives in the per-player time store (not PlayerState).
  const currentTime = usePlayerCurrentTime(timeStore);

  const computeContentRect = useCallback((): ContentRect | null => {
    const el = waveformRef.current;
    if (!el) return null;
    const cb = el.getBoundingClientRect();
    return { left: cb.left, top: cb.top, width: cb.width, height: cb.height };
  }, []);

  const latest = useRef({ computeContentRect, controls });
  useEffect(() => {
    latest.current = { computeContentRect, controls };
  }, [computeContentRect, controls]);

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
      getFrameContext: () => null,
    }),
    []
  );

  const progress = state.duration > 0 ? currentTime / state.duration : 0;

  const onWaveformClick = (e: React.MouseEvent) => {
    const el = waveformRef.current;
    if (!el || state.duration <= 0) return;
    const cb = el.getBoundingClientRect();
    const ratio = Math.min(1, Math.max(0, (e.clientX - cb.left) / cb.width));
    controls.seek(ratio * state.duration);
  };

  return (
    <div
      className={clsx('relative flex h-full w-full flex-col justify-center gap-4 p-6', className)}
    >
      {/* Hidden Omakase media host — audio needs no visible video surface. */}
      <div ref={containerRef} id={playerId} className="sr-only" />

      <div className="flex items-center gap-4">
        <Button
          variant="primary"
          size="lg"
          onPress={() => (state.playing ? controls.pause() : controls.play())}
          isDisabled={!isReady}
          aria-label={state.playing ? t('WORKSPACE.VIEWER.PAUSE') : t('WORKSPACE.VIEWER.PLAY')}
        >
          {state.playing ? <Pause size={20} /> : <Play size={20} />}
        </Button>
        <span className="font-mono text-sm tabular-nums text-text-secondary">
          {formatClock(currentTime)} / {formatClock(state.duration)}
        </span>
      </div>

      {/* Simple synthesized waveform track (click-to-seek). */}
      <button
        ref={waveformRef as unknown as React.RefObject<HTMLButtonElement>}
        type="button"
        onClick={onWaveformClick}
        aria-label={t('WORKSPACE.VIEWER.WAVEFORM_SEEK')}
        className="relative flex h-24 w-full items-center gap-[2px] overflow-hidden rounded-md bg-[var(--surface-bg)] px-1"
      >
        {Array.from({ length: 96 }).map((_, i) => {
          // Deterministic pseudo-waveform (no Math.random — stable across renders).
          const h = 20 + Math.abs(Math.sin(i * 0.7) * 60);
          const played = i / 96 <= progress;
          return (
            <span
              key={i}
              className={clsx(
                'flex-1 rounded-sm',
                played ? 'bg-primary' : 'bg-[var(--surface-border)]'
              )}
              style={{ height: `${h}%` }}
            />
          );
        })}
      </button>

      {isLoading && (
        <div className="flex items-center justify-center" role="status">
          <Spinner size="md" />
          <span className="sr-only">{t('WORKSPACE.VIEWER.LOADING')}</span>
        </div>
      )}
      {error && (
        <p className="text-center text-sm text-text-secondary">
          {t('WORKSPACE.VIEWER.LOAD_ERROR')}
        </p>
      )}
    </div>
  );
}

export default AudioViewer;
