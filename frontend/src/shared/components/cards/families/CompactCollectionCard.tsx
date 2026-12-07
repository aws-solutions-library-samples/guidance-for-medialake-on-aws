/**
 * CompactCollectionCard — collection tile for dashboard widgets.
 *
 * Shares its visual language with {@link CollectionCard} via `collection-visuals`,
 * because these two render the same object on two screens a user moves between.
 * They had drifted: the collections page was redesigned and this was left on the
 * old treatment, so the Home page still showed solid grey slabs and "0 assets"
 * pills. From a user's point of view the redesign simply had not happened, since
 * Home is where they land.
 *
 * Differences from the full card are about SPACE, not style: a widget column is
 * roughly 176px, so there is no metadata line, no description, and no action bar —
 * a widget tile is a shortcut, and everything it drops is one click away on the
 * collection itself.
 */

import { clsx } from 'clsx';
import type { PressEvent } from 'react-aria';
import { FolderIcon, StarIcon, Share2Icon, SparklesIcon, PlusIcon } from 'lucide-react';
import { useI18n } from '@/i18n';
import { CardRoot, CardMedia, CardOverlay } from '../primitives';
import { useCardConfig } from '../context/CardConfigContext';
import { bandBackground, isSmartCollection, CHIP_CLASS } from './collection-visuals';
import type { CollectionCardData } from '../types';

export interface CompactCollectionCardProps {
  data: CollectionCardData;
  onPress?: (e: PressEvent) => void;
  showLabel?: boolean;
  className?: string;
}

/**
 * Cover band height.
 *
 * Fixed, not an aspect ratio: widget columns are sized by the widget's own grid, and
 * an aspect-locked band grows with the column. That is precisely what made the full
 * card enormous before it was rewritten.
 */
const BAND_HEIGHT = 'h-[76px]';

export function CompactCollectionCard({
  data,
  onPress,
  showLabel = true,
  className,
}: CompactCollectionCardProps) {
  const { t } = useI18n('collections');
  const config = useCardConfig();

  const assetCount = data.totalAssetCount ?? data.assetCount;
  const isSmart = isSmartCollection(data.membershipType);
  const isEmpty = assetCount === 0 && !data.coverImage;

  return (
    <CardRoot
      aria-label={data.name}
      onPress={onPress}
      className={clsx('w-full min-w-[120px]', className)}
      data-testid="compact-collection-card"
    >
      <CardMedia className={clsx('shrink-0', BAND_HEIGHT)}>
        {data.coverImage ? (
          <img
            src={data.coverImage}
            alt={data.name}
            className="h-full w-full object-cover"
            loading="lazy"
            draggable={false}
            data-testid="compact-collection-cover-image"
          />
        ) : (
          <div
            className={clsx(
              'flex h-full w-full items-center justify-center',
              // The dashed edge distinguishes "nothing in it yet" from "no cover
              // chosen" — without it the two states are indistinguishable.
              isEmpty && 'border border-dashed border-[var(--card-media-icon)]/60'
            )}
            style={{ backgroundColor: bandBackground(data.color) }}
            data-testid="compact-collection-cover-placeholder"
          >
            {isEmpty ? (
              <PlusIcon
                size={20}
                className="text-[var(--card-media-icon)]"
                style={{ color: data.color ?? undefined }}
                aria-hidden="true"
              />
            ) : (
              <FolderIcon
                size={22}
                className="text-[var(--card-media-icon)]"
                style={{ color: data.color ?? undefined }}
                aria-hidden="true"
              />
            )}
          </div>
        )}
        <CardOverlay />

        {/* Status as icons: at this width a text badge would cover the cover. */}
        <div className="absolute bottom-1 left-1.5 flex items-center gap-1">
          {data.isFavorite && (
            <span
              className={clsx(CHIP_CLASS, 'p-0.5')}
              title={t('CARD.FAVORITE')}
              data-testid="compact-collection-favorite-indicator"
            >
              <StarIcon size={10} className="fill-current" aria-hidden="true" />
            </span>
          )}
          {data.isShared && (
            <span
              className={clsx(CHIP_CLASS, 'p-0.5')}
              title={t('CARD.SHARE_SCOPE.SHARED')}
              data-testid="compact-collection-shared-indicator"
            >
              <Share2Icon size={10} aria-hidden="true" />
            </span>
          )}
          {isSmart && (
            <span
              className={clsx(CHIP_CLASS, 'p-0.5')}
              title={t('CARD.SMART_COLLECTION')}
              data-testid="compact-collection-smart-indicator"
            >
              <SparklesIcon size={10} aria-hidden="true" />
            </span>
          )}
        </div>

        {/* A bare number, with the wording in the tooltip: "0 assets" spelled out on
            a 176px tile spent most of the width saying nothing. Hidden at zero,
            where the empty band already says it. */}
        {assetCount > 0 && (
          <div
            className={clsx(
              CHIP_CLASS,
              'absolute bottom-1 right-1.5 px-1.5 py-0.5 text-[10px] font-medium'
            )}
            title={t('COUNTS.ITEMS', { count: assetCount })}
            data-testid="compact-collection-asset-count"
          >
            {assetCount}
          </div>
        )}
      </CardMedia>

      {showLabel && (
        <div
          className={clsx(
            'truncate text-xs text-card-metadata-value',
            config.density === 'compact' ? 'px-2 py-1' : 'px-2 py-1.5'
          )}
          title={data.name}
          data-testid="compact-collection-label"
        >
          {data.name}
          {/* Everything the icons and the count convey visually, once, for
              assistive tech — the label alone would be just a name. */}
          <span className="sr-only">
            {`, ${t('COUNTS.ITEMS', { count: assetCount })}`}
            {data.isShared ? `, ${t('CARD.SHARE_SCOPE.SHARED')}` : ''}
            {data.isFavorite ? `, ${t('CARD.FAVORITE')}` : ''}
            {isSmart ? `, ${t('CARD.SMART_COLLECTION')}` : ''}
          </span>
        </div>
      )}
    </CardRoot>
  );
}
