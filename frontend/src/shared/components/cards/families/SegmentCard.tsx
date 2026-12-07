/**
 * One timeline MOMENT as a card: poster on top, text below, so a blended page of assets
 * and moments reads as one grid.
 *
 * Blended results must render in `VirtualCardGrid`, not `VirtualCardList` — the list uses
 * fixed row heights with no measurement, which a 16:9 poster does not fit. The grid's
 * estimate works because `CardMedia` locks the aspect ratio, so an image load never
 * changes the box.
 *
 * The poster is the filmstrip frame NEAREST the in point, not necessarily the moment's
 * first frame; cues are a second apart. The in/out points are shown over the frame.
 *
 * Actions operate on the OWNING ASSET — there is no detail page for a 4-second interval,
 * nothing to download but the asset. Its card data is built here from the fields a moment
 * row denormalises, so the bar needs no extra fetch.
 *
 * Not selectable: a checkbox keyed on the owning asset id would silently select the whole
 * asset.
 */

import { clsx } from 'clsx';
import { useCallback, useMemo, useState, type MouseEvent, type PointerEvent } from 'react';
import { Film, Layers, Play } from 'lucide-react';
import type { PressEvent } from 'react-aria';
import { useI18n } from '@/i18n';
import { formatMediaPosition, type FrameRate } from '@/shared/utils/timecode';
import { CardActionBar, CardBadges, CardMedia, CardMetadata, CardRoot } from '../primitives';
import { resolveVisibleFields } from '../fields/registry';
import { preloadOmakasePlayer } from '@/shared/player';
import { cardPlayerIds, useCardPlayerIsPlayingForItem } from '../media/activeCardPlayer';
import { useCardPlayerSlot } from '../media/useCardPlayerSlot';
import { useCardConfig } from '../context/CardConfigContext';
import { CARD_TOKENS, tokenVar } from '../tokens';
import { SegmentPreview } from './SegmentPreview';
import type { AssetCardData, SegmentCardAction, SegmentCardData } from '../types';

export interface SegmentCardProps {
  data: SegmentCardData;
  /** The frame to draw, resolved from the owning asset's filmstrip. */
  posterUrl?: string;
  /**
   * Resolved-action factory for a SEGMENT: `useAssetCardActions().getSegmentActions`.
   *
   * Called with the moment's own card data; the actions act on the asset-segment ref the
   * card stands for, so "add to bin" adds the moment, not its 55-minute parent. Omit it
   * and the card renders no bottom row at all, which is what embedded surfaces without
   * mutation wiring want.
   */
  getSegmentActions?: (data: SegmentCardData) => SegmentCardAction[];
  /**
   * The filmstrip WebVTT the poster frame came from.
   *
   * Handed to the player as its hover-scrub track. The card already fetched and
   * cached this to choose the poster, so passing it through costs nothing and the
   * alternative is a progress bar with no previews.
   */
  thumbnailVttUrl?: string;
  /** The owning asset's timebase. Absent ⇒ positions render as media time. */
  frameRate?: FrameRate;
  /**
   * Whether this moment's asset can be played at all (a timed video).
   *
   * Separate from {@link mediaUrl} because the URL is resolved LAZILY: a results
   * page of 24 moments should not resolve 24 proxies for playback nobody asked
   * for. So the button's presence is decided by the asset KIND, which the search
   * row already carries, and the URL is fetched when the user presses it.
   */
  canPlay?: boolean;
  /**
   * Playable proxy URL for the owning asset, once resolved.
   *
   * The card plays the ASSET's proxy seeked to this moment, because a segment has
   * no media of its own — there is no per-moment clip to fetch.
   */
  mediaUrl?: string;
  /**
   * The proxy's file format (`"mp4"`), resolved with {@link mediaUrl}. Told to the player
   * so it does not probe the bytes for it — see `canSkipMetadataResolution`.
   */
  mediaFormat?: string;
  /**
   * Set when {@link mediaUrl} is a live-source asset's TAMS source: the flow time of the
   * asset's time 0, so the moment plays as TAMS from its own in point.
   */
  mediaTamsOriginSeconds?: number;
  /** Called when the user asks to play, so the container can resolve the proxy. */
  onRequestPlay?: () => void;
  onPress?: (e: PressEvent) => void;
  className?: string;
}

