/**
 * CollectionCard — compact collection tile.
 *
 * A collection is a *container*, not a single image, so this card is built to be
 * **scanned in bulk** rather than admired one at a time: a short cover band for
 * recognition, then the two facts that actually distinguish one collection from
 * another (what is in it, and when it last changed).
 *
 * ## Why the media band has a fixed height
 *
 * The previous version locked the cover to `aspect-[3/2]`, which ties card height
 * to card WIDTH. On the collections page — a hardcoded three-column grid — a card
 * was a third of the viewport, so at 1080p the cover alone rendered ~400px tall and
 * a single card ran taller than a laptop viewport. Three collections filled the
 * screen.
 *
 * A fixed height removes the coupling: the band is the same height whether the
 * column is 200px or 400px wide, so cards stay compact no matter how the grid is
 * configured, and every row lines up. Asset cards can keep an aspect ratio because
 * the *thumbnail is the content*; here the cover is only an identifier, so it does
 * not deserve to drive layout.
 *
 * ## Scanning affordances
 *
 * - **Status is shown as icons, not text badges.** Text badges ("Shared with team")
 *   consume the width that the name needs, and the name is what people actually
 *   read. Icons stay legible down to the smallest card and carry tooltips.
 * - **Actions overlay the cover instead of occupying a bottom bar.** A hover-revealed
 *   bar still reserves its height at rest, which on a compact card is a noticeable
 *   permanent tax. Overlaying costs no layout height at all.
 * - **The accent colour tints the placeholder** rather than adding a decorative
 *   stripe. Without a cover image, every collection otherwise looks identical, and
 *   the colour is the only thing that makes a wall of folders scannable. When there
 *   IS a cover image, the image is already the identity, so no accent is added.
 */

import { clsx } from 'clsx';
import type { PressEvent } from 'react-aria';
import { FolderIcon, StarIcon, Share2Icon, PlusIcon, SparklesIcon, LayersIcon } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useCollectionFields } from '@/stores/cardPreferencesStore';
import { formatRelativeTime } from '@/shared/utils/format';
import { CardRoot, CardMedia, CardActionBar, CardOverlay } from '../primitives';
import { useCardConfig } from '../context/CardConfigContext';
import { bandBackground, isSmartCollection } from './collection-visuals';
import type { CollectionCardData, CardSize, GenericCardAction } from '../types';

const SHARE_SCOPE_KEYS: Record<string, string> = {
  private: 'CARD.SHARE_SCOPE.PRIVATE',
  team: 'CARD.SHARE_SCOPE.TEAM',
  shared: 'CARD.SHARE_SCOPE.SHARED',
};

/**
 * Cover band heights (px).
 *
 * Fixed rather than derived from width — see the module note. Tuned so that at the
 * grid's minimum column width the band reads as roughly 2:1, which crops a photo
 * without turning it into a letterbox sliver.
 */
const MEDIA_HEIGHT: Record<CardSize, string> = {
  small: 'h-[88px]',
  medium: 'h-[112px]',
  large: 'h-[140px]',
};

const TITLE_SIZE: Record<CardSize, string> = {
  small: 'text-xs',
  medium: 'text-sm',
  large: 'text-sm',
};

/**
 * Media box widths for the list (horizontal) layout.
 *
 * A horizontal row is sized by the list's fixed row height, so the media box takes a
 * width instead of a height — the mirror of the grid layout, where it takes a height
 * and the column supplies the width.
 */
const HORIZONTAL_MEDIA_WIDTH: Record<CardSize, string> = {
  small: 'w-24',
  medium: 'w-32',
  large: 'w-40',
};

const PLACEHOLDER_ICON: Record<CardSize, number> = {
  small: 22,
  medium: 26,
  large: 32,
};

export interface CollectionCardProps {
  data: CollectionCardData;
  getActions?: (data: CollectionCardData) => GenericCardAction<CollectionCardData>[];
  onPress?: (e: PressEvent) => void;
  className?: string;
}

