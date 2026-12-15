/**
 * `FeatureMediaPlayer` — the feature-size entity header's own player.
 *
 * A view whose header sets `mediaSize: "feature"` (Interview, Scene, any custom view)
 * gives its primary asset half the header. There the pooled card preview (muted, armed on
 * hover, released on scroll-away) is replaced by a real player built on the same
 * foundation as asset detail, so an Omakase upgrade or a player setting reaches it too:
 *
 * - `useOmakasePlayer` with the DEFAULT theme for video and the AUDIO theme (live
 *   waveform) for audio;
 * - the shared standalone control bar (`shared/player/controlBar/PlayerControlBar`) below
 *   the picture, with Omakase's own keyboard shortcuts; the in-player bar shows only in
 *   fullscreen;
 * - the entity's own span on the asset (its primary-asset edge's `startTime`/`endTime`)
 *   as a marker bar on that control bar, through `MarkerBarRegistry`;
 * - the span rule (`shared/player/playbackSpan`): cued to the start when it loads,
 *   stopping at the end when playback began inside the span, never stopping playback the
 *   viewer started elsewhere.
 *
 * It loads with the page, unmuted and paused, and is never recycled: scrolling away
 * leaves it mounted, so scrolling back and pressing play resumes where it was.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import {
  DEFAULT_PLAYBACK_RATES,
  useOmakasePlayer,
  usePlayerDuration,
  type ControlBarHandle,
  type OmakaseThemeConfig,
} from '@/shared/player';
import { toOmakaseFileFormat } from '@/shared/player/fileFormat';
import { MarkerBarRegistry, type MarkerBarHost } from '@/shared/player/MarkerBarRegistry';
import { createMirroredMarkerBarHost } from '@/shared/player/mirroredMarkerBarHost';
import { readMarkerPayload } from '@/shared/player/markerBarProjection';
import {
  createSpanGuard,
  playbackSpan,
  type SpanAction,
  type SpanGuard,
} from '@/shared/player/playbackSpan';
import { SPAN_BAR_ID, spanMarker, spanMarkerBarSpec } from '@/shared/player/spanMarkerBar';
import { useMarkerPalette } from '@/shared/player/useMarkerPalette';
import { PlayerControlBar } from '@/shared/player/controlBar/PlayerControlBar';
import { resolveAssetFrameRate } from '@/shared/utils/assetFrameRate';
import { useAsset } from '@/features/asset-detail/api/queries';
import { useAssetPlayback, useScrubThumbnailUrl } from '@/features/asset-detail/api/playback';
import type { EntityCardArt } from '../model/entityCard';

// The player's stylesheet: required for the chroming to render at all.
import '@byomakase/omakase-player/dist/omakase-player.css';

/** Video: the in-player bar only in fullscreen, with the same transport row there. */
const VIDEO_THEME: OmakaseThemeConfig = {
  controlBarVisibility: 'fullscreen-only',
  skipSeconds: 10,
  playbackRates: DEFAULT_PLAYBACK_RATES,
};

/** Audio: the waveform, with its own bar off; the standalone bar below is the controls. */
const AUDIO_THEME: OmakaseThemeConfig = {
  controlBarVisibility: 'disabled',
  audioPlayerSize: 'full',
  audioFloatingControls: [],
  playbackRates: DEFAULT_PLAYBACK_RATES,
};

export interface FeatureMediaPlayerProps {
  /** Playable art: `video` or `audio`, with the primary asset id and the span. */
  art: EntityCardArt & { kind: 'video' | 'audio'; assetId: string };
  /** The entity's name: the span bar's label. */
  title: string;
  /** The cued frame, shown until the video first plays. */
  posterUrl: string | null;
  /** Renders the frame the player sits in (the header's KeyArt), given the player. */
  renderFrame: (player: React.ReactNode) => React.ReactNode;
  className?: string;
}

