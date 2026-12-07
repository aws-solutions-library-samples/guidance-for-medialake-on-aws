/**
 * usePlayerShuttle Hook
 *
 * JKL-style shuttle transport for a player (industry-standard NLE review
 * semantics):
 *
 * - `bumpShuttle(+1)` (L) steps the speed up through the shuttle stops;
 *   `bumpShuttle(-1)` (J) steps it down / into reverse.
 * - Forward speeds map to `setPlaybackRate + play`. HTML5 video cannot play
 *   backwards, so reverse speeds pause the player and step frames backward on
 *   an interval paced by the media frame rate.
 * - `toggleTransport()` (Space/K) pauses a reverse shuttle, otherwise toggles
 *   play/pause; `resetSpeed()` returns to 1x forward.
 * - `stepFrame(dir)` (,/.) stops the transport and steps one frame.
 *
 * Controls are taken through a REF so the hook can be mounted before the
 * player is ready (e.g. the asset-detail page wires keyboard shortcuts while
 * the player is still loading).
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import type { PlayerControls } from './types';

/** Shuttle speed stops, slowest-reverse → fastest-forward. */
export const SHUTTLE_STOPS = [
  -16, -8, -4, -2, -1, -0.5, -0.25, 0, 0.25, 0.5, 1, 2, 4, 8, 16,
] as const;

export type ShuttleRate = (typeof SHUTTLE_STOPS)[number];

const RATE_1X_INDEX = SHUTTLE_STOPS.indexOf(1);
const STOP_INDEX = SHUTTLE_STOPS.indexOf(0);

export interface UsePlayerShuttleOptions {
  /** Ref to the active player's controls (null until the player is ready). */
  controlsRef: React.RefObject<PlayerControls | null>;
  /**
   * Media frame rate, used to pace reverse-shuttle frame stepping.
   * @default 25
   */
  frameRate?: number;
}

export interface UsePlayerShuttleReturn {
  /** Step the shuttle speed up (+1, "L") or down (-1, "J"). */
  bumpShuttle: (dir: 1 | -1) => void;
  /** Space/K: stop a reverse shuttle, else toggle play/pause. */
  toggleTransport: () => void;
  /** Halt the transport entirely (shuttle stop 0). */
  stopTransport: () => void;
  /** Return to 1x forward playback. */
  resetSpeed: () => void;
  /** Step a single frame backward (-1) or forward (+1); stops the transport. */
  stepFrame: (dir: 1 | -1) => void;
  /** Current shuttle rate (1 = normal playback). */
  shuttleRate: ShuttleRate;
  /** Whether the transport is currently reverse-shuttling. */
  isShuttlingReverse: boolean;
}

export function usePlayerShuttle({
  controlsRef,
  frameRate = 25,
}: UsePlayerShuttleOptions): UsePlayerShuttleReturn {
  const [shuttleRate, setShuttleRate] = useState<ShuttleRate>(1);
  const shuttleIdxRef = useRef(RATE_1X_INDEX);
  const reverseTimerRef = useRef<number | null>(null);
  const frameRateRef = useRef(frameRate);
  useEffect(() => {
    frameRateRef.current = frameRate > 0 ? frameRate : 25;
  }, [frameRate]);

  const clearReverseTimer = useCallback(() => {
    if (reverseTimerRef.current !== null) {
      window.clearInterval(reverseTimerRef.current);
      reverseTimerRef.current = null;
    }
  }, []);

  const applyShuttleSpeed = useCallback(
    (target: ShuttleRate) => {
      const controls = controlsRef.current;
      if (!controls) return;

      clearReverseTimer();
      setShuttleRate(target);

      if (target === 0) {
        controls.pause();
        controls.setPlaybackRate(1);
        return;
      }

      if (target > 0) {
        controls.setPlaybackRate(target);
        controls.play();
        return;
      }

      // Reverse: HTML5 video can't play backwards — pause and step frames
      // backward on an interval paced by the frame rate. |rate| >= 1 steps
      // multiple frames per tick at the native frame cadence; |rate| < 1
      // steps single frames at a slowed cadence.
      controls.pause();
      controls.setPlaybackRate(1);
      const fps = frameRateRef.current;
      const abs = Math.abs(target);
      const framesPerTick = abs >= 1 ? Math.round(abs) : 1;
      const intervalMs = abs >= 1 ? 1000 / fps : 1000 / (fps * abs);
      reverseTimerRef.current = window.setInterval(
        () => {
          controlsRef.current?.stepFrames(-framesPerTick);
        },
        Math.max(8, intervalMs)
      );
    },
    [controlsRef, clearReverseTimer]
  );

  const bumpShuttle = useCallback(
    (dir: 1 | -1) => {
      const next = Math.min(SHUTTLE_STOPS.length - 1, Math.max(0, shuttleIdxRef.current + dir));
      shuttleIdxRef.current = next;
      applyShuttleSpeed(SHUTTLE_STOPS[next]);
    },
    [applyShuttleSpeed]
  );

  const stopTransport = useCallback(() => {
    shuttleIdxRef.current = STOP_INDEX;
    applyShuttleSpeed(0);
  }, [applyShuttleSpeed]);

  const resetSpeed = useCallback(() => {
    shuttleIdxRef.current = RATE_1X_INDEX;
    applyShuttleSpeed(1);
  }, [applyShuttleSpeed]);

  const toggleTransport = useCallback(() => {
    // A reverse shuttle is "playing" via our interval, not the player —
    // Space/K stops it (matching NLE behaviour) rather than toggling video.
    if (reverseTimerRef.current !== null) {
      stopTransport();
      return;
    }
    // Leaving shuttle-stop or an elevated forward rate via Space returns to
    // normal transport semantics: reset the shuttle index to 1x but keep the
    // current playback rate (the player's own rate control still applies).
    shuttleIdxRef.current = RATE_1X_INDEX;
    setShuttleRate(1);
    controlsRef.current?.togglePlay();
  }, [controlsRef, stopTransport]);

  const stepFrame = useCallback(
    (dir: 1 | -1) => {
      stopTransport();
      controlsRef.current?.stepFrames(dir);
    },
    [controlsRef, stopTransport]
  );

  // Clear the reverse timer on unmount.
  useEffect(() => () => clearReverseTimer(), [clearReverseTimer]);

  return {
    bumpShuttle,
    toggleTransport,
    stopTransport,
    resetSpeed,
    stepFrame,
    shuttleRate,
    isShuttlingReverse: shuttleRate < 0,
  };
}
