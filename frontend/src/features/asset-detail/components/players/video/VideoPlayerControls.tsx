/**
 * VideoPlayerControls Component
 *
 * Control bar for video player with play/pause, seek, volume, speed, and fullscreen.
 *
 * Playback time is read from the player's time store (subscribed HERE, in the
 * leaf that displays it) so ticking time re-renders only this control bar and
 * not the whole player tree.
 *
 * @requirements 4.1
 */

import { useState, useRef, useCallback } from 'react';
import { clsx } from 'clsx';
import { Play, Pause, Volume2, VolumeX, Volume1, Maximize, Minimize, Settings } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  usePlayerCurrentTime,
  usePlayerDuration,
  type PlayerState,
  type PlayerTimeStore,
} from '@/shared/player';
import { formatDuration } from '../../../utils/metadata-formatters';

export interface VideoPlayerControlsProps {
  /** Current player state (low-frequency fields) */
  state: PlayerState;
  /** Player time store — ticking position + duration */
  timeStore: PlayerTimeStore;
  /** Play/pause toggle handler */
  onPlayPause: () => void;
  /** Seek handler */
  onSeek: (time: number) => void;
  /** Volume change handler */
  onVolumeChange: (volume: number) => void;
  /** Playback rate change handler */
  onPlaybackRateChange: (rate: number) => void;
  /** Fullscreen toggle handler */
  onFullscreenToggle: () => void;
  /** Optional className */
  className?: string;
}

const PLAYBACK_RATES = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2];

/**
 * VideoPlayerControls component
 */
