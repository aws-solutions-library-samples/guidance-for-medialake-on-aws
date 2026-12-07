/**
 * A still by default; the shared card player (`CardVideoPlayer`, Omakase's `stamp` theme)
 * once the reader points at or focuses the card (and it holds a pool place) — see
 * `useCardPlayerSlot`. Its control bar sits at the bottom of the card's media area, at full
 * card width, and carries the card's time range (`cueSeconds`–`cueEndSeconds`, or an
 * interview's parts) as a marker.
 *
 * The still is the frame `poster_frame_seconds` into the video, looked up from the asset's
 * filmstrip, falling back to the asset's own thumbnail and then to the player's first frame
 * (`useAssetPoster`). A card that carries its own time (`cueSeconds`: a search moment, an
 * entity's key art) already has the right frame from whoever produced it and is left alone.
 *
 * The player surface stops pointer/press propagation, so media clicks do not reach
 * the card's open/selection handling.
 */

import { useMemo, type MouseEvent, type PointerEvent, type ReactNode } from 'react';
import { VideoIcon } from 'lucide-react';
import { useI18n } from '@/i18n';
import { preloadOmakasePlayer } from '@/shared/player';
import { useAssetPlayback } from '@/features/asset-detail/api/playback';
import { toOmakaseFileFormat } from '@/shared/player/fileFormat';
import { searchMatchSpan, type SearchMatchSpan } from '@/shared/player/searchMatchBar';
import { CARD_TOKENS, tokenVar } from '../../tokens';
import { cardPlayerIds } from '../activeCardPlayer';
import { useCardPlayerSlot } from '../useCardPlayerSlot';
import { useAssetPoster } from '@/shared/media/useAssetPoster';
import { CardThumbnail } from './CardThumbnail';
import type { CardMediaRendererProps } from '../registry';
import { EmbeddedCardPlayer } from './EmbeddedCardPlayer';
import { CardVideoPlayer } from './CardVideoPlayer';

/** Poster image (or placeholder) shown when the player isn't active. */
function VideoPoster({
  thumbnail,
  label,
  objectFit,
  iconSize,
}: {
  thumbnail?: string;
  label: string;
  objectFit: 'contain' | 'cover';
  iconSize: number;
}) {
  const placeholder = (
    <div
      className="absolute inset-0 flex h-full w-full items-center justify-center"
      style={{ background: tokenVar(CARD_TOKENS.mediaPlaceholder) }}
    >
      <VideoIcon
        size={iconSize}
        style={{ color: tokenVar(CARD_TOKENS.mediaIcon) }}
        aria-hidden="true"
      />
    </div>
  );
  if (thumbnail) {
    return (
      <CardThumbnail
        src={thumbnail}
        alt={label}
        className="absolute inset-0 h-full w-full"
        objectFit={objectFit}
        fallback={placeholder}
      />
    );
  }
  return placeholder;
}

/**
 * An asset card's playback resolved into the shared card player. Mounted only once a
 * player arms, so the resolve runs for armed cards only, and skipped when the transform
 * layer already gave a playable URL.
 *
 * `useAssetPlayback` rather than `useAssetPlaybackUrl`: the two share ONE cache entry, and
 * the whole resolution carries the `format` the platform recorded for these bytes, so the
 * player never has to probe for it — see `shared/player/fileFormat.ts` for why probing is
 * the thing that renders a black card.
 */
function AssetCardVideoPlayer({
  data,
  playerId,
  poster,
  label,
  cueSeconds,
  range,
  onPlayingChange,
}: {
  data: CardMediaRendererProps['data'];
  playerId: string;
  poster: ReactNode;
  label: string;
  cueSeconds?: number;
  range: SearchMatchSpan | null;
  onPlayingChange: (playing: boolean) => void;
}) {
  const directUrl = data.mediaUrl;
  const { data: playback, isError: isResolveError } = useAssetPlayback(
    directUrl ? undefined : data.id,
    undefined,
    { tams: true }
  );
  // A live-source asset resolves to its TAMS source (see `resolvePlayback`), played as
  // TAMS over what its descriptor names; anything else is a file.
  const source = directUrl ? undefined : playback?.source;
  return (
    <CardVideoPlayer
      playerId={playerId}
      url={directUrl || playback?.url || ''}
      fileFormat={source ? undefined : toOmakaseFileFormat(playback?.format)}
      tams={source?.load}
      tamsOriginSeconds={source?.originSeconds ?? null}
      /*
        Supplied whenever the card data knows it, because Omakase's progressive load
        REQUIRES a frame rate: with none, the library asks its prober, and an empty answer
        fails the load ("Could not infer frame rate and none was provided"), leaving the
        card on its poster. Inference is a packet scan over signed CloudFront, so leaving it
        to the prober makes a preview contingent on a large ranged read. `undefined` keeps
        the prober for surfaces whose data has no rate.
      */
      frameRate={data.frameRate}
      poster={poster}
      label={label}
      cueSeconds={cueSeconds}
      range={range}
      rangeKind="segment"
      onPlayingChange={onPlayingChange}
      resolveFailed={isResolveError}
    />
  );
}

