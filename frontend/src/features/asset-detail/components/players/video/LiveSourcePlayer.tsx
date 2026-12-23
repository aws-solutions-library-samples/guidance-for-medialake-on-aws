/**
 * LiveSourcePlayer — plays a live-source asset as TAMS, straight from its store.
 *
 * A live-source asset has no file. Its resolve answers `data.playback = {kind: "tams",
 * url, live, timerange | windowSeconds}`: `url` is the asset's source on the media
 * Lambda's per-asset TAMS read surface, and the load is a sliding live hour for a
 * growing source, start-over for an hour still on air, and the range on demand once
 * complete. Omakase reads the flows and segments itself and plays the store's segments
 * (presigned) directly. This player:
 *
 * - re-reads the asset every 15 s while it is not complete, and shows where its media
 *   stands (Live / Stalled / Complete); each time its head has moved, the segment plane
 *   (transcript and other lanes) is re-read too, so results published window by window
 *   appear as the source grows;
 * - resolves the descriptor per phase, so the moment the asset turns complete (or new
 *   media reopens it) it re-resolves and reloads in place;
 * - authorizes the read-surface requests with the viewer's token and ONLY those — the
 *   segments are the store's presigned URLs (see `apiAuthentication`);
 * - leaves the live edge to Omakase: on a live load its control bar shows its own
 *   LIVE button (which also seeks to the live edge and greys out behind it), so this
 *   player's badge steps aside while the source is live and the player is up, and
 *   comes back for Stalled, which Omakase cannot tell.
 *
 * - keeps the viewer inside what the store still holds: once the store has deleted the
 *   media before `availableFrom`, a bar under the player shades that part of the loaded
 *   range (with a hint on hover), and a seek or playback before it is moved to it.
 *
 * Nothing sits over the picture or the control bar while media plays. The liveness
 * badge, the shaded range and the "Available from …" line are one footer row BELOW the
 * player box: portalled into the asset-detail `VideoStage`'s footer row (which takes its
 * height off the stage, so the box keeps the picture's shape), or rendered in flow under
 * the box elsewhere. Inside the box, the strip took ~30 px off a mount whose Omakase theme
 * is sized from its width, and covered the bottom control bar (play, scrub, volume,
 * fullscreen, LIVE). The only things left in the box are non-interactive
 * (`pointer-events-none`) states with no playback under them: the start-up spinner,
 * gone once the player is ready, and the "nothing to play" message, shown only when
 * there is no media to load.
 *
 * - shows hover-scrub thumbnails from the hour's `still/filmstrip` when it has one (the
 *   live-source filmstrip pipeline captures it window by window into Media Lake's
 *   managed S3, as the default video pipeline does for a file). Its cues are seconds
 *   from the timeline's start while the player's time 0 is where the load began, so a
 *   load that began elsewhere gets a shifted copy of the track (see
 *   `useLiveScrubTrack`); new windows' cues appear as the head moves.
 *
 * - speaks hour time to the page: the TAMS load's time 0 is its first segment, which
 *   can start a fraction of a second (up to a segment) before the hour's `start`. The
 *   controls handed to `onControlsReady` take hour seconds (a `?t=` deep link, a
 *   transcript or lane click) and add the offset, as `SegmentPreview` does, and the
 *   page's time store is fed hour time, so the lanes and the transcript follow the
 *   picture.
 *
 * - draws a linked range (a search match, or an interview's span and parts) in the
 *   theme's own scrubber, through the same `PROGRESS_BAR` marker bar as a file's player.
 *
 * - says when the picture was recorded: for a timeline on a real clock (`epoch_utc`,
 *   `epoch_tai`) the footer row reads "Recorded 2026-12-14T17:09:07-05:00", ISO 8601 in
 *   the user's zone with its offset, following the playhead (see `wallClock.ts`). The
 *   control bar keeps asset time; the timeline under the player reads time of day.
 *
 * It deliberately leaves out what assumes a fixed-length file: no stored-position
 * resume, no frame-rate hint (frame-accurate timecode), no lane marker bars over a
 * timeline that is still growing.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { whenMediaSessionReady } from '@/shared/api/mediaSession';
import {
  createPlayerTimeStore,
  useOmakasePlayer,
  usePlayerCurrentTime,
  type PlayerTimeStore,
  type OmakaseThemeConfig,
  type PlayerControls,
} from '@/shared/player';
import { preconnectSegmentOrigin, watchSegmentOrigin } from '@/shared/player/segmentPreconnect';
import { LivenessBadge } from '@/shared/components/live/LivenessBadge';
import { formatIsoWithOffset, wallOriginMs } from '@/shared/utils/wallClock';
import { useAsset } from '../../../api/queries';
import { assetDetailKeys } from '../../../api/keys';
import { useScrubThumbnailUrl, useSourcePlayback } from '../../../api/playback';
import { invalidateSegmentPlane } from '../../../api/segments';
import { useMarkerBars } from '../../../hooks/useMarkerBars';
import { detailPlayerTimeStore } from '../../../store/detailPlayerTimeStore';
import {
  availableFromSeconds,
  isMediaMissingBeforeStart,
  liveSourceRefetchInterval,
  minPlayerSeconds,
  nsToEpochMs,
  shiftThumbnailVtt,
  sourcePlaybackPhase,
  THUMBNAIL_OFFSET_TOLERANCE_SECONDS,
  thumbnailOffsetSeconds,
} from '../../../utils/liveSource';
import type { PlayerProps } from '../../../types/player.types';
import { usePlayerFooterSlot } from './playerFooterSlot';

import '@byomakase/omakase-player/dist/omakase-player.css';
import './omakase-player.css';

/** A playhead this far before the store's first media is moved to it (seconds). */
const CLAMP_TOLERANCE_SECONDS = 0.25;