/**
 * Humanize a governed namespace for display: `audio.speaker-turns` → `Speaker turns`.
 *
 * Derived rather than mapped through i18n keys because the namespace set is open —
 * a connector can register a new lane, and a hardcoded label map would show a
 * blank chip for exactly the lanes nobody has seen before.
 */
export function namespaceLabel(namespace: string | undefined): string {
  if (!namespace) return '';
  const leaf = namespace.split('.').pop() ?? namespace;
  const words = leaf.replace(/[-_]/g, ' ');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/**
 * A moment's speaker chip. A diarizer label (`SPEAKER_00`, `speaker_1`, `spk_2`) is
 * zero-based and means nothing to a reader, so it is numbered from one; any other value
 * (a name another producer stored) is shown as written.
 */
function speakerChip(
  raw: string,
  numbered: (number: number) => string,
  named: (speaker: string) => string
): string {
  const trimmed = raw.trim();
  const match = /^(?:speaker|spk)[_\s-]?(\d+)$/i.exec(trimmed);
  return match ? numbered(Number(match[1]) + 1) : named(trimmed);
}

const TEXT_SIZE = { small: 'text-xs', medium: 'text-sm', large: 'text-sm' } as const;

export function SegmentCard({
  data,
  posterUrl,
  thumbnailVttUrl,
  frameRate,
  canPlay: playable = false,
  mediaUrl,
  mediaFormat,
  mediaTamsOriginSeconds,
  onRequestPlay,
  getSegmentActions,
  onPress,
  className,
}: SegmentCardProps) {
  const { t } = useI18n(['search']);
  const config = useCardConfig();

  //
  // The poster is what the card shows by default; the player is mounted only when
  // the user asks for it AND this card holds a place in the preview pool. Both gates
  // matter: `useCardPlayerSlot` is what keeps a scrolled grid from arming a decode
  // pipeline per visible card, and `armed` is what keeps mere visibility
  // from starting audio nobody asked to hear.
  const previewId = cardPlayerIds.segment(data.id);
  const { wrapperRef, shouldMountPlayer, slotProps, setPlaying } = useCardPlayerSlot(previewId);
  const [armed, setArmed] = useState(false);
  const [previewFailed, setPreviewFailed] = useState(false);
  const canPlay = playable && !previewFailed;
  // Armed but not yet resolved keeps the POSTER up rather than mounting an empty
  // player: a `<video>` with no src is a black box that looks like a failure.
  const showPlayer = canPlay && armed && Boolean(mediaUrl) && shouldMountPlayer;

  // Media interactions belong to the media, never to the card's open handling —
  // otherwise pressing play would also navigate away to the asset page.
  const stop = (event: PointerEvent | MouseEvent) => {
    event.stopPropagation();
  };

  /**
   * Warm the player module on the first sign of intent — hover or focus.
   *
   * Not on mount, and not inside the player. On mount would download ~1 MB gzip
   * for every playable card on a results page the user may never play anything
   * from; inside the player is too late, because by then the press has already
   * happened and the module is already loading. Hover is where the cost is
   * justified and the latency still hideable. Idempotent — the loader caches its
   * own promise.
   */
  const warmPlayer = useCallback(() => {
    if (canPlay) preloadOmakasePlayer();
  }, [canPlay]);

  /*
    While this moment is playing, a plain press is not "open the asset".

    Same defect, same reasoning as `AssetCard`: the media area stops its own
    pointer events, but the text block, the padding and the badge rows are
    `CardRoot` surface that navigates, and once the preview is running they
    surround a moving picture. Here it is worse than on an asset card, because the
    audio IS the reason the row matched — so the accidental click throws away the
    exact thing the reader was listening to.

    Unconditional early return rather than `AssetCard`'s modifier carve-out,
    because a moment is deliberately NOT selectable (see the module docstring), so
    there is no shift/meta meaning to preserve here. `ContentResultList` already
    passes a plain open handler for the same reason.
  */
  const isPlaying = useCardPlayerIsPlayingForItem(data.id);
  const pressHandler = onPress
    ? (event: PressEvent) => {
        if (isPlaying) return;
        onPress(event);
      }
    : undefined;

  /*
    The owning asset as an asset card would show it — what the reader's Fields selection
    renders from on a moment card. The search route attaches its facts (`data.asset`).
  */
  const owningAsset: AssetCardData = useMemo(
    () => ({
      // The search route attaches the asset's card facts when it could read them; without
      // them the dates and size are genuinely unknown and stay empty rather than invented.
      ...(data.asset ?? {}),
      id: data.assetId,
      filename: data.assetTitle || data.asset?.filename || data.assetId,
      fileType: data.asset?.fileType ?? data.assetType ?? '',
      dateCreated: data.asset?.dateCreated ?? '',
      dateModified: data.asset?.dateModified ?? '',
      type: (data.asset?.type ?? data.assetType) as AssetCardData['type'],
      thumbnail: posterUrl,
      tags: data.asset?.tags ?? [],
    }),
    [data.asset, data.assetId, data.assetTitle, data.assetType, posterUrl]
  );
  // The reader's Fields selection, as an asset card renders it — minus the filename, which a
  // moment card already shows as the owning asset's title line.
  const assetFields = resolveVisibleFields(config.visibleFields, owningAsset.type).filter(
    (field) => field.id !== 'filename'
  );
  const actions = getSegmentActions ? getSegmentActions(data) : [];

  const text = data.text ?? '';
  const title = data.assetTitle || data.assetId;
  const hasInterval = data.startMs != null;

  // SMPTE for video, millisecond media time for audio or unprobed video. Never a
  // guessed rate: `formatMediaPosition` falls back to a format that needs none.
  const inPoint = formatMediaPosition(data.startMs, frameRate);
  const outPoint = formatMediaPosition(data.endMs ?? data.startMs, frameRate);

  const confidence =
    data.confidence != null && Number.isFinite(data.confidence)
      ? `${Math.round(data.confidence * 100)}%`
      : null;

  const lanes = data.contributingNamespaces?.length
    ? data.contributingNamespaces
    : data.namespace
      ? [data.namespace]
      : [];

  // One list, so the badge slot decides spacing and wrapping rather than each
  // chip carrying its own layout classes. `CardBadges` drops empties itself.
  const inlineBadges = [
    ...lanes.map(namespaceLabel),
    // A provider-scoped label (`SPEAKER_02`), never a resolved person. A diarizer's
    // zero-based label reads as "Speaker 3", the way the asset's transcript numbers it.
    data.speaker
      ? speakerChip(
          data.speaker,
          (number) => t('RESULTS.SPEAKER_NUMBER', { number }),
          (speaker) => t('RESULTS.SPEAKER', { speaker })
        )
      : '',
    confidence ?? '',
  ];

  return (
    <CardRoot
      // The accessible name leads with the timecode: a screen-reader user scanning
      // a blended grid needs to know this is a moment before they hear the text.
      aria-label={
        hasInterval
          ? t('RESULTS.MOMENT_LABEL', { timecode: `${inPoint} – ${outPoint}`, title })
          : text || title
      }
      onPress={pressHandler}
      className={clsx('gap-0', className)}
      data-testid="segment-result-card"
    >
      {/* Aspect ratio comes from the shared card config, exactly as `AssetCard`
          takes it, so an asset card and a moment card in the same grid are the same
          shape. Forcing 16:9 here would give the grid two row heights to measure and
          make the interleaved order look like a layout bug. */}
      <CardMedia aspectRatio={config.aspectRatio} letterboxSrc={posterUrl}>
        {/* The slot wrapper is what the pool observes for visibility, so it has to
            be the element that owns the media area — not a child of the player,
            which does not exist until the card is armed. */}
        <div
          ref={wrapperRef}
          className="relative h-full w-full overflow-hidden"
          onPointerEnter={() => {
            slotProps.onPointerEnter();
            warmPlayer();
          }}
          onFocus={() => {
            slotProps.onFocus();
            warmPlayer();
          }}
          // While the player is up, a press on its controls (play, the scrubber, the range
          // marker) belongs to the player: handled there first, then stopped here so it
          // never reaches `CardRoot`'s `onPress` or an ancestor link. Bubble phase, so the
          // player has already seen it; nothing is laid over the player to do this.
          onPointerDown={showPlayer ? stop : undefined}
          onPointerUp={showPlayer ? stop : undefined}
          onMouseDown={showPlayer ? stop : undefined}
          onClick={
            showPlayer
              ? (event) => {
                  event.stopPropagation();
                  event.preventDefault();
                }
              : undefined
          }
        >
          {showPlayer ? (
            <SegmentPreview
              playerId={previewId}
              src={mediaUrl as string}
              format={mediaFormat}
              tamsOriginSeconds={mediaTamsOriginSeconds}
              startMs={data.startMs}
              endMs={data.endMs}
              frameRate={frameRate}
              posterUrl={posterUrl}
              thumbnailVttUrl={thumbnailVttUrl}
              label={
                hasInterval
                  ? t('RESULTS.MOMENT_LABEL', { timecode: `${inPoint} – ${outPoint}`, title })
                  : title
              }
              onPlayingChange={setPlaying}
              onFailed={() => {
                // A proxy that will not decode falls back to the poster for good,
                // rather than re-arming into the same failure on the next hover.
                setPreviewFailed(true);
                setArmed(false);
              }}
            />
          ) : posterUrl ? (
            <img
              src={posterUrl}
              // Decorative: the card's accessible name already carries the timecode
              // and the asset title, and "frame at 00:00:17:00" adds nothing a
              // screen reader user can act on.
              alt=""
              aria-hidden="true"
              loading="lazy"
              decoding="async"
              draggable={false}
              className="h-full w-full object-cover"
            />
          ) : (
            // No filmstrip: audio, images, and anything ingested without a
            // transcode. An icon placeholder rather than the OWNING ASSET's poster,
            // which would show the same frame on every moment of that asset and
            // imply each one looks like the opening shot.
            <div
              className="flex h-full w-full items-center justify-center"
              style={{ background: tokenVar(CARD_TOKENS.mediaPlaceholder) }}
            >
              <Film aria-hidden="true" className="h-8 w-8 text-text-tertiary" />
            </div>
          )}
        </div>

        {/* Play affordance — an explicit button, not hover-to-play.
            
            Hover arming a muted thumbnail is fine on an asset card; here the audio
            is the reason the row matched, so starting it on a mouse passing over the
            grid would be sound nobody asked for. The button also gives the keyboard
            a way in that hover never has. */}
        {canPlay && !showPlayer && (
          <button
            type="button"
            aria-label={t('RESULTS.PLAY_FROM', { timecode: inPoint })}
            className="absolute inset-0 flex items-center justify-center opacity-0 transition-opacity duration-200 focus-visible:opacity-100 group-hover:opacity-100"
            onPointerDown={(event) => {
              // A hard claim: a press is deliberate, so it may take the slot from
              // another card that is already playing.
              slotProps.onPointerDown();
              stop(event);
            }}
            onPointerUp={stop}
            onMouseDown={stop}
            onClick={(event) => {
              stop(event);
              setArmed(true);
              // Resolving the proxy starts HERE, not on render — see `canPlay`.
              onRequestPlay?.();
            }}
          >
            <span
              className="flex h-11 w-11 items-center justify-center rounded-full backdrop-blur-sm"
              style={{
                background: tokenVar(CARD_TOKENS.badgeBackground),
                color: tokenVar(CARD_TOKENS.badgeText),
              }}
            >
              <Play aria-hidden="true" className="ml-0.5 h-5 w-5" />
            </span>
          </button>
        )}

        {/* In/out points over the frame, through the card system's own overlay
            badge slot — it carries the badge tokens, so the timecode stays readable
            on a bright frame in either theme. A bespoke gradient with `text-white`
            would be a hardcoded palette value that only happens to work on dark
            posters.

            `overlay` (top-right) rather than the bottom edge: the stamp chroming
            puts its own floating controls along the bottom, and the top-left corner
            is where status/selection live on every other card.

            Hidden once the player is up — the chroming shows its own frame-accurate
            readout, and two time displays disagreeing by a rounding is worse than
            either alone. */}
        {hasInterval && !showPlayer && (
          <CardBadges
            // One "in → out" chip: two loose timecodes read as two unrelated labels.
            badges={[
              data.endMs != null && data.endMs !== data.startMs
                ? `${inPoint} → ${outPoint}`
                : inPoint,
            ]}
            placement="overlay"
            className="font-mono tabular-nums"
          />
        )}
      </CardMedia>

      <div className="flex min-w-0 flex-1 flex-col gap-1 p-3">
        {/* The matched text. Clamped because a coalesced unit is a paragraph and an
            un-clamped card would make every grid row a different height. */}
        {text && (
          <p className={clsx('line-clamp-3 text-[var(--color-text)]', TEXT_SIZE[config.size])}>
            {text}
          </p>
        )}

        {/* Which asset this moment is in — denormalised onto the segment document,
            so saying it needs no join. */}
        <p className="mt-auto truncate text-xs text-text-secondary">{title}</p>

        {/* The owning asset's fields the reader selected (size, dimensions, duration, dates,
            tags), with the same omit-empty rule an asset card applies. */}
        {data.asset && config.showMetadata && assetFields.length > 0 && (
          <CardMetadata
            data={owningAsset}
            fields={assetFields}
            size={config.size}
            className="p-0"
          />
        )}

        <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-text-tertiary">
          {data.merged && (
            // Why this is ONE card and not several: two lanes agreeing that
            // something happens here is a stronger signal than one. This keeps its
            // own element rather than joining the badge row below: it is the only
            // one carrying an icon and the primary accent, because it is a claim
            // about the result rather than a label on it.
            <span className="inline-flex items-center gap-1 rounded bg-[var(--color-primary)]/15 px-1.5 py-0.5 text-[var(--color-primary)]">
              <Layers aria-hidden="true" className="h-3 w-3" />
              {t('RESULTS.MERGED_MOMENT', { count: data.contributorCount ?? 0 })}
            </span>
          )}
        </div>

        {/* Lane, speaker and confidence through the shared badge slot. It carries
            the card badge tokens, so they stay readable in either theme — the
            `bg-white/5` this replaced was a hardcoded palette value, and the card
            system already owns this decision. */}
        <CardBadges badges={inlineBadges} placement="inline" className="px-0 pt-0" />
      </div>

      {/* The same bottom row an asset card has — inline icons around the centered
          "Details" button. `alwaysVisible` because the moment grid is the surface a
          reader is scanning to decide where to go, and a Details button that only
          appears on hover is not discoverable on a touch pointer at all. */}
      {actions.length > 0 && (
        <CardActionBar data={data} actions={actions} alwaysVisible className="mt-auto" />
      )}
    </CardRoot>
  );
}