export function VideoRenderer({
  data,
  size,
  thumbnailScale,
  armOn,
  player = 'preview',
}: CardMediaRendererProps) {
  const { t } = useI18n('common');
  const label = data.filename || t('MEDIA_TYPES.VIDEO');
  const objectFit = thumbnailScale === 'fit' ? ('contain' as const) : ('cover' as const);
  const iconSize = size === 'small' ? 32 : size === 'medium' ? 48 : 56;

  // Identity for the preview pool. Derived from the asset so the same card keeps
  // its slot across re-renders; `useId` is unnecessary because the pool only ever
  // needs to tell cards apart, and two cards for one asset would share correctly.
  const previewId = useMemo(() => cardPlayerIds.video(data.id), [data.id]);

  // Bounds the preview pool and releases on scroll-away. Video cards arm on hover or focus by
  // default: a player is an engine, and building one under every card on a page is what made
  // grids slow. A surface that wants otherwise passes `armOn`.
  const { wrapperRef, shouldMountPlayer, inView, slotProps, setPlaying } = useCardPlayerSlot(
    previewId,
    { armOn: armOn ?? 'hover' }
  );

  // The still. Looked up only for a card the reader can (nearly) see, and only when the card
  // does not already carry its own time.
  const timeCoded = data.cueSeconds !== undefined && data.cueSeconds > 0;
  const poster = useAssetPoster({
    assetId: data.id,
    thumbnail: data.thumbnail,
    enabled: inView && !timeCoded,
  });
  const posterUrl = timeCoded ? data.thumbnail : poster.url;
  // Cue the player to where the still is from, so arming it continues from the picture the
  // reader was looking at instead of jumping. No frame found → no cue → the file's start.
  const cueSeconds = timeCoded ? data.cueSeconds : poster.frameAtSeconds;
  // The card's time range, marked on the player's bar: an interview's parts, else the
  // span the card stands for. Null without an end.
  // An interview cued at its guest's first turn still marks its lead-in, with the guest
  // joins mark; a story's range is labelled as a story.
  const range = useMemo(
    () =>
      searchMatchSpan(data.cueSeconds, data.cueEndSeconds, data.cueParts, {
        rangeStartSeconds: data.cueRangeStartSeconds,
        guestJoinsSeconds: data.cueGuestSeconds,
        kind: data.cueRangeKind,
      }),
    [
      data.cueSeconds,
      data.cueEndSeconds,
      data.cueParts,
      data.cueRangeStartSeconds,
      data.cueGuestSeconds,
      data.cueRangeKind,
    ]
  );

  // The player module (JS + CSS, ~1MB gzip) is warmed on the first sign of intent — not at idle
  // on every card, which put that download and its evaluation on the page-load path for
  // players most visits never arm.
  const warmOnIntent = () => preloadOmakasePlayer();

  // Player interactions must never reach the card's press/navigation. Two distinct
  // jobs, and BOTH are load-bearing here:
  // - stopPropagation stops the press from bubbling to CardRoot's `onPress` (the
  //   /assets card, which has no anchor).
  // - preventDefault stops the NATIVE navigation of an ANCESTOR `<a>` — the entity
  //   detail view wraps this tile in a router `<Link>`, so a plain click on the play
  //   button was following the href to the asset detail page. stopPropagation alone
  //   never prevents a native default, so hitting play navigated away (live report).
  //   Clicks OUTSIDE this player region are untouched, so the rest of the card still
  //   navigates — which is the intended split (control the player, click elsewhere to open).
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
      // Keys pressed in here belong to the player, not the card (CardRoot).
      data-card-player=""
      className="relative h-full w-full overflow-hidden"
      style={{ background: tokenVar(CARD_TOKENS.mediaBackground) }}
      role="img"
      aria-label={label}
      onPointerEnter={() => {
        warmOnIntent();
        slotProps.onPointerEnter();
      }}
      onPointerLeave={slotProps.onPointerLeave}
      onFocus={() => {
        warmOnIntent();
        slotProps.onFocus();
      }}
      onPointerDown={(e) => {
        slotProps.onPointerDown();
        stop(e);
      }}
      onPointerUp={stop}
      onClick={stopClick}
      onMouseDown={stop}
    >
      {shouldMountPlayer && player === 'full' ? (
        // The asset page's player (default theme), for the feature-size entity hero only:
        // that box is 16:9, so its bar is at the box bottom. Every card uses the card
        // player below.
        <EmbeddedCardPlayer
          data={data}
          startSeconds={cueSeconds}
          onPlayingChange={setPlaying}
          poster={
            <VideoPoster
              thumbnail={posterUrl}
              label={label}
              objectFit={objectFit}
              iconSize={iconSize}
            />
          }
        />
      ) : shouldMountPlayer ? (
        <AssetCardVideoPlayer
          data={data}
          playerId={previewId}
          poster={
            <VideoPoster
              thumbnail={posterUrl}
              label={label}
              objectFit={objectFit}
              iconSize={iconSize}
            />
          }
          label={label}
          cueSeconds={cueSeconds}
          range={range}
          onPlayingChange={setPlaying}
        />
      ) : (
        <VideoPoster
          thumbnail={posterUrl}
          label={label}
          objectFit={objectFit}
          iconSize={iconSize}
        />
      )}
    </div>
  );
}
