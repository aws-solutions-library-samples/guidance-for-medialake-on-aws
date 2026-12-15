/**
 * PlaybackClockBar — the recorded-time transport control for canvas Playback.
 *
 * There is no separate "playback mode": a finished run always shows this bar.
 * The recorded events behind it are heavy (every page of a run's timeline), so
 * they are fetched on FIRST USE — the first press of Play or drag of the slider —
 * not when the page opens. Until then the bar is fully drawn but `engaged` is
 * false, and the first interaction asks the parent for the recording
 * (`onEngage`). A Play press that triggered the load starts playing by itself
 * once the recording arrives (`autoPlay`).
 *
 * Renders scrub/play when the gate is `scrub` — every finished run with a
 * recording, and verified-complete ones — with the coverage badge alongside,
 * so a partial recording plays back labeled as partial. A run that is still
 * executing shows a labeled live overlay with its coverage status instead of
 * a scrubber. Play advances the recorded clock with time
 * compression (recorded seconds per wall second), driven by rAF ticks; the
 * canvas derives node states from events at the clock instant, so nothing
 * is animated that was not recorded.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { Pause, Play, Radio, SkipBack } from 'lucide-react';
import { Button, Slider, Select, SelectItem } from '@/shared/components/ui/primitives';
import { PlaybackCoverageBadge } from '@/features/pipelines';
import type { PlaybackCoverageSummary } from '@/features/pipelines/types';
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import {
  clockLabel,
  defaultPlaybackSpeed,
  PLAYBACK_SPEEDS,
  type ClockBounds,
  type PlaybackGate,
} from '../utils/playbackClockModel';

export interface PlaybackClockBarProps {
  gate: PlaybackGate;
  bounds: ClockBounds | null;
  /** Current recorded instant (epoch ms), owned by the parent. */
  positionMs: number;
  onPositionChange: (positionMs: number) => void;
  /** Coverage evidence for the badge (absent = unverified/pending). */
  playback?: PlaybackCoverageSummary | null;
  terminal: boolean;
  /**
   * Whether the recorded events are loaded. While false, the first interaction
   * calls `onEngage` instead of acting, because there is nothing to play yet.
   * Defaults to true so a caller with the recording in hand needs no extra prop.
   */
  engaged?: boolean;
  /** Ask the parent to load the recording; `play` says the press was on Play. */
  onEngage?: (intent: { play: boolean }) => void;
  /** Start playing from the beginning as soon as this bar mounts. */
  autoPlay?: boolean;
  /** Called once an `autoPlay` bar has started, so the parent can drop the request. */
  onAutoPlayStarted?: () => void;
}

