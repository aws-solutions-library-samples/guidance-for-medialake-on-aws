/**
 * The one card video player: every card that plays video (asset search results, the
 * `/assets` and collection grids, search moments, entity tiles, related assets, a compact
 * entity hero) renders this.
 *
 * WHY THE `stamp` THEME
 * Its video fills the box it is mounted in, and its control bar (`<media-control-bar
 * noautohide>` holding `<omakase-time-range>`) is drawn along the bottom edge of that box.
 * The box here fills the card's media area, so the bar sits at the bottom of the card at
 * full card width whatever the picture's aspect ratio. The `default` theme sizes itself to
 * the picture instead, so its bar sat at the bottom of a letterboxed picture. Both themes
 * hide their bar on a narrow player; `keepStampBarOnNarrowCards` keeps the stamp one.
 *
 * WHAT IT ADDS TO THE BAR
 * The linked range (`range`: an interview's parts, a segment, a search match) is drawn
 * inside that scrubber through `useLinkedRangeBar`, the same hook the asset page uses.
 * Nothing is drawn over the chroming, so the player's own controls get every press.
 *
 * KEYBOARD
 * `keyboardShortcuts: 'focus'`, as `EmbeddedAssetPlayer`: Omakase's shortcuts bind while
 * the reader works in this player (a press or focus inside it) and release on a press
 * outside, and arming one player releases the previous one.
 *
 * TIME
 * `cueSeconds` and `range` are in the ASSET's time. A file plays in asset time. A TAMS load
 * (a live-source asset, a moment loaded from its in point) starts at its first segment, so
 * player time is asset time plus `tamsOriginSeconds − tamsMediaStartTime`; the cue and the
 * range wait until the load reports that, and are skipped when the origin is unknown.
 *
 * The library is loaded on demand and cached by `useOmakasePlayer`; engines are bounded by
 * the card-player pool (`useCardPlayerSlot`), so each is torn down on scroll-away.
 */

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useOmakasePlayer, type TamsLoad } from '@/shared/player';
import type { OmakaseFileFormat } from '@/shared/player/fileFormat';
import type { SearchMatchSpan } from '@/shared/player/searchMatchBar';
import { useLinkedRangeBar } from '@/shared/player/useLinkedRangeBar';
import { CARD_TOKENS, tokenVar } from '../../tokens';

/** A playhead at or past this many seconds counts as "the cue landed / the viewer moved". */
const CUE_SETTLED_SECONDS = 0.5;
/** How many seeks a cue may attempt before giving up. Bounded on purpose. */
const CUE_MAX_ATTEMPTS = 6;
/** Delay between cue attempts, in ms. */
const CUE_RETRY_MS = 300;
/** `HTMLMediaElement.HAVE_METADATA` — below this, `currentTime` cannot be set meaningfully. */
const HAVE_METADATA = 1;
/** Larger forward jumps than this between time ticks are seeks, not playback. */
const PLAYBACK_STEP_SECONDS = 1;

/*
  The stamp theme hides its control bar when the player is 200 px wide or narrower
  (`@container (inline-size <= 200px) { … media-control-bar { display: none } }`), and an
  entity page's asset cards are 181 px wide at 1440 px: they had no bar, no scrubber and
  no range marker. That rule lives in the theme's shadow root, which page CSS cannot
  reach, so the override is adopted into the same root. The same rule drops the
  timecode's margin to 10 px, which put it over the bar's left end; it gets the 30 px a
  wider card has. Adopted sheets are kept when the theme re-renders its template.
*/
const NARROW_STAMP_BAR_CSS = `@container (inline-size <= 200px) {
  media-controller.media-controller-stamp media-control-bar { display: block; }
  media-controller.media-controller-stamp .omakase-timecode-wrapper.omakase-timecode-with-progress-bar { margin-bottom: 30px; }
}`;
let narrowStampBarSheet: CSSStyleSheet | null | undefined;

function keepStampBarOnNarrowCards(container: HTMLElement | null) {
  const root = container?.querySelector('media-theme')?.shadowRoot;
  if (!root) return;
  if (narrowStampBarSheet === undefined) {
    try {
      narrowStampBarSheet = new CSSStyleSheet();
      narrowStampBarSheet.replaceSync(NARROW_STAMP_BAR_CSS);
    } catch {
      // No constructable stylesheets (an old engine or a test DOM): the theme's default.
      narrowStampBarSheet = null;
    }
  }
  const sheet = narrowStampBarSheet;
  if (!sheet || root.adoptedStyleSheets.includes(sheet)) return;
  root.adoptedStyleSheets = [...root.adoptedStyleSheets, sheet];
}

