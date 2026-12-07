/**
 * The player on a moment card: the shared card player (`CardVideoPlayer`), cued to the
 * moment's in point and playing it, with the moment marked on the bar as a search match.
 *
 * A thin adapter: it turns the moment's milliseconds and the owning asset's TAMS origin into
 * the card player's props, so a moment card's bar is placed, labelled and keyboard-driven
 * exactly as on every other card. Nothing is laid over the player: play and pause come
 * from the chroming's own controls (the stamp theme's default `PLAYBACK_CONTROLS` floating
 * play/pause button, which `buildStampThemeConfig` leaves enabled), and the card's slot
 * wrapper keeps a press on the media from reaching the card.
 *
 * Bounded by `useCardPlayerSlot`, so the number of live engines has a ceiling and each is
 * torn down when its card scrolls away. The library is imported on demand; the warm-up
 * lives on the CARD, since this component only exists after the press.
 *
 * `frameRate` is the exact rational (`"30000/1001"`), not the 29.97 label, so the player's
 * readout lands on the same frame as the card's timecode.
 *
 * `thumbnailVttUrl` reuses the filmstrip the card already fetched for its poster, which
 * gives hover-scrub previews for no extra request.
 *
 * Playback that reaches the out point stops there and returns to the in point; a viewer
 * who scrubs past it is left where they put the playhead.
 */

import { CardVideoPlayer } from '../media/renderers/CardVideoPlayer';
import { momentTamsLoad } from './momentTams';
import { toOmakaseFileFormat } from '@/shared/player/fileFormat';
import { searchMatchSpan } from '@/shared/player/searchMatchBar';
import type { FrameRate } from '@/shared/utils/timecode';

export interface SegmentPreviewProps {
  /** Stable player identity — also the slot id, so it must match the card's. */
  playerId: string;
  /** Playable proxy URL for the OWNING asset. */
  src: string;
  /** Where this moment starts, in milliseconds. */
  startMs?: number;
  /**
   * Out point, ms. Playback that reaches it stops there and returns to the in point, so
   * the preview plays THIS moment rather than running on into the rest of the file.
   */
  endMs?: number;
  /**
   * The owning asset's timebase.
   *
   * Omitted rather than defaulted when unknown — the page that defaulted to 25
   * rendered 25 fps frame numbers on 29.97 fps media.
   */
  frameRate?: FrameRate;
  /** The proxy's file format (`"mp4"`), when the resolver reported one. */
  format?: string;
  /** The cue frame, kept visible until the chroming has rendered. */
  posterUrl?: string;
  /**
   * The filmstrip WebVTT this asset's poster frame came from.
   *
   * Passed straight through to the player's hover-scrub track — same URL, same
   * cache entry, no second request.
   */
  thumbnailVttUrl?: string;
  /** Accessible name — the card supplies the timecode + asset it already computed. */
  label: string;
  /** Reports playback so the slot pool does not steal from a playing card. */
  onPlayingChange: (playing: boolean) => void;
  /** Called when the media cannot play, so the card can fall back to the poster. */
  onFailed: () => void;
  /**
   * Set when `src` is a live-source asset's TAMS source: the flow time of the asset's
   * own time 0. The moment then plays as TAMS, loaded from its own in point rather than
   * the asset's whole range, and is cued by flow time.
   */
  tamsOriginSeconds?: number | null;
}

export function SegmentPreview({
  playerId,
  src,
  format,
  startMs,
  endMs,
  frameRate,
  posterUrl,
  thumbnailVttUrl,
  label,
  onPlayingChange,
  onFailed,
  tamsOriginSeconds,
}: SegmentPreviewProps) {
  // The exact rate the option wants. A decimal label would make the player round
  // differently from every other timecode in the app.
  const rate = frameRate ? `${frameRate.numerator}/${frameRate.denominator}` : undefined;

  // A live-source moment plays the store as TAMS, from its own in point: the asset may
  // be a growing source hours long, and its media time 0 is wherever the load began.
  const tams = tamsOriginSeconds != null ? momentTamsLoad(tamsOriginSeconds, startMs) : undefined;
  const startSeconds = startMs != null ? startMs / 1000 : undefined;
  const endSeconds = endMs != null ? endMs / 1000 : undefined;

  return (
    <CardVideoPlayer
      playerId={playerId}
      url={src}
      tams={tams}
      tamsOriginSeconds={tamsOriginSeconds}
      // With the format AND the rate known, the player also skips its track-metadata read
      // of the proxy, the request that becomes an un-cancelled whole-file download behind a
      // range-stripping proxy, once per card. See `canSkipMetadataResolution`.
      fileFormat={toOmakaseFileFormat(format)}
      frameRate={rate}
      thumbnailVttUrl={thumbnailVttUrl}
      poster={
        // The cue frame stays up until the chroming has rendered, so arming a card never
        // flashes black over the image it was already showing.
        posterUrl ? (
          <img
            src={posterUrl}
            alt=""
            aria-hidden="true"
            draggable={false}
            className="absolute inset-0 h-full w-full object-cover"
          />
        ) : null
      }
      label={label}
      cueSeconds={startSeconds}
      range={searchMatchSpan(startSeconds, endSeconds)}
      rangeKind="search"
      // Unmuted: this row matched on what someone SAID, so muting it would remove the
      // reason it is here. The press that armed it is a user gesture, so it is permitted.
      initialMuted={false}
      playOnCue
      stopAtRangeEnd
      onPlayingChange={onPlayingChange}
      onFailed={onFailed}
    />
  );
}
