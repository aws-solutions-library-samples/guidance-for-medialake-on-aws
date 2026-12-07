/**
 * Omakase `audio` player on audio cards: the chroming's live waveform IS the card
 * visual, which a native `<audio>` cannot draw. Mounts when in view and holding a
 * pool place — see `useCardPlayerSlot`. Falls back to a music-icon poster until
 * ready, or when the asset has no resolvable proxy.
 *
 * The player surface stops pointer/press propagation, so media clicks do not reach
 * the card's open/selection handling.
 */

import { useEffect, useMemo, type PointerEvent, type MouseEvent } from 'react';
import { clsx } from 'clsx';
import { MusicIcon, PauseIcon, PlayIcon, Volume2Icon, VolumeXIcon } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  useOmakasePlayer,
  usePlayerCurrentTime,
  usePlayerDuration,
  preloadOmakasePlayer,
  type OmakaseThemeConfig,
} from '@/shared/player';
import { useAssetPlayback } from '@/features/asset-detail/api/playback';
import { toOmakaseFileFormat } from '@/shared/player/fileFormat';
import { CARD_TOKENS, tokenVar } from '../../tokens';
import { cardPlayerIds } from '../activeCardPlayer';
import { useCardPlayerSlot } from '../useCardPlayerSlot';
import type { CardMediaRendererProps } from '../registry';
import { EmbeddedCardPlayer } from './EmbeddedCardPlayer';

/**
 * `full` size stretches the waveform across the media box; `compact` would pin the
 * whole chroming into a 64px bottom bar. The library's control bar and floating
 * overlay are off because `AudioThemeControl` has no overlay variants — the overlay,
 * progress bar and mute button are drawn by `CardAudioChrome` below instead.
 */
const CARD_AUDIO_THEME_CONFIG: OmakaseThemeConfig = {
  controlBarVisibility: 'disabled',
  audioPlayerSize: 'full',
  audioControls: [],
  audioFloatingControls: [],
};

/** Poster (music icon) shown when the player isn't active. */
function AudioPoster({ label, iconSize }: { label: string; iconSize: number }) {
  return (
    <div
      className="absolute inset-0 flex h-full w-full items-center justify-center"
      style={{ background: tokenVar(CARD_TOKENS.mediaPlaceholder) }}
      role="img"
      aria-label={label}
    >
      <MusicIcon
        size={iconSize}
        style={{ color: tokenVar(CARD_TOKENS.mediaIcon) }}
        aria-hidden="true"
      />
    </div>
  );
}