/** Cover band: image, accent-tinted placeholder, or an invitation to fill it. */
function CollectionCover({ data, size }: { data: CollectionCardData; size: CardSize }) {
  const { t } = useI18n('collections');

  if (data.assetCount === 0 && !data.coverImage) {
    return (
      <div
        className={clsx(
          'flex h-full w-full items-center justify-center',
          'border border-dashed border-[var(--card-media-icon)]/60'
        )}
        style={{ backgroundColor: bandBackground(data.color) }}
        title={t('EMPTY_COLLECTION')}
        data-testid="collection-cover-empty"
      >
        <PlusIcon
          size={PLACEHOLDER_ICON[size]}
          className="text-[var(--card-media-icon)]"
          style={{ color: data.color ?? undefined }}
          aria-hidden="true"
        />
      </div>
    );
  }

  if (data.coverImage) {
    return (
      <img
        src={data.coverImage}
        alt={data.name}
        className="h-full w-full object-cover"
        loading="lazy"
        draggable={false}
        data-testid="cover-image"
      />
    );
  }

  return (
    <div
      className="flex h-full w-full items-center justify-center"
      style={{ backgroundColor: bandBackground(data.color) }}
      data-testid="cover-placeholder"
    >
      <FolderIcon
        size={PLACEHOLDER_ICON[size]}
        className="text-[var(--card-media-icon)]"
        style={{ color: data.color ?? undefined }}
        aria-hidden="true"
      />
    </div>
  );
}

/**
 * State markers overlaid on the cover: what this collection IS.
 *
 * Icon-only and shared by both layouts. Text badges ("Shared with team") consumed the
 * width the name needed, and the name is what people read.
 */
function StatusMarkers({ data, isSmart }: { data: CollectionCardData; isSmart: boolean }) {
  const { t } = useI18n('collections');
  return (
    <div className="absolute bottom-1 left-1.5 flex items-center gap-1">
      {data.isFavorite && (
        <span
          className="rounded bg-[var(--card-badge-background)] p-0.5"
          title={t('CARD.FAVORITE')}
          data-testid="favorite-badge"
        >
          <StarIcon
            size={11}
            className="fill-current text-[var(--card-badge-text)]"
            aria-hidden="true"
          />
        </span>
      )}
      {data.isShared && (
        <span
          className="rounded bg-[var(--card-badge-background)] p-0.5"
          title={t(SHARE_SCOPE_KEYS[data.shareScope ?? 'private'] ?? SHARE_SCOPE_KEYS.private)}
          data-testid="shared-badge"
        >
          <Share2Icon size={11} className="text-[var(--card-badge-text)]" aria-hidden="true" />
        </span>
      )}
      {isSmart && (
        <span
          className="rounded bg-[var(--card-badge-background)] p-0.5"
          title={t('CARD.SMART_COLLECTION')}
          data-testid="smart-badge"
        >
          <SparklesIcon size={11} className="text-[var(--card-badge-text)]" aria-hidden="true" />
        </span>
      )}
    </div>
  );
}

/**
 * The card's one metadata line, shared by both layouts.
 *
 * Which fields appear is the user's choice, read from the ordered `collectionFields`
 * preference — so the Fields control governs the grid AND list views rather than only
 * the one it was built against.
 */
function MetadataLine({
  data,
  assetCount,
  isSmart,
  show,
}: {
  data: CollectionCardData;
  assetCount: number;
  isSmart: boolean;
  show: (field: string) => boolean;
}) {
  const { t } = useI18n('collections');
  return (
    <div className="flex items-center gap-1.5 text-[11px] text-card-metadata-label">
      {/* One screen-reader sentence for everything the icons and the cover badge
          convey visually, so the card is not just a name to assistive tech. */}
      <span className="sr-only">
        {t('COUNTS.ITEMS', { count: assetCount })}
        {data.subCollectionCount > 0
          ? `, ${t('COUNTS.COLLECTIONS', { count: data.subCollectionCount })}`
          : ''}
        {data.isShared ? `, ${t('CARD.SHARE_SCOPE.SHARED')}` : ''}
        {data.isFavorite ? `, ${t('CARD.FAVORITE')}` : ''}
        {isSmart ? `, ${t('CARD.SMART_COLLECTION')}` : ''}
      </span>

      {show('assetCount') && assetCount > 0 && (
        <span className="shrink-0" data-field="assetCount">
          {t('COUNTS.ITEMS', { count: assetCount })}
        </span>
      )}

      {data.subCollectionCount > 0 && (
        <span className="flex shrink-0 items-center gap-0.5" data-field="subCollectionCount">
          <LayersIcon size={10} aria-hidden="true" />
          {data.subCollectionCount}
        </span>
      )}

      {show('owner') && data.owner.name && (
        <span className="truncate" data-field="owner">
          {data.owner.name}
        </span>
      )}

      {show('tags') && (data.tags?.length ?? 0) > 0 && (
        <span className="truncate" data-field="tags">
          {data.tags?.join(', ')}
        </span>
      )}

      {show('createdAt') && data.createdAt && (
        <span className="shrink-0" title={data.createdAt} data-field="createdAt">
          {formatRelativeTime(data.createdAt)}
        </span>
      )}

      {show('updatedAt') && data.updatedAt && (
        <span className="ml-auto shrink-0" title={data.updatedAt} data-field="updatedAt">
          {formatRelativeTime(data.updatedAt)}
        </span>
      )}
    </div>
  );
}

