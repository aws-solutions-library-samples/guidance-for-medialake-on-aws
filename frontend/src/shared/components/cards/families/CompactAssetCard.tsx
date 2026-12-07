/**
 * CompactAssetCard — fluid-width asset card for widgets, pickers, bins
 * and agent output.
 *
 * Density ('compact' | 'comfortable') and interactionMode ('full' |
 * 'minimal') come from CardConfigContext. Minimal mode suppresses the
 * action bar and selection — press = open only.
 */

import { clsx } from 'clsx';
import type { ReactNode } from 'react';
import type { PressEvent } from 'react-aria';
import { useIsSelected, useSelectionActions } from '@/stores/selectionStore';
import {
  CardRoot,
  CardMedia,
  CardActionBar,
  CardStatusChip,
  CardProgressBar,
  CardSelectionCheckbox,
  CardOverlay,
} from '../primitives';
import type { CardPlayerArmOn } from '../media/useCardPlayerSlot';
import { MediaRenderer } from '../media/MediaRenderer';
import { useCardConfig } from '../context/CardConfigContext';
import type { AssetCardData, CardAction } from '../types';

export interface CompactAssetCardProps {
  data: AssetCardData;
  getActions?: (data: AssetCardData) => CardAction[];
  onPress?: (e: PressEvent) => void;
  selectable?: boolean;
  /** Single-line label under the media (defaults to the filename). */
  showLabel?: boolean;
  labelField?: 'filename' | 'fileType' | 'fileSize' | 'description';
  /**
   * Caller-supplied line beneath the label, INSIDE the card.
   *
   * For context the asset itself does not carry: the role an asset plays in the
   * surface embedding it. An entity page needs "Shot For" / "Depicts" — that is a
   * property of the RELATIONSHIP, not of the asset, so it cannot come through
   * `AssetCardData` and `labelField` cannot express it.
   *
   * Inside the card rather than beside it so the card owns its spacing and the
   * caption is covered by the same hover/focus chrome. Adds a row to the card's
   * height, so a grid with reserved cell heights must account for it.
   */
  caption?: ReactNode;
  /**
   * Caller-supplied content OVERLAID on the media (top-center), the slot the
   * full {@link AssetCard} uses for its file-type/duration badges. An embedding
   * surface with its own relationship context — an entity page's "Depicts" /
   * "Primary" chips — renders them here so the compact card reads with the SAME
   * anatomy as the `/assets` card (chip over the media, filename as the title
   * below) rather than stacking that context in a caption row.
   *
   * `pointer-events-none` is the caller's responsibility if the overlay must not
   * intercept the card's press.
   */
  mediaOverlay?: ReactNode;
  /**
   * When the inline player may mount. Defaults to `in-view`, the assets grid's moving
   * thumbnails. A detail page's related-assets tiles pass `hover` so they match the entity
   * cards above them — see `CardPlayerArmOn`.
   */
  armOn?: CardPlayerArmOn;
  className?: string;
}

function labelValue(data: AssetCardData, field: NonNullable<CompactAssetCardProps['labelField']>) {
  switch (field) {
    case 'fileType':
      return data.fileType;
    case 'fileSize':
      return data.fileSize ?? '';
    case 'description':
      return data.description ?? '';
    default:
      return data.filename;
  }
}

export function CompactAssetCard({
  data,
  getActions,
  onPress,
  selectable,
  showLabel = true,
  labelField = 'filename',
  caption,
  mediaOverlay,
  armOn,
  className,
}: CompactAssetCardProps) {
  const config = useCardConfig();
  /*
    The ring follows `selectable` — see `AssetCard` for the full reasoning. In
    short: an embedded card with no selection control must not paint selection
    state set on another screen. The three dashboard widgets and the entity
    page's related-assets row are the surfaces this corrects.
  */
  const globallySelected = useIsSelected(data.id);
  const isSelected = selectable ? globallySelected : false;
  const { toggle } = useSelectionActions();

  const minimal = config.interactionMode === 'minimal';
  const actions = getActions && !minimal ? getActions(data) : [];
  const label = showLabel ? labelValue(data, labelField) : '';

  return (
    <CardRoot
      aria-label={data.filename}
      onPress={onPress}
      isSelected={isSelected}
      className={clsx('w-full min-w-[120px]', className)}
      data-testid="compact-asset-card"
    >
      <CardMedia
        aspectRatio={config.aspectRatio}
        letterboxSrc={config.thumbnailScale === 'fit' ? data.thumbnail : undefined}
      >
        <MediaRenderer
          data={data}
          size="small"
          thumbnailScale={config.thumbnailScale}
          armOn={armOn}
        />
        <CardOverlay />
        <CardStatusChip
          status={data.status}
          storageStatus={data.storageStatus}
          className={selectable && !minimal ? 'left-9' : undefined}
        />
        {selectable && !minimal && (
          <CardSelectionCheckbox
            name={data.filename}
            isSelected={isSelected}
            onChange={() => toggle(data.id)}
          />
        )}
        {/* Caller overlay (relationship chips) — the SAME top-center media slot the
            full AssetCard uses for its badges, so an embedded card reads with the
            same anatomy as the `/assets` card. */}
        {mediaOverlay}
      </CardMedia>
      <CardProgressBar progress={data.progress} />
      {label && (
        <div
          className={clsx(
            'truncate text-xs text-card-metadata-value',
            config.density === 'compact' ? 'px-2 py-1' : 'px-2 py-1.5'
          )}
          title={label}
          data-testid="compact-card-label"
        >
          {label}
        </div>
      )}
      {caption ? (
        <div
          className={clsx(
            'flex flex-wrap items-center gap-1.5',
            config.density === 'compact' ? 'px-2 pb-1' : 'px-2 pb-1.5',
            // With no label above it, the caption would sit flush against the media —
            // its usual top padding is the label row's bottom padding. A caller that
            // renders its own name line in the caption (`showLabel={false}`) needs the
            // spacing back or the text touches the image.
            !label && (config.density === 'compact' ? 'pt-1' : 'pt-1.5')
          )}
          data-testid="compact-card-caption"
        >
          {caption}
        </div>
      ) : null}
      {actions.length > 0 && (
        <CardActionBar data={data} actions={actions} alwaysVisible className="mt-auto" />
      )}
    </CardRoot>
  );
}