/** mm:ss — matches the stamp chroming's readout on video cards. */
function formatClock(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '00:00';
  const total = Math.floor(seconds);
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

interface CardAudioChromeProps {
  playing: boolean;
  muted: boolean;
  currentTime: number;
  duration: number;
  onTogglePlay: () => void;
  onToggleMute: () => void;
  onSeek: (time: number) => void;
}

/**
 * Card audio chrome, laid out to match the video card's stamp chroming:
 * click-anywhere play/pause, a scrubbable progress bar with the elapsed clock,
 * and a mute toggle in the top-right slot.
 */
function CardAudioChrome({
  playing,
  muted,
  currentTime,
  duration,
  onTogglePlay,
  onToggleMute,
  onSeek,
}: CardAudioChromeProps) {
  const { t } = useI18n('common');
  const progress = duration > 0 ? Math.min(100, (currentTime / duration) * 100) : 0;

  return (
    <div className="absolute inset-0 z-10 flex flex-col">
      {/* Click-to-play surface. Sits under the buttons so they win the press. */}
      <button
        type="button"
        onClick={onTogglePlay}
        aria-label={playing ? t('ACCESSIBILITY.PAUSE') : t('ACCESSIBILITY.PLAY')}
        className="group absolute inset-0 flex items-center justify-center focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary"
      >
        <span
          className={clsx(
            'flex h-9 w-9 items-center justify-center rounded-full bg-black/45 text-white overlay-blur',
            'transition-opacity duration-200',
            playing ? 'opacity-0 group-hover:opacity-100' : 'opacity-90'
          )}
        >
          {playing ? (
            <PauseIcon size={16} aria-hidden="true" />
          ) : (
            <PlayIcon size={16} aria-hidden="true" />
          )}
        </span>
      </button>

      {/* Mute — top-right slot, same position as the video card. */}
      <button
        type="button"
        onClick={onToggleMute}
        aria-label={muted ? t('ACCESSIBILITY.UNMUTE') : t('ACCESSIBILITY.MUTE')}
        className="absolute right-1.5 top-1.5 flex h-6 w-6 items-center justify-center rounded-full bg-black/45 text-white overlay-blur transition-colors hover:bg-black/65 focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary"
      >
        {muted ? (
          <VolumeXIcon size={13} aria-hidden="true" />
        ) : (
          <Volume2Icon size={13} aria-hidden="true" />
        )}
      </button>

      {/* Progress bar + elapsed clock, pinned to the bottom edge. */}
      <div className="absolute inset-x-1.5 bottom-1.5 flex items-center gap-1.5">
        <input
          type="range"
          min={0}
          max={duration > 0 ? duration : 0}
          step={0.1}
          value={Math.min(currentTime, duration)}
          onChange={(e) => onSeek(Number(e.target.value))}
          aria-label={t('ACCESSIBILITY.SEEK')}
          disabled={duration <= 0}
          className="card-audio-scrubber h-1 flex-1 cursor-pointer appearance-none rounded-full bg-white/30 disabled:cursor-default"
          style={{
            background: `linear-gradient(to right, var(--color-primary) ${progress}%, rgb(255 255 255 / 0.3) ${progress}%)`,
          }}
        />
        <span className="rounded bg-black/50 px-1 py-0.5 text-[10px] font-medium tabular-nums text-white overlay-blur">
          {formatClock(currentTime)}
        </span>
      </div>
    </div>
  );
}

interface CardAudioPlayerProps {
  playerId: string;
  assetId: string;
  directUrl?: string;
  label: string;
  iconSize: number;
  /** Reports playback so the pool does not steal the slot from a playing card. */
  onPlayingChange: (playing: boolean) => void;
}

/**
 * Mounts the player. Takes a pre-resolved unsigned URL when the caller has one.
 */
function CardAudioPlayer({
  playerId,
  assetId,
  directUrl,
  label,
  iconSize,
  onPlayingChange,
}: CardAudioPlayerProps) {
  // The resolver hook is gated on a truthy id; skip it when we already have
  // a playable URL from the transform layer. `useAssetPlayback` shares ONE cache entry
  // with `useAssetPlaybackUrl`, so taking the whole resolution is free and carries the
  // `format` the player would otherwise have to probe for — see
  // `shared/player/fileFormat.ts`.
  //
  // `tams: true`, as the video card does: a live source's audio hour has no viewing
  // proxy, so a proxy-only resolve answers 404 REPRESENTATION_UNAVAILABLE on every card
  // of it (the console errors on a live interview's page). The TAMS-capable
  // resolve answers its source descriptor instead. The card's audio player cannot load
  // an audio-only TAMS source ("Cannot resolve frames separator"), so a live source's
  // card keeps the music-icon poster it showed after the 404, without the failed calls.
  const { data: playback, isError: isResolveError } = useAssetPlayback(
    directUrl ? undefined : assetId,
    undefined,
    { tams: true }
  );
  const source = directUrl ? undefined : playback?.source;
  const url = directUrl || (source ? '' : playback?.url) || '';
  const fileFormat = toOmakaseFileFormat(playback?.format);

  const { containerRef, isReady, error, state, controls, timeStore } = useOmakasePlayer({
    url,
    fileFormat,
    playerId,
    theme: 'audio',
    themeConfig: CARD_AUDIO_THEME_CONFIG,
    autoPlay: false,
    // Unlike video cards (muted so an in-view preview is never noisy), audio
    // cards only ever play on an explicit press — starting muted would make
    // that press look broken.
    initialMuted: false,
  });

  // currentTime lives in the per-player store, not React state (high frequency).
  const currentTime = usePlayerCurrentTime(timeStore);
  const storeDuration = usePlayerDuration(timeStore);
  const duration = storeDuration || state.duration;

  // Pin the slot while playing so hovering another card cannot interrupt it.
  useEffect(() => {
    onPlayingChange(state.playing);
  }, [state.playing, onPlayingChange]);

  // A card that cannot play must not sit on the slot forever.
  useEffect(() => {
    if (isResolveError || error) onPlayingChange(false);
  }, [isResolveError, error, onPlayingChange]);

  if (isResolveError || error) {
    return <AudioPoster label={label} iconSize={iconSize} />;
  }

  return (
    <div
      className="relative h-full w-full overflow-hidden"
      style={{
        background: tokenVar(CARD_TOKENS.mediaBackground),
        // FULL-size media theme sizes itself from these variables — fill
        // the card's media box (no intrinsic video dimensions for audio).
        ['--omakase-player-width' as string]: '100%',
        ['--omakase-player-height' as string]: '100%',
      }}
    >
      {/* Poster stays visible until the chroming has rendered. */}
      {!isReady && <AudioPoster label={label} iconSize={iconSize} />}
      <div id={playerId} ref={containerRef} className="absolute inset-0 h-full w-full" />
      {isReady && (
        <CardAudioChrome
          playing={state.playing}
          muted={state.muted}
          currentTime={currentTime}
          duration={duration}
          onTogglePlay={controls.togglePlay}
          onToggleMute={controls.toggleMute}
          onSeek={controls.seek}
        />
      )}
    </div>
  );
}

export function AudioRenderer({ data, size, player = 'preview' }: CardMediaRendererProps) {
  const { t } = useI18n('common');
  const label = data.filename || t('MEDIA_TYPES.AUDIO');
  const iconSize = size === 'small' ? 32 : size === 'medium' ? 48 : 56;

  // Identity for the preview pool. Derived from the asset so the card keeps its
  // slot across re-renders, and stable across the player unmounting/remounting.
  const playerId = useMemo(() => cardPlayerIds.audio(data.id), [data.id]);

  // Bounds audio cards to the shared, capped preview pool and releases on
  // scroll-away. See `activeCardPlayer` for the leak this replaced.
  //
  // An Omakase player in a card is a supported arrangement, not an exception: the
  // hazard is an UNBOUNDED number of live engines, and the pool closes that for
  // every family — video, audio and moment cards share ONE budget, so the number of
  // live media engines of any kind has a ceiling per document and each is torn down
  // when its card scrolls away. Here the card's entire visual IS the library's live
  // waveform, which a native `<audio>` element cannot draw at all.
  const { wrapperRef, shouldMountPlayer, slotProps, setPlaying } = useCardPlayerSlot(playerId);

  // Warm the player module (JS + CSS, ~1MB gzip) during idle time while the
  // poster is showing — the first armed player then skips the bundle wait.
  useEffect(() => {
    preloadOmakasePlayer();
  }, []);

  // Player interactions must never reach the card's press/navigation. Two distinct
  // jobs, both load-bearing (see VideoRenderer): stopPropagation halts the press
  // to CardRoot's `onPress`; preventDefault halts the NATIVE navigation of an
  // ancestor `<a>` (the entity detail view wraps this tile in a router `<Link>`),
  // so a plain click on the transport no longer follows the href to asset detail.
  const stop = (e: PointerEvent | MouseEvent) => {
    e.stopPropagation();
  };
  const stopClick = (e: MouseEvent) => {
    e.stopPropagation();
    e.preventDefault();
  };

  return (
    <div
      ref={wrapperRef}
      className="relative h-full w-full overflow-hidden"
      style={{ background: tokenVar(CARD_TOKENS.mediaBackground) }}
      role="img"
      aria-label={label}
      onPointerEnter={slotProps.onPointerEnter}
      onFocus={slotProps.onFocus}
      onPointerDown={(e) => {
        slotProps.onPointerDown();
        stop(e);
      }}
      onPointerUp={stop}
      onClick={stopClick}
      onMouseDown={stop}
    >
      {shouldMountPlayer && player === 'full' ? (
        // The asset page's player, opened at the card's time with its range marked.
        <EmbeddedCardPlayer
          data={data}
          startSeconds={data.cueSeconds}
          onPlayingChange={setPlaying}
          poster={<AudioPoster label={label} iconSize={iconSize} />}
        />
      ) : shouldMountPlayer ? (
        <CardAudioPlayer
          playerId={playerId}
          assetId={data.id}
          directUrl={data.mediaUrl}
          label={label}
          iconSize={iconSize}
          onPlayingChange={setPlaying}
        />
      ) : (
        <AudioPoster label={label} iconSize={iconSize} />
      )}
    </div>
  );
}