export function FeatureMediaPlayer({
  art,
  title,
  posterUrl,
  renderFrame,
  className,
}: FeatureMediaPlayerProps) {
  const { t } = useI18n(['entities']);
  const video = art.kind === 'video';
  const assetId = art.assetId;
  const playerId = `entity-feature-player-${assetId}`;
  const palette = useMarkerPalette();

  const { data: asset } = useAsset(assetId);
  const { data: playback, isError: playbackFailed } = useAssetPlayback(assetId, undefined, {
    tams: true,
  });
  // A live-source asset resolves to its TAMS source, played as TAMS over what its
  // descriptor names; anything else is a file.
  const source = playback?.source;
  const { data: scrubThumbnailUrl } = useScrubThumbnailUrl(video ? assetId : undefined);
  const frameRate = video && asset ? resolveAssetFrameRate(asset)?.value : undefined;

  const assetSpan = useMemo(
    () => playbackSpan(art.cueSeconds, art.cueEndSeconds),
    [art.cueSeconds, art.cueEndSeconds]
  );

  // The guard is fed from the player's events, which are read through refs inside the
  // hook; `controls` is captured the same way so an event can act on the player.
  const controlsRef = useRef<{ seek: (t: number) => void; pause: () => void } | null>(null);
  const playingRef = useRef(false);
  const apply = useCallback((action: SpanAction) => {
    const controls = controlsRef.current;
    if (!controls) return;
    if (action.pause) controls.pause();
    if (action.seek !== undefined) controls.seek(action.seek);
  }, []);
  const registryRef = useRef<MarkerBarRegistry | null>(null);
  // The span guard is built after the player reports its media start (TAMS), so the
  // events read the current one through a ref.
  const guardRef = useRef<SpanGuard | null>(null);

  const {
    containerRef,
    controls,
    timeStore,
    isReady,
    error,
    markerBarHost,
    controlBarHost,
    tamsMediaStartTime,
  } = useOmakasePlayer({
    url: playback?.url ?? '',
    fileFormat: source ? undefined : toOmakaseFileFormat(playback?.format),
    tams: source?.load,
    frameRate: source ? undefined : frameRate,
    playerId,
    theme: video ? 'default' : 'audio',
    themeConfig: video ? VIDEO_THEME : AUDIO_THEME,
    thumbnailVttUrl: video ? scrubThumbnailUrl || undefined : undefined,
    poster: video ? (posterUrl ?? undefined) : undefined,
    autoPlay: false,
    // The control bar's readout is the timecode; a second one over the picture only
    // covers it.
    floatingTime: false,
    // Marker bars go before the media is released (see `useMarkerBars.release`).
    onMediaWillRelease: () => {
      registryRef.current?.dispose();
      registryRef.current = null;
    },
    events: {
      onPlay: () => {
        playingRef.current = true;
        if (guardRef.current) apply(guardRef.current.onPlay(timeStore.getState().currentTime));
      },
      onPause: () => {
        playingRef.current = false;
      },
      onEnded: () => {
        playingRef.current = false;
      },
      onTimeUpdate: (time) => {
        if (guardRef.current && playingRef.current) apply(guardRef.current.onProgress(time));
      },
      onSeek: (time) => {
        if (guardRef.current) apply(guardRef.current.onSeeked(time, playingRef.current));
      },
    },
  });

  // Asset time -> player time: 0 for a file; for a TAMS load the flow time of the asset's
  // time 0 less the load's media start, `null` until the load reports it (or for good when
  // there is no origin). The span and its cue wait for it.
  const offset: number | null = source
    ? source.originSeconds != null && tamsMediaStartTime != null
      ? source.originSeconds - tamsMediaStartTime
      : null
    : 0;
  const span = useMemo(
    () =>
      assetSpan && offset !== null
        ? {
            start: assetSpan.start + offset,
            end: assetSpan.end === null ? null : assetSpan.end + offset,
          }
        : null,
    [assetSpan, offset]
  );
  const guard = useMemo(() => (span ? createSpanGuard(span) : null), [span]);

  useEffect(() => {
    guardRef.current = guard;
  }, [guard]);
  useEffect(() => {
    controlsRef.current = controls;
  }, [controls]);

  // Cue to the in point once per asset. Not on every ready: a refreshed playback
  // signature re-readies the same media, and re-cueing then would throw away where the
  // viewer paused.
  const cuedRef = useRef<string | null>(null);
  useEffect(() => {
    if (!isReady || !guard || cuedRef.current === assetId) return;
    cuedRef.current = assetId;
    apply(guard.onReady(timeStore.getState().currentTime));
  }, [isReady, guard, assetId, apply, timeStore]);

  // The span bar: on the control bar, and mirrored onto the chroming for fullscreen.
  const [controlBar, setControlBar] = useState<ControlBarHandle | null>(null);
  const host: MarkerBarHost | null = useMemo(() => {
    if (!controlBar) return null;
    if (!video || !markerBarHost) return controlBar.markerBarHost;
    return createMirroredMarkerBarHost(controlBar.markerBarHost, markerBarHost, (message, err) =>
      logger.warn(`[FeatureMediaPlayer] ${message}`, {
        error: err instanceof Error ? err.message : String(err),
      })
    );
  }, [controlBar, markerBarHost, video]);

  const duration = usePlayerDuration(timeStore);
  const label = t('VIEW_RENDERER.FEATURE_PLAYER_SPAN', { name: title });
  useEffect(() => {
    if (!host || !isReady || !span) return;
    const registry = new MarkerBarRegistry({
      host,
      // Clicking the span goes to its start.
      onMarkerClick: (data) => {
        const payload = readMarkerPayload(data);
        if (payload) controlsRef.current?.seek(payload.startMs / 1000);
      },
      onError: (message, err) =>
        logger.warn(`[FeatureMediaPlayer] ${message}`, {
          error: err instanceof Error ? err.message : String(err),
        }),
    });
    registryRef.current = registry;
    void registry.sync([spanMarkerBarSpec(label, palette)]);
    return () => {
      registry.dispose();
      if (registryRef.current === registry) registryRef.current = null;
    };
  }, [host, isReady, span, label, palette]);
  useEffect(() => {
    const registry = registryRef.current;
    if (!registry || !span) return;
    const marker = spanMarker(span, label, duration > 0 ? duration : null);
    registry.setMarkers(SPAN_BAR_ID, marker ? [marker] : []);
  }, [host, isReady, span, label, duration]);

  // A resolve that succeeded but named nothing playable is a failure, not a blank player.
  const noPlayableUrl = playback !== undefined && !playback.url;
  const failed = Boolean(error) || playbackFailed || noPlayableUrl;

  return (
    <div
      className={clsx('flex flex-col gap-1.5', className)}
      data-testid="entity-feature-player"
      data-media={art.kind}
    >
      {renderFrame(
        failed ? (
          <div
            className="flex size-full items-center justify-center bg-surface p-4 text-center text-sm text-text-secondary"
            role="alert"
            data-testid="entity-feature-player-error"
          >
            {video
              ? t('VIEW_RENDERER.FEATURE_PLAYER_VIDEO_FAILED')
              : t('VIEW_RENDERER.FEATURE_PLAYER_AUDIO_FAILED')}
          </div>
        ) : (
          <div
            id={playerId}
            ref={containerRef}
            className="size-full bg-black"
            data-testid="entity-feature-player-surface"
          />
        )
      )}
      {failed ? null : (
        <PlayerControlBar
          host={controlBarHost}
          playerId={playerId}
          playbackRates={DEFAULT_PLAYBACK_RATES}
          media={art.kind}
          onControlBar={setControlBar}
        />
      )}
    </div>
  );
}

export default FeatureMediaPlayer;
