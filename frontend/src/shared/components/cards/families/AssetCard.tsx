/**
 * AssetCard — full asset card composer (vertical + horizontal).
 *
 * A thin arrangement of Card.* primitives:
 * - config (size/aspect/fields/orientation) from CardConfigContext
 * - selection bound to the global selectionStore (checkbox = plain toggle;
 *   modifier-aware press semantics live in the GRID's onPress), and only when
 *   the caller passes `selectable` — see the note in the component body
 * - actions resolved per card via the getActions prop
 *   (from useAssetCardActions — real mutations)
 *
 * Zero framer-motion. Entry animation belongs to the grid cell wrapper.
 */

import { clsx } from 'clsx';
import type { PressEvent } from 'react-aria';
import { useIsSelected, useSelectionActions } from '@/stores/selectionStore';
import {
  CardRoot,
  CardMedia,
  CardMetadata,
  CardActionBar,
  CardBadges,
  CardStatusChip,
  CardProgressBar,
  CardSelectionCheckbox,
  CardOverlay,
} from '../primitives';
import { MediaRenderer } from '../media/MediaRenderer';
import { useCardPlayerIsPlayingForItem } from '../media/activeCardPlayer';
import { useCardConfig } from '../context/CardConfigContext';
import { resolveVisibleFields } from '../fields/registry';
import { LivenessBadge } from '@/shared/components/live/LivenessBadge';
import { NotInStoreBadge } from '@/shared/components/live/NotInStoreBadge';
import type { AssetCardData, CardAction, CardSize } from '../types';

/** Horizontal media box widths per size. */
const HORIZONTAL_MEDIA_WIDTH: Record<CardSize, string> = {
  small: 'w-24',
  medium: 'w-32',
  large: 'w-44',
};

export interface AssetCardProps {
  data: AssetCardData;
  /** Resolved-action factory from useAssetCardActions().getActions. */
  getActions?: (data: AssetCardData) => CardAction[];
  /** Grid-supplied press handler (open / range-selection semantics). */
  onPress?: (e: PressEvent) => void;
  /** Renders the selection checkbox bound to the global selectionStore. */
  selectable?: boolean;
  className?: string;
}

