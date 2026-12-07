/**
 * EmbeddedAssetPlayer — the asset page's player, mounted on another surface.
 *
 * Used by the feature-size entity hero (`player="full"`). It renders the asset page's own
 * `PlayerContainer`, so the theme, the control bar, the skip buttons, the playback rates,
 * the LIVE button and the linked-range bar in the scrubber are the asset page's, and it
 * opens at `startSeconds`. Cards use `CardVideoPlayer` instead: the default theme sizes its
 * bar to the picture and hides it under 200 px wide.
 *
 * `embedded` keeps it from acting as the page's player: its own time store, no stored
 * position resume, no lane reads, keyboard shortcuts only while it is in use, and no
 * frame of its own (the card or hero draws that).
 *
 * The hero's box is not 16:9 (16:10 by default, 4:5 or 2:3 when configured), so the root
 * carries `data-player-fit="box"`: `omakase-player.css` then stretches the theme to the
 * whole box and letterboxes only the `<video>`, which puts the control bar at the box
 * bottom rather than at the bottom of a centred 16:9 picture.
 */

import { useCallback, useRef, useState, type ReactNode } from 'react';
import type { PlayerControls } from '@/shared/player';
import { searchMatchSpan, type LinkedRangePart } from '@/shared/player/searchMatchBar';
import { useAsset } from '../../api/queries';
import { useDeepLinkSeek, type DeepLinkSeekReady } from '../../hooks/useDeepLinkSeek';
import { PlayerContainer } from './PlayerContainer';

export interface EmbeddedAssetPlayerProps {
  assetId: string;
  /** Where to open, in the asset's own seconds (hour time for a live-source hour). */
  startSeconds?: number;
  /** The end of the range to mark in the scrubber. */
  endSeconds?: number;
  /** A joined interview's parts; the ad breaks are the gaps between them. */
  parts?: LinkedRangePart[] | null;
  /**
   * Where the marked range begins when it opens later (an interview opened at the guest's
   * first turn still marks its lead-in).
   */
  rangeStartSeconds?: number;
  /** The guest's first turn, marked "guest joins" on the range bar. */
  guestJoinsSeconds?: number;
  /** The range's kind; `story` labels the bar as a story. */
  rangeKind?: 'interview' | 'monologue' | 'story';
  /** Shown while the asset is read. */
  poster?: ReactNode;
  className?: string;
  /** Reports playback, so a card's preview pool does not evict a playing player. */
  onPlayingChange?: (playing: boolean) => void;
}

export function EmbeddedAssetPlayer({
  assetId,
  startSeconds,
  endSeconds,
  parts,
  rangeStartSeconds,
  guestJoinsSeconds,
  rangeKind,
  poster,
  className,
  onPlayingChange,
}: EmbeddedAssetPlayerProps) {
  const { data: asset } = useAsset(assetId);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const controlsRef = useRef<PlayerControls | null>(null);
  const [ready, setReady] = useState<DeepLinkSeekReady | null>(null);
  const handleControlsReady = useCallback(
    (controls: PlayerControls) => {
      controlsRef.current = controls;
      setReady((prev) => ({ assetId, generation: (prev?.generation ?? 0) + 1 }));
    },
    [assetId]
  );

  useDeepLinkSeek({ assetId, ready, startSeconds, controlsRef, mediaRoot: rootRef });

  // With parts (an interview's, or its one span) the bar is labelled as an interview; a
  // story's range as a story. A monologue reads as an interview-like range.
  const matchSpan = searchMatchSpan(startSeconds, endSeconds, parts, {
    rangeStartSeconds,
    guestJoinsSeconds,
    kind: rangeKind === 'story' ? 'story' : undefined,
  });

  return (
    <div
      ref={rootRef}
      className={className ?? 'relative h-full w-full'}
      data-testid="embedded-asset-player"
      data-player-fit="box"
    >
      {asset ? (
        <PlayerContainer
          asset={asset}
          embedded
          onControlsReady={handleControlsReady}
          events={{
            onPlay: () => onPlayingChange?.(true),
            onPause: () => onPlayingChange?.(false),
            onEnded: () => onPlayingChange?.(false),
          }}
          matchSpan={matchSpan}
          startSeconds={startSeconds}
        />
      ) : (
        poster
      )}
    </div>
  );
}

export default EmbeddedAssetPlayer;