export interface CardVideoPlayerProps {
  /** Stable player identity; also the card-player slot id. */
  playerId: string;
  /** Playable URL (a file, or a TAMS source when `tams` is set). */
  url: string;
  /** The file's format, when known; skips the player's format probe. Files only. */
  fileFormat?: OmakaseFileFormat;
  /** Load `url` as TAMS. */
  tams?: TamsLoad;
  /**
   * For a TAMS load: the flow time, in seconds, of the asset's own time 0. `null` or
   * absent when unknown, which skips the cue and the range.
   */
  tamsOriginSeconds?: number | null;
  /**
   * fps (a number or an exact rational such as `"30000/1001"`). Omakase's progressive load
   * requires one and otherwise asks its prober, a large ranged read. Files only.
   */
  frameRate?: number | string;
  /** Filmstrip WebVTT for hover-scrub previews. */
  thumbnailVttUrl?: string;
  /** The still, kept up until the player is ready and cued, and shown on failure. */
  poster: ReactNode;
  /** Accessible name for the player region. */
  label: string;
  /** Seconds (asset time) to cue to once ready — a seek, never a play on its own. */
  cueSeconds?: number;
  /** The range to mark on the bar (asset time), or null for none. */
  range?: SearchMatchSpan | null;
  /**
   * Names a range that is not an interview: `search` ("Search match") or `segment`
   * ("Segment", the default). An interview range (`range.kind === 'interview'`) is always
   * labelled "Interview".
   */
  rangeKind?: 'search' | 'segment';
  /** An in-view preview must never be noisy; a moment armed by a press may be heard. */
  initialMuted?: boolean;
  /** Play once the cue has landed (a moment card, armed by an explicit press). */
  playOnCue?: boolean;
  /** Pause and return to the range start when playback crosses the range end. */
  stopAtRangeEnd?: boolean;
  /** Reports playback so the pool does not steal the slot from a playing card. */
  onPlayingChange: (playing: boolean) => void;
  /** Called when the media cannot play. */
  onFailed?: () => void;
  /** The caller could not resolve a playable URL; shows the poster. */
  resolveFailed?: boolean;
}

