/**
 * Applies a deep link's start (`?t=`, or an interview's start) to a player once it is ready.
 *
 * Once per (asset, start, player instance): re-applying on every render would fight a
 * viewer who scrubbed away; per start so a second moment on the SAME asset still seeks;
 * per player instance (the ready report's `generation`) so a player rebuilt under a
 * stationary asset (a refreshed presigned URL) gets the start again instead of opening at 0.
 *
 * Run from the PARENT of the player on purpose: a child's effects commit before its
 * parent's, so the seek lands after the player's own ready effect (and the asset page's
 * resume-from-last-position), which would otherwise overwrite it.
 *
 * With `mediaRoot`, the seek is verified against the `<video>`/`<audio>` inside it and
 * retried a bounded number of times, as the card previews do (`VideoRenderer`): on those
 * surfaces a seek issued at ready was measured to be dropped. A media element that has
 * moved off the very start, or is playing, counts as settled, whoever moved it.
 */

import { useEffect, useRef, type RefObject } from 'react';
import type { PlayerControls } from '@/shared/player';

/** A playhead at or past this (seconds) means the seek took. */
const SEEK_SETTLED_SECONDS = 0.5;
const SEEK_RETRY_MS = 300;
const SEEK_MAX_ATTEMPTS = 6;

export interface DeepLinkSeekReady {
  assetId: string;
  generation: number;
}

export interface UseDeepLinkSeekOptions {
  assetId: string;
  /** The latest ready report, or null before the player is ready. */
  ready: DeepLinkSeekReady | null;
  /** Where to open, in the asset's own seconds; nothing happens when undefined. */
  startSeconds: number | undefined;
  /** The controls the player handed over when it reported ready. */
  controlsRef: RefObject<PlayerControls | null>;
  /** When given, verify the seek against the media element inside it and retry. */
  mediaRoot?: RefObject<HTMLElement | null>;
}

export function useDeepLinkSeek({
  assetId,
  ready,
  startSeconds,
  controlsRef,
  mediaRoot,
}: UseDeepLinkSeekOptions): void {
  const appliedRef = useRef<string | null>(null);
  useEffect(() => {
    if (ready?.assetId !== assetId || startSeconds === undefined) return;
    const key = `${assetId}:${startSeconds}:${ready.generation}`;
    if (appliedRef.current === key) return;
    appliedRef.current = key;
    controlsRef.current?.seek(startSeconds);
    if (!mediaRoot || !(startSeconds >= SEEK_SETTLED_SECONDS)) return;

    let attempts = 1;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const verify = () => {
      const media = mediaRoot.current?.querySelector('video, audio') as HTMLMediaElement | null;
      if (media && (media.currentTime >= SEEK_SETTLED_SECONDS || !media.paused)) return;
      if (attempts >= SEEK_MAX_ATTEMPTS) return;
      attempts += 1;
      controlsRef.current?.seek(startSeconds);
      timer = setTimeout(verify, SEEK_RETRY_MS);
    };
    timer = setTimeout(verify, SEEK_RETRY_MS);
    return () => {
      if (timer) clearTimeout(timer);
    };
  }, [ready, startSeconds, assetId, controlsRef, mediaRoot]);
}