const THEME_CONFIG: OmakaseThemeConfig = {
  controlBarVisibility: 'enabled',
  playbackRates: [0.5, 0.75, 1, 1.25, 1.5, 2],
  // The wall clock beside the player tells the time of day; the readout counts into the asset.
  timeDisplay: 'elapsed',
};

const SCRUB_FILMSTRIP = 'still/filmstrip';

/** Read a filmstrip VTT from the managed media plane, as the poster lookup does. */
async function fetchFilmstripVtt(url: string, signal: AbortSignal): Promise<string> {
  // Bounded: resolves anyway if no media-session mint is coming.
  await whenMediaSessionReady();
  // The managed `/media/thumb` plane under the tenant's media-session cookie, not the API.
  const response = await fetch(url, { credentials: 'include', signal });
  if (!response.ok) throw new Error(`filmstrip read failed (${response.status})`);
  return response.text();
}

/**
 * Player → hour time, to the millisecond. The subtraction leaves a float residue
 * (300.249 − 0.249 = 299.99999…) and every readout floors to the second, so a part link
 * to 05:00 would otherwise read 4:59.
 */
function toHourSeconds(playerSeconds: number, offsetSeconds: number): number {
  return Math.round((playerSeconds - offsetSeconds) * 1000) / 1000;
}

/**
 * The scrub track for the player: the hour's filmstrip VTT as stored when the load
 * began at the timeline's start, a `blob:` copy shifted into player time when it began
 * elsewhere, and nothing until the load has started or when the hour has no filmstrip
 * (most hours before the filmstrip pipeline is installed).
 */
function useLiveScrubTrack(assetId: string, offsetSeconds: number | null): string | undefined {
  const { data: vttUrl } = useScrubThumbnailUrl(assetId);
  const shift =
    vttUrl &&
    offsetSeconds !== null &&
    Math.abs(offsetSeconds) >= THUMBNAIL_OFFSET_TOLERANCE_SECONDS
      ? offsetSeconds
      : null;
  // Under the filmstrip resolve's key, so invalidating the resolve re-reads this too.
  const { data: shifted } = useQuery({
    queryKey: [...assetDetailKeys.playback(assetId, SCRUB_FILMSTRIP), 'shifted', vttUrl, shift],
    queryFn: async ({ signal }) =>
      shiftThumbnailVtt(
        await fetchFilmstripVtt(vttUrl as string, signal),
        vttUrl as string,
        shift as number
      ),
    enabled: shift !== null,
    staleTime: Infinity,
    retry: 1,
  });
  // The blob is created and revoked by the effect, so a stale or revoked URL is never
  // handed to the player: the URL counts only while it was made from the current text.
  const [track, setTrack] = useState<{ text: string; url: string } | null>(null);
  useEffect(() => {
    if (!shifted) return;
    const url = URL.createObjectURL(new Blob([shifted], { type: 'text/vtt' }));
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the blob URL is an external resource this effect creates and revokes
    setTrack({ text: shifted, url });
    return () => URL.revokeObjectURL(url);
  }, [shifted]);
  if (!vttUrl || offsetSeconds === null) return undefined;
  if (shift === null) return vttUrl;
  return track !== null && track.text === shifted ? track.url : undefined;
}