export function CardVideoPlayer({
  playerId,
  url,
  fileFormat,
  tams,
  tamsOriginSeconds,
  frameRate,
  thumbnailVttUrl,
  poster,
  label,
  cueSeconds,
  range = null,
  rangeKind = 'segment',
  initialMuted = true,
  playOnCue = false,
  stopAtRangeEnd = false,
  onPlayingChange,
  onFailed,
  resolveFailed = false,
}: CardVideoPlayerProps) {
  const { t } = useI18n(['assets', 'common']);

  const events = useMemo(
    () => ({
      // Failures the engine reports mid-playback; `error` below covers the load.
      onError: () => {
        onPlayingChange(false);
        onFailed?.();
      },
    }),
    [onPlayingChange, onFailed]
  );

  const {
    containerRef,
    isReady,
    error,
    state,
    controls,
    timeStore,
    progressBarHost,
    tamsMediaStartTime,
    mediaLoadId,
  } = useOmakasePlayer({
    url,
    fileFormat: tams ? undefined : fileFormat,
    tams,
    frameRate: tams ? undefined : frameRate,
    playerId,
    // The bar at the bottom of the card media, kept on a narrow card (see the header).
    theme: 'stamp',
    autoPlay: false,
    initialMuted,
    thumbnailVttUrl,
    // The embedded player's keyboard behaviour (see the header).
    keyboardShortcuts: 'focus',
    events,
  });

  // Asset time → player time. 0 for a file; for a TAMS load, known once the load reports
  // its media start; `null` while it is not (or never will be: no origin).
  const offset: number | null = tams
    ? tamsOriginSeconds != null && tamsMediaStartTime != null
      ? tamsOriginSeconds - tamsMediaStartTime
      : null
    : 0;
  const timeKnown = offset !== null;

  /*
    The cue, verified against the MEDIA ELEMENT and retried a bounded number of times.

    `controls.seek()` ALONE does not move this player, and that was measured rather than
    guessed: on a deployed interview page the element reported `readyState 4` and a full
    `seekable` range while `currentTime` stayed 0 after `controls.seek`, and assigning
    `video.currentTime` moved it at once. `controls.seek` is a silent no-op while the hook's
    player ref is unpopulated and `run()` swallows the observable's errors, so a dropped
    seek looks like a successful one, and the time store is written optimistically.

    So the cue does BOTH: `controls.seek` keeps the player's clock and controls in step,
    and `currentTime` on the element is what lands. It never fights the viewer: an element
    that has moved off the very start, or is playing, counts as settled. Attempts are
    capped and the timer is cleared on unmount.
  */
  const cueWanted =
    cueSeconds !== undefined && cueSeconds > 0 && !(tams && tamsOriginSeconds == null);
  const cueTarget = cueWanted && offset !== null ? cueSeconds + offset : undefined;
  const { duration } = state;
  const cueSettledRef = useRef(false);
  /*
    State as well as the ref, because the poster is held up until the cue lands: a cued
    player that revealed itself on `isReady` showed the opening frame and then jumped.
  */
  const [cueLanded, setCueLanded] = useState(!cueWanted);
  useEffect(() => {
    // A different cue or a different asset is a different question; ask it again.
    cueSettledRef.current = false;
  }, [cueSeconds, playerId]);
  // A TAMS load that is ready but reported no media start will never be cued; reveal it
  // rather than hold the poster up for good.
  // Clamped: a cue past a shorter proxy would seek beyond the end and show nothing.
  const clampedCue =
    cueTarget === undefined
      ? undefined
      : Math.max(
          0,
          Number.isFinite(duration) && duration > 0
            ? Math.min(cueTarget, Math.max(duration - 0.1, 0))
            : cueTarget
        );
  // A cue at the very start is where the player already is, so it is settled as soon as
  // the player is ready. Derived rather than set from the effect, which would re-render.
  const cueAtStart = clampedCue !== undefined && clampedCue < CUE_SETTLED_SECONDS;
  const settled =
    cueLanded || !cueWanted || (isReady && offset === null) || (isReady && cueAtStart);
  useEffect(() => {
    if (!isReady || clampedCue === undefined) return;
    if (cueSettledRef.current) return;
    const target = clampedCue;
    if (target < CUE_SETTLED_SECONDS) {
      cueSettledRef.current = true;
      return;
    }
    let attempts = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const apply = () => {
      if (cueSettledRef.current) return;
      const media = containerRef.current?.querySelector('video');
      if (media && (media.currentTime >= CUE_SETTLED_SECONDS || !media.paused)) {
        cueSettledRef.current = true;
        setCueLanded(true);
        return;
      }
      if (attempts >= CUE_MAX_ATTEMPTS) {
        cueSettledRef.current = true;
        // Reveal anyway: a player that never honours the seek must not stay hidden
        // behind its poster forever.
        setCueLanded(true);
        logger.debug('[CardVideoPlayer] cue did not take', { playerId, target, attempts });
        return;
      }
      attempts += 1;
      controls.seek(target);
      if (media && media.readyState >= HAVE_METADATA && media.seekable.length > 0) {
        media.currentTime = target;
      }
      timer = setTimeout(apply, CUE_RETRY_MS);
    };
    apply();
    return () => {
      if (timer) clearTimeout(timer);
    };
  }, [isReady, clampedCue, controls, containerRef, playerId]);

  // Play once the cue has landed, once per (player, cue): a moment card is armed by an
  // explicit press, so this is that press being honoured.
  const playedRef = useRef<string | null>(null);
  useEffect(() => {
    if (!playOnCue || !isReady || !settled) return;
    const key = `${playerId}:${cueSeconds ?? ''}`;
    if (playedRef.current === key) return;
    playedRef.current = key;
    controls.play();
  }, [playOnCue, isReady, settled, playerId, cueSeconds, controls]);

  // The range on the bar, in player time. A click seeks to the part's start.
  const rangeLabel =
    range?.kind === 'interview'
      ? t('PLAYER.INTERVIEW_RANGE')
      : range?.kind === 'story'
        ? t('PLAYER.STORY_RANGE')
        : rangeKind === 'search'
          ? t('PLAYER.SEARCH_MATCH')
          : t('PLAYER.SEGMENT_RANGE');
  const rangeOffset = offset ?? 0;
  const seekAssetTime = useCallback(
    (seconds: number) => controls.seek(Math.max(0, seconds + rangeOffset)),
    [controls, rangeOffset]
  );
  useLinkedRangeBar({
    progressHost: progressBarHost,
    span: range,
    label: rangeLabel,
    offsetSeconds: rangeOffset,
    enabled: isReady && timeKnown,
    mediaLoadId,
    onSeek: seekAssetTime,
    guestLabel: t('PLAYER.GUEST_JOINS'),
  });

  // Keep the bar on a card 200 px wide or narrower (see `keepStampBarOnNarrowCards`).
  useEffect(() => {
    if (isReady) keepStampBarOnNarrowCards(containerRef.current);
  }, [isReady, containerRef, mediaLoadId]);

  // Stop at the range end. Only when PLAYBACK carries the playhead across it (a small
  // forward step from before the end to at or past it), so a viewer who scrubs or seeks
  // beyond it is left where they put the playhead.
  const rangeStart = range?.startSeconds;
  const rangeEnd = range?.endSeconds;
  useEffect(() => {
    if (!stopAtRangeEnd || offset === null) return;
    if (rangeStart === undefined || rangeEnd === undefined || !(rangeEnd > rangeStart)) return;
    const start = rangeStart + offset;
    const end = rangeEnd + offset;
    return timeStore.subscribe((now, before) => {
      const step = now.currentTime - before.currentTime;
      if (
        before.currentTime < end &&
        now.currentTime >= end &&
        step > 0 &&
        step < PLAYBACK_STEP_SECONDS
      ) {
        controls.pause();
        controls.seek(Math.max(0, start));
      }
    });
  }, [stopAtRangeEnd, offset, rangeStart, rangeEnd, timeStore, controls]);

  // Pin the slot while playing so hovering another card cannot interrupt it.
  useEffect(() => {
    onPlayingChange(state.playing);
  }, [state.playing, onPlayingChange]);

  // A card that cannot play must not sit on the slot forever, and falls back to its poster.
  useEffect(() => {
    if (resolveFailed || error) onPlayingChange(false);
    if (error) onFailed?.();
  }, [resolveFailed, error, onPlayingChange, onFailed]);

  /*
    A drag on the scrubber must scrub. Cards on entity pages sit inside a router <Link>,
    and an <a> is draggable, so a press-and-drag that began on the scrubber started a
    native drag of the link instead: the playhead stayed where the press landed (measured
    on the interview page). The link drag is cancelled only when the press began in this
    player, so dragging the card from anywhere else still works.
  */
  const showPlayer = !(resolveFailed || error || !url);
  const rootRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const root = rootRef.current;
    if (!showPlayer || !root) return;
    let pressedInside = false;
    const onPressStart = () => {
      pressedInside = true;
    };
    const onPressEnd = () => {
      pressedInside = false;
    };
    const onDragStart = (event: DragEvent) => {
      if (pressedInside) event.preventDefault();
    };
    root.addEventListener('pointerdown', onPressStart);
    document.addEventListener('pointerup', onPressEnd, true);
    document.addEventListener('pointercancel', onPressEnd, true);
    document.addEventListener('dragstart', onDragStart, true);
    return () => {
      root.removeEventListener('pointerdown', onPressStart);
      document.removeEventListener('pointerup', onPressEnd, true);
      document.removeEventListener('pointercancel', onPressEnd, true);
      document.removeEventListener('dragstart', onDragStart, true);
    };
  }, [showPlayer]);

  if (!showPlayer) return <>{poster}</>;

  return (
    <div
      ref={rootRef}
      // Keys pressed in here belong to the player, not the card (CardRoot).
      data-card-player=""
      className="relative h-full w-full overflow-hidden"
      style={{ background: tokenVar(CARD_TOKENS.mediaBackground) }}
    >
      {/* The poster stays up until the chroming has rendered and the cue has landed. */}
      {(!isReady || !settled) && poster}
      <div
        id={playerId}
        ref={containerRef}
        aria-label={label}
        className="absolute inset-0 h-full w-full"
      />
    </div>
  );
}