export function AssetCard({ data, getActions, onPress, selectable, className }: AssetCardProps) {
  const config = useCardConfig();
  /*
    The ring follows `selectable`, not the store alone.

    `useIsSelected` is global, so a card embedded on a surface that offers no
    selection control used to paint a selection ring purely because that asset
    happened to be selected on the assets page — visible on the dashboard
    widgets and on any other embedded grid. Selection state a reader cannot
    change, and did not set here, is noise at best and a wrong answer at worst.

    The hook is still called unconditionally (rules of hooks); only its
    application is gated.
  */
  const globallySelected = useIsSelected(data.id);
  const isSelected = selectable ? globallySelected : false;
  const { toggle } = useSelectionActions();

  /*
    While THIS card's media player is playing, a plain press is not "open me".

    The media wrapper already stops pointer/press propagation, so clicking the
    player's own transport was never the problem. The problem is the rest of the
    card: the metadata rows, the padding, the letterbox margins around a `contain`
    thumbnail. Those are card surface, they navigate, and once the player is
    running they surround a moving video the reader is watching — so an
    ordinary-feeling click somewhere near the video threw the page away.

    Only PLAIN presses are suppressed. A modifier press still reaches the grid,
    because shift/meta/ctrl mean range- and toggle-selection, which the grid owns
    and which has nothing to do with playback; swallowing those would trade one
    surprise for another. The Details action stays the deliberate route to the
    asset detail page, and the selection checkbox stays the deliberate route to
    selection, so nothing becomes unreachable.
  */
  const playerIsPlaying = useCardPlayerIsPlayingForItem(data.id);
  const handlePress = (e: PressEvent) => {
    if (playerIsPlaying && !e.shiftKey && !e.metaKey && !e.ctrlKey) return;
    onPress?.(e);
  };
  // Kept `undefined` when the caller passed nothing, because CardRoot derives
  // both its tab stop and its focus ring from `Boolean(onPress)` — handing it a
  // function unconditionally would make every read-only card a dead tab stop.
  const pressHandler = onPress ? handlePress : undefined;

  const fields = resolveVisibleFields(config.visibleFields, data.type);
  const actions = getActions && config.interactionMode === 'full' ? getActions(data) : [];
  const horizontal = config.orientation === 'horizontal';
  // A live source still growing (live, or stalled waiting for media) is badged; a
  // complete one plays on demand like any other asset.
  const liveness =
    data.liveness === 'live' || data.liveness === 'stalled' ? data.liveness : undefined;

  const media = (
    <CardMedia
      aspectRatio={horizontal ? undefined : config.aspectRatio}
      letterboxSrc={config.thumbnailScale === 'fit' ? data.thumbnail : undefined}
      className={clsx(horizontal && 'h-full')}
    >
      <MediaRenderer data={data} size={config.size} thumbnailScale={config.thumbnailScale} />
      <CardOverlay />
      {/* Badges overlay the TOP-CENTER of the media — the corners host
          interactive slots (status/selection top-left, the stamp player's
          own controls like mute), so the middle is the safe overlay spot. */}
      {!horizontal && (
        <CardBadges placement="overlay-center" badges={[data.fileType, data.duration ?? '']} />
      )}
      <CardStatusChip
        status={data.status}
        storageStatus={data.storageStatus}
        className={selectable ? 'left-9' : undefined}
      />
      {(liveness || data.notInStore) && !horizontal && (
        <div className="pointer-events-none absolute bottom-2 left-2 z-10 flex items-center gap-1">
          {liveness && <LivenessBadge liveness={liveness} size="xs" />}
          {data.notInStore && <NotInStoreBadge size="xs" />}
        </div>
      )}
      {selectable && (
        <CardSelectionCheckbox
          name={data.filename}
          isSelected={isSelected}
          onChange={() => toggle(data.id)}
        />
      )}
    </CardMedia>
  );

  if (horizontal) {
    return (
      <CardRoot
        aria-label={data.filename}
        onPress={pressHandler}
        isSelected={isSelected}
        className={clsx('!flex-row', className)}
        data-testid="asset-card"
      >
        <div className={clsx('shrink-0 self-stretch', HORIZONTAL_MEDIA_WIDTH[config.size])}>
          {media}
        </div>
        <div className="flex min-w-0 flex-1 flex-col">
          <CardProgressBar progress={data.progress} />
          {/* Horizontal media is too narrow for overlays — badges go inline. */}
          <CardBadges placement="inline" badges={[data.fileType, data.duration ?? '']} />
          {(liveness || data.notInStore) && (
            <div className="mx-2 flex items-center gap-1 self-start">
              {liveness && <LivenessBadge liveness={liveness} size="xs" />}
              {data.notInStore && <NotInStoreBadge size="xs" />}
            </div>
          )}
          {config.showMetadata && (
            <CardMetadata data={data} fields={fields} size={config.size} className="flex-1" />
          )}
          {actions.length > 0 && <CardActionBar data={data} actions={actions} alwaysVisible />}
        </div>
      </CardRoot>
    );
  }

  return (
    <CardRoot
      aria-label={data.filename}
      onPress={pressHandler}
      isSelected={isSelected}
      fillHeight={false}
      className={clsx('self-start', className)}
      data-testid="asset-card"
    >
      {media}
      <CardProgressBar progress={data.progress} />
      {config.showMetadata && <CardMetadata data={data} fields={fields} size={config.size} />}
      {actions.length > 0 && (
        <CardActionBar data={data} actions={actions} alwaysVisible className="mt-auto" />
      )}
    </CardRoot>
  );
}