export function CollectionCard({ data, getActions, onPress, className }: CollectionCardProps) {
  const { t } = useI18n('collections');
  const config = useCardConfig();
  const collectionFields = useCollectionFields();
  const actions = getActions && config.interactionMode === 'full' ? getActions(data) : [];

  const show = (field: string) => collectionFields.includes(field as never);
  const assetCount = data.totalAssetCount ?? data.assetCount;
  const isSmart = isSmartCollection(data.membershipType);

  const horizontal = config.orientation === 'horizontal';

  const cover = (
    <CardMedia
      className={clsx(
        'shrink-0',
        horizontal ? clsx('h-full', HORIZONTAL_MEDIA_WIDTH[config.size]) : MEDIA_HEIGHT[config.size]
      )}
    >
      <CollectionCover data={data} size={config.size} />
      <CardOverlay />
      <StatusMarkers data={data} isSmart={isSmart} />
      {assetCount > 0 && (
        <div
          className="absolute bottom-1 right-1.5 rounded bg-[var(--card-badge-background)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--card-badge-text)]"
          title={t('COUNTS.ITEMS', { count: assetCount })}
          data-testid="asset-count-badge"
        >
          {assetCount}
        </div>
      )}
      {/* In a row the media box is too narrow to host a toolbar, so the actions move
          into the body where there is room. */}
      {!horizontal && actions.length > 0 && (
        <CardActionBar
          data={data}
          actions={actions}
          className="!absolute inset-x-0 top-0 z-10 !border-t-0"
        />
      )}
    </CardMedia>
  );

  if (horizontal) {
    return (
      <CardRoot
        aria-label={data.name}
        onPress={onPress}
        className={clsx('!flex-row', className)}
        data-testid="collection-card"
      >
        <div className={clsx('shrink-0 self-stretch', HORIZONTAL_MEDIA_WIDTH[config.size])}>
          {cover}
        </div>
        <div className="flex min-w-0 flex-1 flex-col justify-center gap-0.5 px-3 py-2">
          <h3
            className={clsx(
              'truncate font-medium text-card-metadata-value',
              TITLE_SIZE[config.size]
            )}
            title={data.name}
          >
            {data.name}
          </h3>
          {show('description') && data.description && (
            <p className="line-clamp-1 text-xs text-card-metadata-label">{data.description}</p>
          )}
          <MetadataLine data={data} assetCount={assetCount} isSmart={isSmart} show={show} />
        </div>
        {actions.length > 0 && (
          <CardActionBar data={data} actions={actions} alwaysVisible className="!border-t-0" />
        )}
      </CardRoot>
    );
  }

  return (
    <CardRoot
      aria-label={data.name}
      onPress={onPress}
      className={className}
      data-testid="collection-card"
    >
      <CardMedia className={clsx('shrink-0', MEDIA_HEIGHT[config.size])}>
        <CollectionCover data={data} size={config.size} />
        <CardOverlay />

        <StatusMarkers data={data} isSmart={isSmart} />

        {/* The count is the single most useful fact about a collection, so it stays
            pinned to the cover where the eye already is -- as a bare number, since the
            word "assets" costs width and the tooltip supplies it. Suppressed at zero:
            the empty cover already says as much, and "0" next to an empty-state glyph
            is noise. */}
        {assetCount > 0 && (
          <div
            className="absolute bottom-1 right-1.5 rounded bg-[var(--card-badge-background)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--card-badge-text)]"
            title={t('COUNTS.ITEMS', { count: assetCount })}
            data-testid="asset-count-badge"
          >
            {assetCount}
          </div>
        )}

        {/* Actions float over the cover: a hover-revealed bottom bar would reserve
            its height permanently, which a compact card cannot spare. */}
        {actions.length > 0 && (
          <CardActionBar
            data={data}
            actions={actions}
            className="!absolute inset-x-0 top-0 z-10 !border-t-0"
          />
        )}
      </CardMedia>

      <div className="flex min-w-0 flex-1 flex-col gap-0.5 px-2 py-1.5" data-slot="collection-info">
        <h3
          className={clsx('truncate font-medium text-card-metadata-value', TITLE_SIZE[config.size])}
          title={data.name}
        >
          {data.name}
        </h3>

        {show('description') && data.description && (
          <p className="line-clamp-1 text-[11px] text-card-metadata-label">{data.description}</p>
        )}

        <MetadataLine data={data} assetCount={assetCount} isSmart={isSmart} show={show} />
      </div>
    </CardRoot>
  );
}