export function PlaybackClockBar({
  gate,
  bounds,
  positionMs,
  onPositionChange,
  playback,
  terminal,
  engaged = true,
  onEngage,
  autoPlay = false,
  onAutoPlayStarted,
}: PlaybackClockBarProps) {
  const { t } = useI18n('workflows');
  const [playing, setPlaying] = useState(autoPlay);
  // The speed follows the recording's length until the user picks one, so a
  // two-second run is not over in 400 ms of wall time (see defaultPlaybackSpeed).
  const [chosenSpeed, setChosenSpeed] = useState<number | null>(null);
  const speed = chosenSpeed ?? defaultPlaybackSpeed(bounds ? bounds.endMs - bounds.startMs : 0);
  const frameRef = useRef<number>(0);
  const lastTickRef = useRef<number>(0);
  // The rAF loop reads these through refs so the loop never re-subscribes;
  // synced via effects (refs must not be written during render).
  const positionRef = useRef(positionMs);
  useEffect(() => {
    positionRef.current = positionMs;
  }, [positionMs]);
  // A play that waited for the recording starts from the beginning, once.
  const autoPlayedRef = useRef(false);
  useEffect(() => {
    if (!autoPlay || autoPlayedRef.current || !bounds) return;
    autoPlayedRef.current = true;
    // Written directly as well: the next animation frame must not read the old
    // end position and finish the play before it starts.
    positionRef.current = bounds.startMs;
    onPositionChange(bounds.startMs);
    onAutoPlayStarted?.();
  }, [autoPlay, bounds, onPositionChange, onAutoPlayStarted]);
  const speedRef = useRef(speed);
  useEffect(() => {
    speedRef.current = speed;
  }, [speed]);

  const stop = useCallback(() => {
    setPlaying(false);
    cancelAnimationFrame(frameRef.current);
  }, []);

  // Recorded clock advance: positionMs += wallDelta × speed, clamped to the
  // verified end. State updates per frame move only overlay props (statuses),
  // not layout.
  useEffect(() => {
    if (!playing || !bounds) return;
    lastTickRef.current = performance.now();
    const tick = (now: number) => {
      const wallDelta = now - lastTickRef.current;
      lastTickRef.current = now;
      const next = Math.min(positionRef.current + wallDelta * speedRef.current, bounds.endMs);
      onPositionChange(next);
      if (next >= bounds.endMs) {
        setPlaying(false);
        return;
      }
      frameRef.current = requestAnimationFrame(tick);
    };
    frameRef.current = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frameRef.current);
  }, [playing, bounds, onPositionChange]);

  if (gate === 'unavailable' || !bounds) return null;

  if (gate === 'live_tail') {
    // A labeled live overlay while recording catches up —
    // visible coverage status, no scrubber.
    return (
      <div
        className={[
          surfaceClasses('raised', { rounded: 'md' }),
          'flex items-center gap-2 px-3 py-1.5',
        ].join(' ')}
        data-testid="playback-live-tail"
      >
        <Radio className="w-3.5 h-3.5 text-status-warning-text" aria-hidden="true" />
        <span className="text-xs text-text-secondary">
          {t('PIPELINES.PLAYBACK.CLOCK.LIVE_TAIL')}
        </span>
        <PlaybackCoverageBadge
          playback={playback}
          terminal={terminal}
          endedAt={bounds ? new Date(bounds.endMs).toISOString() : undefined}
        />
      </div>
    );
  }

  const atStart = positionMs <= bounds.startMs;

  return (
    <div
      className={[
        surfaceClasses('raised', { rounded: 'md' }),
        'flex items-center gap-3 px-3 py-1.5 min-w-[420px]',
      ].join(' ')}
      data-testid="playback-clock-bar"
    >
      <Button
        variant="ghost"
        size="sm"
        aria-label={t('PIPELINES.PLAYBACK.CLOCK.RESTART')}
        isDisabled={atStart && !playing}
        onPress={() => {
          stop();
          if (!engaged) onEngage?.({ play: false });
          onPositionChange(bounds.startMs);
        }}
      >
        <SkipBack className="w-4 h-4" />
      </Button>
      <Button
        variant="ghost"
        size="sm"
        aria-label={
          playing ? t('PIPELINES.PLAYBACK.CLOCK.PAUSE') : t('PIPELINES.PLAYBACK.CLOCK.PLAY')
        }
        onPress={() => {
          if (playing) {
            stop();
            return;
          }
          // Nothing to play until the recording is here: ask for it, and start
          // as soon as it arrives rather than making the reader press again.
          if (!engaged) {
            onEngage?.({ play: true });
            return;
          }
          // Replaying from the verified end restarts from the beginning.
          if (positionRef.current >= bounds.endMs) onPositionChange(bounds.startMs);
          setPlaying(true);
        }}
      >
        {playing ? <Pause className="w-4 h-4" /> : <Play className="w-4 h-4" />}
      </Button>

      <Slider
        aria-label={t('PIPELINES.PLAYBACK.CLOCK.SCRUB')}
        className="flex-1 min-w-[160px]"
        minValue={bounds.startMs}
        maxValue={bounds.endMs}
        step={100}
        value={positionMs}
        onChange={(value) => {
          stop();
          if (!engaged) onEngage?.({ play: false });
          onPositionChange(value as number);
        }}
      />

      <span className="font-mono text-xs text-text-secondary whitespace-nowrap">
        {clockLabel(positionMs, bounds)}
      </span>

      <div className="w-20 shrink-0">
        <Select
          aria-label={t('PIPELINES.PLAYBACK.CLOCK.SPEED')}
          selectedKey={String(speed)}
          onSelectionChange={(key) => setChosenSpeed(Number(key))}
          items={PLAYBACK_SPEEDS.map((s) => ({ id: String(s) }))}
        >
          {(item) => <SelectItem id={item.id}>{`${item.id}×`}</SelectItem>}
        </Select>
      </div>

      <PlaybackCoverageBadge
        playback={playback}
        terminal={terminal}
        endedAt={bounds ? new Date(bounds.endMs).toISOString() : undefined}
      />
    </div>
  );
}