export function VideoPlayerControls({
  state,
  timeStore,
  onPlayPause,
  onSeek,
  onVolumeChange,
  onPlaybackRateChange,
  onFullscreenToggle,
  className,
}: VideoPlayerControlsProps) {
  const { t } = useI18n(['assets']);
  const [showVolumeSlider, setShowVolumeSlider] = useState(false);
  const [showSpeedMenu, setShowSpeedMenu] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const seekBarRef = useRef<HTMLDivElement>(null);
  const volumeTimeoutRef = useRef<NodeJS.Timeout | undefined>(undefined);
  const speedTimeoutRef = useRef<NodeJS.Timeout | undefined>(undefined);

  // Ticking time — subscribed in this leaf only (see module docs).
  const currentTime = usePlayerCurrentTime(timeStore);
  const duration = usePlayerDuration(timeStore);

  // Calculate progress percentage
  const progress = duration > 0 ? (currentTime / duration) * 100 : 0;

  // Handle seek bar click/drag
  const handleSeekBarInteraction = useCallback(
    (clientX: number) => {
      if (!seekBarRef.current || duration === 0) return;

      const rect = seekBarRef.current.getBoundingClientRect();
      const percentage = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
      const newTime = percentage * duration;
      onSeek(newTime);
    },
    [duration, onSeek]
  );

  const handleSeekBarMouseDown = (e: React.MouseEvent) => {
    setIsDragging(true);
    handleSeekBarInteraction(e.clientX);

    const handleMouseMove = (moveEvent: MouseEvent) => {
      handleSeekBarInteraction(moveEvent.clientX);
    };

    const handleMouseUp = () => {
      setIsDragging(false);
      document.removeEventListener('mousemove', handleMouseMove);
      document.removeEventListener('mouseup', handleMouseUp);
    };

    document.addEventListener('mousemove', handleMouseMove);
    document.addEventListener('mouseup', handleMouseUp);
  };

  // Handle keyboard seek
  const handleSeekBarKeyDown = (e: React.KeyboardEvent) => {
    const seekAmount = e.shiftKey ? 30 : 5; // 30s with shift, 5s without

    switch (e.key) {
      case 'ArrowLeft':
        e.preventDefault();
        onSeek(Math.max(0, currentTime - seekAmount));
        break;
      case 'ArrowRight':
        e.preventDefault();
        onSeek(Math.min(duration, currentTime + seekAmount));
        break;
    }
  };

  // Volume icon based on level
  const VolumeIcon =
    state.muted || state.volume === 0 ? VolumeX : state.volume < 0.5 ? Volume1 : Volume2;

  // Handle volume hover
  const handleVolumeEnter = () => {
    if (volumeTimeoutRef.current) clearTimeout(volumeTimeoutRef.current);
    setShowVolumeSlider(true);
  };

  const handleVolumeLeave = () => {
    volumeTimeoutRef.current = setTimeout(() => setShowVolumeSlider(false), 300);
  };

  // Handle speed menu hover
  const handleSpeedEnter = () => {
    if (speedTimeoutRef.current) clearTimeout(speedTimeoutRef.current);
    setShowSpeedMenu(true);
  };

  const handleSpeedLeave = () => {
    speedTimeoutRef.current = setTimeout(() => setShowSpeedMenu(false), 300);
  };

  const buttonClass = clsx(
    'p-2 rounded-lg transition-colors duration-150',
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
    'text-overlay-text/80 hover:text-overlay-text hover:bg-overlay-light'
  );

  return (
    <div
      className={clsx(
        'flex flex-col gap-2 p-3',
        'rounded-b-xl',
        'bg-overlay-backdrop overlay-blur',
        className
      )}
    >
      {/* Seek bar */}
      <div
        ref={seekBarRef}
        className={clsx('relative h-1.5 rounded-full cursor-pointer group', 'bg-overlay-light')}
        onMouseDown={handleSeekBarMouseDown}
        onKeyDown={handleSeekBarKeyDown}
        role="slider"
        aria-label={t('PLAYER.SEEK')}
        aria-valuemin={0}
        aria-valuemax={duration}
        aria-valuenow={currentTime}
        aria-valuetext={formatDuration(currentTime)}
        tabIndex={0}
      >
        {/* Progress */}
        <div
          className={clsx(
            'absolute left-0 top-0 h-full rounded-full transition-all',
            'bg-primary',
            isDragging && 'transition-none'
          )}
          style={{ width: `${progress}%` }}
        />

        {/* Thumb */}
        <div
          className={clsx(
            'absolute top-1/2 -translate-y-1/2 w-3 h-3 rounded-full',
            'bg-primary shadow-lg',
            'opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100',
            'transition-opacity duration-150',
            isDragging && 'opacity-100'
          )}
          style={{ left: `calc(${progress}% - 6px)` }}
        />
      </div>

      {/* Controls row */}
      <div className="flex items-center gap-2">
        {/* Play/Pause */}
        <button
          type="button"
          onClick={onPlayPause}
          className={buttonClass}
          aria-label={state.playing ? t('PLAYER.PAUSE') : t('PLAYER.PLAY')}
          title={state.playing ? `${t('PLAYER.PAUSE')} (Space)` : `${t('PLAYER.PLAY')} (Space)`}
        >
          {state.playing ? <Pause className="w-5 h-5" /> : <Play className="w-5 h-5" />}
        </button>

        {/* Volume */}
        <div
          className="relative flex items-center"
          onMouseEnter={handleVolumeEnter}
          onMouseLeave={handleVolumeLeave}
        >
          <button
            type="button"
            onClick={() => onVolumeChange(state.muted ? 1 : 0)}
            className={buttonClass}
            aria-label={state.muted ? t('PLAYER.UNMUTE') : t('PLAYER.MUTE')}
            title={state.muted ? `${t('PLAYER.UNMUTE')} (M)` : `${t('PLAYER.MUTE')} (M)`}
          >
            <VolumeIcon className="w-5 h-5" />
          </button>

          {/* Volume slider */}
          {showVolumeSlider && (
            <div
              className={clsx(
                'absolute left-full ml-2 flex items-center gap-2 px-3 py-2 rounded-lg',
                'bg-surface'
              )}
            >
              <input
                type="range"
                min={0}
                max={1}
                step={0.01}
                value={state.muted ? 0 : state.volume}
                onChange={(e) => onVolumeChange(parseFloat(e.target.value))}
                className="w-20 h-1 accent-primary"
                aria-label={t('PLAYER.VOLUME')}
              />
              <span className="text-xs text-overlay-text/60 w-8">
                {Math.round((state.muted ? 0 : state.volume) * 100)}%
              </span>
            </div>
          )}
        </div>

        {/* Time display */}
        <div className="flex items-center gap-1 text-sm text-overlay-text/60 ml-2">
          <span>{formatDuration(currentTime)}</span>
          <span>/</span>
          <span>{formatDuration(duration)}</span>
        </div>

        {/* Spacer */}
        <div className="flex-1" />

        {/* Playback speed */}
        <div className="relative" onMouseEnter={handleSpeedEnter} onMouseLeave={handleSpeedLeave}>
          <button
            type="button"
            className={clsx(buttonClass, 'flex items-center gap-1')}
            aria-label={t('PLAYER.PLAYBACK_SPEED')}
            aria-haspopup="menu"
            aria-expanded={showSpeedMenu}
          >
            <Settings className="w-4 h-4" />
            <span className="text-sm">
              {t('PLAYER.PLAYBACK_RATE', { rate: state.playbackRate })}
            </span>
          </button>

          {/* Speed menu */}
          {showSpeedMenu && (
            <div
              className={clsx(
                'absolute bottom-full right-0 mb-2 py-1 rounded-lg shadow-lg',
                'bg-surface'
              )}
              role="menu"
            >
              {PLAYBACK_RATES.map((rate) => (
                <button
                  key={rate}
                  type="button"
                  onClick={() => {
                    onPlaybackRateChange(rate);
                    setShowSpeedMenu(false);
                  }}
                  className={clsx(
                    'w-full px-4 py-1.5 text-sm text-left',
                    'hover:bg-overlay-light',
                    state.playbackRate === rate ? 'text-primary' : 'text-overlay-text/80'
                  )}
                  role="menuitem"
                >
                  {t('PLAYER.PLAYBACK_RATE', { rate })}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Fullscreen */}
        <button
          type="button"
          onClick={onFullscreenToggle}
          className={buttonClass}
          aria-label={state.fullscreen ? t('PLAYER.EXIT_FULLSCREEN') : t('PLAYER.FULLSCREEN')}
          title={
            state.fullscreen
              ? `${t('PLAYER.EXIT_FULLSCREEN')} (F)`
              : `${t('PLAYER.FULLSCREEN')} (F)`
          }
        >
          {state.fullscreen ? <Minimize className="w-5 h-5" /> : <Maximize className="w-5 h-5" />}
        </button>
      </div>
    </div>
  );
}
