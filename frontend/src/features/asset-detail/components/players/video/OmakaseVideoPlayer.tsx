/**
 * OmakaseVideoPlayer Component
 *
 * Video player using the shared Omakase player engine (`@/shared/player`)
 * with full controls including play/pause, seek bar, volume, fullscreen,
 * playback speed, and captions.
 *
 * Supports two modes:
 * - Chromeless: Uses custom VideoPlayerControls component
 * - Omakase/default theme: Uses built-in Omakase controls, including the
 *   chroming's interactive floating time readout (click to timecode-seek)
 *
 * @requirements 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7
 */

import { useMemo, useEffect, useRef, useState, useCallback } from 'react';
import { useMarkerBars } from '../../../hooks/useMarkerBars';
import { MarkerBarMarkerFeeds } from '../../../hooks/MarkerBarMarkerFeeds';
import { clsx } from 'clsx';
import { RefreshCw } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  createPlayerTimeStore,
  useOmakasePlayer,
  type OmakaseTheme,
  type OmakaseThemeConfig,
} from '@/shared/player';
import { toOmakaseFileFormat } from '@/shared/player/fileFormat';
import { resolveAssetFrameRate } from '@/shared/utils/assetFrameRate';
import { useAssetPoster } from '@/shared/media/useAssetPoster';
import { usePlayerSync } from '../../../hooks/usePlayerSync';
import { detailPlayerTimeStore } from '../../../store/detailPlayerTimeStore';
import { usePlaybackSelection } from '../../../store';
import {
  useAssetPlayback,
  useScrubThumbnailUrl,
  useSignedLocationUrl,
} from '../../../api/playback';
import { VideoPlayerControls } from './VideoPlayerControls';
import { selectCaptionLocation } from './captionTrack';
import type { PlayerProps } from '../../../types/player.types';

// Official Omakase Player stylesheet — REQUIRED for the chroming to render.
// It sizes `.omakase-media-theme` (width + aspect-ratio) and styles the media-chrome
// control bar; without it the media-theme collapses to 0×0 and nothing displays.
import '@byomakase/omakase-player/dist/omakase-player.css';
// Local container constraints (keep the player within its panel, never overflow).
import './omakase-player.css';

const MAX_RETRIES = 3;

function readableCaptionLabel(
  language: string,
  locale: string,
  t: (key: string, options?: Record<string, unknown>) => string
): string {
  if (language === 'und') return t('PLAYER.CAPTIONS.LABEL');
  try {
    const displayName = new Intl.DisplayNames([locale], { type: 'language' }).of(language);
    return t('PLAYER.CAPTIONS.TRACK_LABEL', { language: displayName || language });
  } catch {
    return t('PLAYER.CAPTIONS.TRACK_LABEL', { language });
  }
}

/**
 * Default theme configuration. The built-in chroming owns its control bar;
 * we only tune visibility + playback rates here.
 */
const DEFAULT_OMAKASE_THEME_CONFIG: OmakaseThemeConfig = {
  controlBarVisibility: 'enabled',
  playbackRates: [0.25, 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2],
  // The theme's transport row: ±10 s outermost, ±1 frame beside play.
  skipSeconds: 10,
};

export interface OmakaseVideoPlayerProps extends PlayerProps {
  /**
   * Player theme mode:
   * - 'chromeless': Uses custom VideoPlayerControls (default)
   * - 'omakase': Uses built-in Omakase theme with configurable controls
   * - 'default': Uses default Omakase player theme
   */
  theme?: OmakaseTheme;
  /** Theme configuration (only used with 'omakase' or 'default' theme) */
  themeConfig?: OmakaseThemeConfig;
  /** URL for thumbnail preview on scrubber (VTT file) */
  thumbnailUrl?: string;
  /** Watermark text to display on video */
  watermark?: string;
}

/**
 * OmakaseVideoPlayer component for video playback
 */