/**
 * "Recorded <ISO with the local offset>" for the frame under the playhead. A leaf, as it
 * re-renders on every time tick.
 */
function RecordedAt({
  store,
  originMs,
  offsetSeconds,
}: {
  store: PlayerTimeStore;
  originMs: number;
  offsetSeconds: number;
}) {
  const { t } = useI18n(['assets']);
  const playerSeconds = usePlayerCurrentTime(store);
  const hourSeconds = Math.max(0, toHourSeconds(playerSeconds, offsetSeconds));
  const iso = formatIsoWithOffset(originMs + Math.floor(hourSeconds) * 1000);
  return (
    <p
      className="ml-auto font-mono text-[11px] text-text-secondary"
      data-testid="live-source-recorded-at"
    >
      {t('LIVE_SOURCE.RECORDED_AT', { time: iso })}
    </p>
  );
}

export function LiveSourcePlayer({
  asset,
  events,
  onControlsReady,
  autoPlay = false,
  matchSpan = null,
  embedded = false,
}: PlayerProps) {
  const { t } = useI18n(['assets', 'common']);
  const footerSlot = usePlayerFooterSlot();

  // The same cache entry the page reads, re-read while the source can still change:
  // every 60 s while live (a window lands about once a minute), every 5 minutes while
  // stalled, never once complete. The fallback until the page is pushed the change.
  const { data: polled } = useAsset(asset.assetId, {
    refetchInterval: (query) =>
      liveSourceRefetchInterval(query.state.data?.mediaTimeline?.liveness),
  });
  const timeline = polled?.mediaTimeline ?? asset.mediaTimeline ?? null;
  const liveness = timeline?.liveness ?? 'live';
  // The UTC instant of hour time 0, when the timeline is on a real clock.
  const wallOrigin = wallOriginMs(timeline);
  const phase = sourcePlaybackPhase(liveness);

  // New media means new analysis may have landed on the lanes: a window's transcript is
  // published a minute or so behind the head, and its frames join the filmstrip. Keyed on the head, not on the poll, so a
  // stalled source re-reads nothing; at most once per fallback poll. Replaced by the
  // `segment.range` frame's bounded range fetch when the realtime surfaces land
  const queryClient = useQueryClient();
  const head = timeline?.head ?? null;
  const seenHead = useRef<string | null>(head);
  useEffect(() => {
    if (head === null || head === seenHead.current) return;
    seenHead.current = head;
    void invalidateSegmentPlane(queryClient, asset.assetId);
    void queryClient.invalidateQueries({
      queryKey: assetDetailKeys.playback(asset.assetId, SCRUB_FILMSTRIP),
    });
  }, [head, queryClient, asset.assetId]);

  // Warm a connection to the store's segment host (recorded by an earlier visit), and
  // record it from this load's first segment read for the next one.
  useEffect(() => {
    preconnectSegmentOrigin(asset.connectorId);
    return watchSegmentOrigin(asset.connectorId);
  }, [asset.connectorId]);

  // Per phase: turning complete (or reopening) is a new resolve, and the descriptor in
  // hand keeps playing until it answers (see useSourcePlayback).
  const {
    data: playback,
    isLoading: isResolving,
    isError: isResolveError,
  } = useSourcePlayback(asset.assetId, phase);
  const playerId = useMemo(() => `omakase-live-${asset.assetId}`, [asset.assetId]);

  // Where the store's media begins, in the player's own time (media time 0 is wherever
  // the load began). A seek or playback before it is moved to it: the store answers
  // nothing earlier, so the player would otherwise sit on a gap.
  const minTimeRef = useRef(0);
  const seekRef = useRef<((time: number) => void) | null>(null);
  // Hour seconds minus player seconds' origin (see the header comment); 0 until known.
  const offsetRef = useRef(0);
  const clampedEvents = useMemo(() => {
    const clamp = (time: number) => {
      const min = minTimeRef.current;
      if (min > 0 && time < min - CLAMP_TOLERANCE_SECONDS) seekRef.current?.(min);
    };
    // The page hears hour time, like every seek it issues.
    return {
      ...events,
      onSeek: (time: number) => {
        clamp(time);
        events?.onSeek?.(toHourSeconds(time, offsetRef.current));
      },
      onTimeUpdate: (time: number) => {
        clamp(time);
        events?.onTimeUpdate?.(toHourSeconds(time, offsetRef.current));
      },
    };
  }, [events]);

  // The player's own time store stays in player time (the clamp reads it); the page's
  // store is mirrored from it in hour time below. Embedded players mirror nothing.
  const [playerTimeStore] = useState(createPlayerTimeStore);

  // The load's start is known only once Omakase has loaded, so the track follows it: it
  // applies live, without re-initialising the player.
  const [loadStartSeconds, setLoadStartSeconds] = useState<number | null>(null);
  const thumbnailVttUrl = useLiveScrubTrack(
    asset.assetId,
    thumbnailOffsetSeconds(loadStartSeconds, timeline?.start)
  );

  // Marker-bar teardown runs before the player releases its media; the host comes from
  // the player, so the player gets a stable wrapper (as in OmakaseVideoPlayer).
  const releaseMarkerBarsRef = useRef<() => void>(() => {});
  const onMediaWillRelease = useCallback(() => releaseMarkerBarsRef.current(), []);

  const {
    containerRef,
    controls,
    isReady,
    isLoading,
    error,
    state,
    tamsMediaStartTime,
    progressBarHost,
    mediaLoadId,
  } = useOmakasePlayer({
    url: playback?.url ?? '',
    tams: playback?.load,
    playerId,
    theme: 'default',
    themeConfig: THEME_CONFIG,
    autoPlay,
    events: clampedEvents,
    thumbnailVttUrl,
    timeStore: playerTimeStore,
    // The page leaves the player's keys to it (`playerOwnsKeys` for a video); embedded
    // players bind them only while in use.
    keyboardShortcuts: embedded ? 'focus' : true,
    onMediaWillRelease,
  });
  if (loadStartSeconds !== tamsMediaStartTime) setLoadStartSeconds(tamsMediaStartTime);

  // Hour time = player time − offset. `thumbnailOffsetSeconds` is media start minus
  // timeline start, so the offset is its negation (+0.249 s for a load whose first
  // segment began 0.249 s before the hour).
  const offset = -(thumbnailOffsetSeconds(tamsMediaStartTime, timeline?.start) ?? 0);
  useEffect(() => {
    offsetRef.current = offset;
  }, [offset]);

  // Mirror the player's time into the page's store in hour time, so the lanes, the
  // transcript and the Segments tab follow the picture.
  useEffect(() => {
    if (embedded) return;
    const push = () => {
      const { currentTime, duration } = playerTimeStore.getState();
      const page = detailPlayerTimeStore.getState();
      page.setCurrentTime(Math.max(0, toHourSeconds(currentTime, offsetRef.current)));
      page.setDuration(duration);
    };
    push();
    const unsubscribe = playerTimeStore.subscribe(push);
    return () => {
      unsubscribe();
      detailPlayerTimeStore.getState().reset();
    };
  }, [embedded, playerTimeStore, offset]);

  // The controls the page drives speak hour time; the clamp keeps the raw seek.
  const hourControls = useMemo<PlayerControls>(
    () => ({
      ...controls,
      seek: (hourSeconds: number) => controls.seek(Math.max(0, hourSeconds + offsetRef.current)),
    }),
    [controls]
  );

  const minTime = minPlayerSeconds(availableFromSeconds(timeline), tamsMediaStartTime);
  useEffect(() => {
    minTimeRef.current = minTime;
    seekRef.current = isReady ? controls.seek : null;
  }, [minTime, isReady, controls.seek]);
  const { duration } = state;
  const availableFromMs = nsToEpochMs(timeline?.availableFrom);
  const availableFromLabel =
    availableFromMs != null ? new Date(availableFromMs).toLocaleString() : null;
  const shadedPercent =
    minTime > 0 && Number.isFinite(duration) && duration > 0
      ? Math.min(100, (minTime / duration) * 100)
      : 0;

  // The linked range in the theme's scrubber, shifted into player time. No lanes: the
  // labelled timeline below the player draws those.
  const markerBars = useMarkerBars({
    assetId: asset.assetId,
    host: null,
    progressHost: progressBarHost,
    onSeek: hourControls.seek,
    enabled: isReady && tamsMediaStartTime !== null,
    matchSpan,
    overlayLanes: false,
    lanes: false,
    rangeOffsetSeconds: offset,
    // A live hour closing reloads in place, and Omakase clears the scrubber's markers on
    // every load, so the range is rebuilt per load.
    mediaLoadId,
  });
  useEffect(() => {
    releaseMarkerBarsRef.current = markerBars.release;
  }, [markerBars.release]);

  const prevReadyRef = useRef(false);
  useEffect(() => {
    if (isReady === prevReadyRef.current) return;
    prevReadyRef.current = isReady;
    if (isReady) onControlsReady?.(hourControls);
  }, [isReady, hourControls, onControlsReady]);

  // On a live load Omakase draws its own LIVE button in the control bar; a second
  // LIVE badge over the picture would only repeat it.
  const omakaseShowsLive = phase === 'live' && isReady && liveness === 'live';
  const nothingToPlay = !isResolving && !isResolveError && playback === null;

  if (error || isResolveError) {
    return (
      <div className="flex h-full flex-col items-center justify-center bg-danger/20 p-8">
        <p className="mb-2 text-danger">{t('PLAYER.LIVE_SOURCE.FAILED')}</p>
        {error && <p className="text-sm text-text-secondary">{error}</p>}
      </div>
    );
  }

  const showBadge = !omakaseShowsLive && liveness !== 'complete';
  // Only when the store has actually deleted media at the hour's start: a first segment
  // that began a fraction of a second off the hour is not missing media.
  const showAvailability = isMediaMissingBeforeStart(timeline) && shadedPercent > 0;
  // Below the player box, never over it (see the header comment).
  const showRecorded = wallOrigin !== null && isReady && tamsMediaStartTime !== null;
  const footer =
    showBadge || showAvailability || showRecorded ? (
      <div className="w-full shrink-0" data-testid="live-source-footer">
        {showAvailability && (
          // The loaded range, with the part the store no longer holds shaded.
          <div className="relative h-1.5 w-full bg-surface-variant">
            <div
              role="img"
              aria-label={t('LIVE_SOURCE.BEFORE_AVAILABLE_HINT')}
              title={t('LIVE_SOURCE.BEFORE_AVAILABLE_HINT')}
              className="absolute inset-y-0 left-0 bg-text-secondary/40"
              style={{ width: `${shadedPercent}%` }}
              data-testid="live-source-unavailable-range"
            />
          </div>
        )}
        <div className="flex min-h-6 items-center gap-2 px-3 py-1">
          {showBadge && <LivenessBadge liveness={liveness} size="xs" />}
          {showAvailability && availableFromLabel && (
            <p className="text-[11px] text-text-secondary" data-testid="live-source-availability">
              {t('LIVE_SOURCE.AVAILABLE_FROM', { time: availableFromLabel })}
            </p>
          )}
          {showRecorded && (
            <RecordedAt store={playerTimeStore} originMs={wallOrigin} offsetSeconds={offset} />
          )}
        </div>
      </div>
    ) : null;

  return (
    <div
      className="relative flex h-full max-h-full w-full flex-col overflow-hidden rounded-b-xl"
      data-testid="live-source-player"
      data-phase={phase}
    >
      <div className="relative min-h-0 max-h-full flex-1 overflow-hidden rounded-b-xl bg-black">
        {nothingToPlay ? (
          <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center p-8">
            <p className="text-center text-sm text-white/80">
              {t('PLAYER.LIVE_SOURCE.UNAVAILABLE')}
            </p>
          </div>
        ) : (
          (isResolving || isLoading) &&
          !isReady && (
            <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center">
              <div className="h-12 w-12 animate-spin rounded-full border-4 border-white/20 border-t-white" />
            </div>
          )
        )}
        {/* Omakase owns this element's DOM: no React children. */}
        <div id={playerId} ref={containerRef} className="absolute inset-0 overflow-hidden" />
      </div>
      {footerSlot ? footer && createPortal(footer, footerSlot) : footer}
    </div>
  );
}

export default LiveSourcePlayer;