export function OmakaseVideoPlayer({
  asset,
  matchSpan = null,
  startSeconds,
  events,
  onControlsReady,
  theme = 'default',
  themeConfig,
  thumbnailUrl,
  watermark,
  embedded = false,
}: OmakaseVideoPlayerProps) {
  const { t, currentLanguage } = useI18n(['assets', 'common']);
  // Generate a stable unique ID for the player container
  const playerId = useMemo(() => `omakase-player-${asset.assetId}`, [asset.assetId]);

  // Track if we've already notified about controls being ready
  const controlsNotifiedRef = useRef(false);

  // Retry state
  const [retryCount, setRetryCount] = useState(0);
  const [retryKey, setRetryKey] = useState(0);

  // Sync with store for persistence
  const { getStoredPosition, getStoredVolume, syncState, persistPosition } = usePlayerSync({
    assetId: asset.assetId,
    persistVolume: true,
    // An embedded player opens where its link says, never where the asset page left off.
    persistPosition: !embedded,
  });
  // Embedded: its own time store, so it never moves the asset page's lanes or transcript.
  const [ownTimeStore] = useState(createPlayerTimeStore);

  // Initialize Omakase player - retryKey forces re-initialization on retry
  const playerIdWithRetry = useMemo(() => `${playerId}-retry-${retryKey}`, [playerId, retryKey]);

  // Determine effective theme config
  const effectiveThemeConfig = useMemo(() => {
    if (theme === 'chromeless') return undefined;
    return themeConfig ?? DEFAULT_OMAKASE_THEME_CONFIG;
  }, [theme, themeConfig]);

  // Whether we should show custom controls (only for chromeless theme)
  const showCustomControls = theme === 'chromeless';

  // Frame rate hint for the player's own timecode readout and frame stepping.
  //
  // Omakase computes `HH:MM:SS:FF` from this, so a wrong value produces a
  // perfectly plausible timecode with wrong frames. It used to read
  // `asset.typeMetadata?.frameRate ?? 25` against a `typeMetadata` that
  // `GET /assets/{id}` never returned, so every video displayed 25 fps frame
  // numbers — on 29.97 fps media the frame at 16.636 s reads `:15` where the
  // source says `:18`, and any frame-count readout inherits the error.
  //
  // `resolveAssetFrameRate` reads the rate `transformApiAsset` now derives from
  // the representations' technical maps and returns its RATIONAL form (30000/1001
  // for the 29.97 label). `undefined` means the probe reported no rate: the hint
  // is then omitted rather than guessed, and the player falls back to its own
  // rate-free readout instead of labelling frames that were never counted.
  const frameRate = resolveAssetFrameRate(asset)?.value;

  // The asset-detail read now carries the managed viewing-proxy as `asset.url`
  // (the unsigned `/media/proxy/{key}` path derived server-side, authorized by the
  // tenant media-session cookie). When present, the player streams it directly —
  // no `POST /assets/{id}/resolve` and no `POST /media/sign-url`. The resolver hook
  // is only engaged as a fallback (asset with no pre-derived proxy path); gating it
  // on a falsy id when we already hold a URL means it makes no request.
  const {
    data: resolvedPlayback,
    isLoading: isResolvingUrl,
    isError: isResolveError,
  } = useAssetPlayback(asset.url ? undefined : asset.assetId);
  const playbackUrl = asset.url || resolvedPlayback?.url;

  // The proxy's container, told to the player up front. With it the library skips its
  // format probes (a HEAD and a demuxer read of the media) and, together with `frameRate`,
  // its track-metadata read — the request that, behind a range-stripping proxy, streams
  // the whole file and is never cancelled. `asset.proxyFormat` on the fast path; the
  // resolver's reported format when the proxy path had to be resolved.
  const fileFormat = toOmakaseFileFormat(asset.proxyFormat ?? resolvedPlayback?.format);

  // Resolve the asset's scrub_filmstrip WebVTT for progress-bar hover
  // previews. Absence is normal (resolves to '') — the player just shows no
  // thumbnails. An explicit thumbnailUrl prop takes precedence.
  const { data: scrubThumbnailUrl } = useScrubThumbnailUrl(asset.assetId);

  // A file selected explicitly in Files remains the whole playback source. In
  // particular, selecting a VTT still routes through PlayerContainer's standalone
  // timed-text player rather than attaching it to the canonical video proxy.
  const playbackSelection = usePlaybackSelection(asset.assetId);
  const captionLocation = playbackSelection
    ? undefined
    : selectCaptionLocation(asset.representations);
  const { data: signedCaptionUrl } = useSignedLocationUrl(captionLocation?.uri);
  const caption =
    captionLocation && signedCaptionUrl
      ? {
          url: signedCaptionUrl,
          language: captionLocation.language,
          label: readableCaptionLabel(captionLocation.language, currentLanguage, t),
          default: true as const,
        }
      : undefined;

  // Prefer the configured filmstrip frame; if none exists, Omakase falls back
  // to the playable source's first frame. The catalog poster.jpg is not used
  // here because legacy assets may advertise that path without an object,
  // producing a persistent 403 before the filmstrip resolves.
  const poster = useAssetPoster({
    assetId: asset.assetId,
    seconds: startSeconds ?? matchSpan?.startSeconds,
  });

  // Marker-bar teardown has to run BEFORE the player releases its media, but the
  // host the registry drives comes back FROM the player. This stable wrapper breaks
  // the cycle: the player gets a callback identity it can hold from the start, and
  // the ref behind it is pointed at the real teardown once it exists.
  const releaseMarkerBarsRef = useRef<() => void>(() => {});
  const onMediaWillRelease = useCallback(() => releaseMarkerBarsRef.current(), []);

  const {
    containerRef,
    state,
    controls,
    timeStore,
    isReady,
    isLoading,
    error,
    markerBarHost,
    progressBarHost,
    mediaLoadId,
  } = useOmakasePlayer({
    url: playbackUrl ?? '',
    initialVolume: getStoredVolume(),
    autoPlay: false,
    playerId: playerIdWithRetry,
    theme,
    themeConfig: effectiveThemeConfig,
    // Omakase's own shortcuts drive this player; the asset page leaves the player's
    // keys to them (`useAssetDetailKeyboard`'s `playerOwnsKeys`).
    // Embedded players share a page with others: keys only while this one is in use.
    keyboardShortcuts: embedded ? 'focus' : true,
    watermark,
    // The asset's filmstrip shows the asset's own media. A file loaded from the
    // Files panel (a 9:16 reframed copy, say) is a different picture, so it gets
    // neither the asset's scrub thumbnails nor its poster frame: the poster was a
    // 16:9 frame letterboxed inside the copy's 9:16 box until playback started.
    thumbnailVttUrl: playbackSelection ? undefined : thumbnailUrl || scrubThumbnailUrl || undefined,
    caption,
    frameRate,
    fileFormat,
    poster: playbackSelection ? undefined : poster.url,
    // Detail page components (transcript reader, lanes) follow playback
    // through the shared detail time store.
    timeStore: embedded ? ownTimeStore : detailPlayerTimeStore,
    onMediaWillRelease,
    events: {
      ...events,
      onTimeUpdate: (time) => {
        persistPosition(time);
        events?.onTimeUpdate?.(time);
      },
      onVolumeChange: (volume) => {
        syncState({ volume });
        events?.onVolumeChange?.(volume);
      },
      onPlay: () => {
        syncState({ playing: true });
        events?.onPlay?.();
      },
      onPause: () => {
        syncState({ playing: false });
        events?.onPause?.();
      },
    },
  });

  // Notify parent on every ready TRANSITION, not once per asset.
  //
  // The underlying player re-initializes whenever its media url changes, and a
  // playback url is a presigned CloudFront url: a background refetch of the asset
  // hands back a fresh signature for the same media, which tears the player down
  // and builds a new one. The parent holds the controls object and applies the
  // `?t=` deep-link seek through it, so it has to hear about the replacement —
  // otherwise a moment link opens at 0 whenever the signature happens to refresh
  // after the first seek landed.
  //
  // Resume-from-stored-position stays once per asset (`controlsNotifiedRef`): it is
  // a convenience for reopening an asset, and re-running it on a mid-session url
  // refresh would yank the viewer away from where they actually are.
  // Marker bars: the server's lane projection, mounted on this player's chroming.
  // `isReady` gates it because bars must not be created before the main media and
  // the timeline exist.
  const markerBars = useMarkerBars({
    assetId: asset.assetId,
    host: markerBarHost,
    // The linked range (a search match or an interview's span) sits in the theme's
    // own scrubber, not over the picture.
    progressHost: progressBarHost,
    onSeek: controls.seek,
    enabled: isReady,
    // Omakase clears the scrubber's markers on every load; a presigned URL refresh
    // reloads in place, so the range is rebuilt per load.
    mediaLoadId,
    // The one bar that is not a server lane. Null on every other route into the asset,
    // and the registry prunes the bar when it goes away. Labelled by its kind.
    matchSpan,
    lanes: !embedded,
    // The lanes live in the labelled timeline below the player (AssetDetailPage), not
    // over the picture.
    overlayLanes: false,
  });
  useEffect(() => {
    releaseMarkerBarsRef.current = markerBars.release;
  }, [markerBars.release]);

  // The mounted specs carry only what the registry needs; the feeds need the full
  // bar (namespace + alias identify the rows to fetch).
  const markerBarFeedBars = useMemo(() => {
    const mounted = new Set(markerBars.selection.specs.map((spec) => spec.id));
    return markerBars.bars.filter((bar) => mounted.has(bar.id));
  }, [markerBars.bars, markerBars.selection.specs]);

  const prevIsReadyRef = useRef(false);
  useEffect(() => {
    if (isReady === prevIsReadyRef.current) return;
    prevIsReadyRef.current = isReady;
    if (!isReady) return;

    onControlsReady?.(controls);

    if (controlsNotifiedRef.current) return;
    controlsNotifiedRef.current = true;

    // Publish duration to the feature store (PlayerLanes et al.) and resume
    // from the stored position when far enough from the end to matter.
    // An embedded player has no page store to publish to, and nothing to resume.
    if (embedded) return;
    const duration = timeStore.getState().duration;
    syncState({ duration });
    const storedPosition = getStoredPosition();
    if (storedPosition > 0 && duration > 0 && storedPosition < duration - 5) {
      controls.seek(storedPosition);
    }
  }, [isReady, controls, onControlsReady, getStoredPosition, syncState, timeStore, embedded]);

  // Reset notification flag and retry count when asset changes
  /* eslint-disable react-hooks/set-state-in-effect -- Intentional: resetting state when asset.assetId changes is a valid pattern */
  useEffect(() => {
    controlsNotifiedRef.current = false;
    setRetryCount(0);
    setRetryKey(0);
  }, [asset.assetId]);
  /* eslint-enable react-hooks/set-state-in-effect */

  // Retry handler
  const handleRetry = useCallback(() => {
    setRetryCount((prev) => prev + 1);
    setRetryKey((prev) => prev + 1);
    controlsNotifiedRef.current = false;
  }, []);

  if (error || isResolveError) {
    const canRetry = retryCount < MAX_RETRIES;

    return (
      <div
        className={clsx(
          'flex flex-col items-center justify-center h-full p-8',
          'bg-status-error-bg'
        )}
      >
        <p className="text-status-error-text mb-2">{t('PLAYER.FAILED_TO_LOAD_VIDEO')}</p>
        <p className="text-sm text-text-secondary mb-4">{error ?? ''}</p>

        {canRetry ? (
          <button
            type="button"
            onClick={handleRetry}
            className={clsx(
              'flex items-center gap-2 px-4 py-2 rounded-lg',
              'bg-primary hover:bg-primary/80 text-text-on-primary',
              'transition-colors duration-150',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
            )}
          >
            <RefreshCw className="w-4 h-4" />
            {t('PLAYER.RETRY_ATTEMPTS', { remaining: MAX_RETRIES - retryCount })}
          </button>
        ) : (
          <p className="text-sm text-text-secondary">{t('PLAYER.MAX_RETRIES_REACHED')}</p>
        )}
      </div>
    );
  }

  return (
    <div className="relative w-full h-full flex flex-col overflow-hidden max-h-full rounded-b-xl">
      {/* Video container wrapper - keeps React from managing Omakase's DOM */}
      <div
        className={clsx(
          'flex-1 relative min-h-0 max-h-full overflow-hidden',
          // Only round bottom corners if we're not showing custom controls
          !showCustomControls && 'rounded-b-xl',
          'bg-black'
        )}
      >
        {/* Loading overlay - positioned absolutely so it doesn't interfere with player */}
        {(isResolvingUrl || isLoading) && (
          <div className="absolute inset-0 flex items-center justify-center z-10 pointer-events-none">
            <div className="w-12 h-12 border-4 border-white/20 border-t-white rounded-full animate-spin" />
          </div>
        )}
        {/*
          Omakase Player container - MUST NOT have React children.
          Omakase takes full control of this element's DOM.
          Uses absolute positioning to prevent any overflow issues.

          Time readout: themed chromings show the player's own interactive
          floating time (enabled by the shared engine) — no overlay needed.
        */}
        <div
          id={playerIdWithRetry}
          ref={containerRef}
          className="absolute inset-0 overflow-hidden"
        />
      </div>

      {/*
        Renders nothing. One null child per MOUNTED marker bar, each owning its own
        paginated segment query — hooks cannot be called in a loop whose length
        varies, so the fan-out has to be components. Only mounted bars are fetched:
        a lane can hold thousands of rows and reading them for a bar nobody can see
        is the cost this avoids.
      */}
      <MarkerBarMarkerFeeds
        assetId={asset.assetId}
        bars={markerBarFeedBars}
        registry={markerBars.registry}
      />

      {/* Custom controls - only shown for chromeless theme */}
      {isReady && showCustomControls && (
        <div className="flex-shrink-0">
          <VideoPlayerControls
            state={state}
            timeStore={timeStore}
            onPlayPause={controls.togglePlay}
            onSeek={controls.seek}
            onVolumeChange={controls.setVolume}
            onPlaybackRateChange={controls.setPlaybackRate}
            onFullscreenToggle={controls.toggleFullscreen}
          />
        </div>
      )}
    </div>
  );
}

export default OmakaseVideoPlayer;
