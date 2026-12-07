/**
 * One item of a collection: an asset, or an asset segment shown as a moment of its asset.
 *
 * The tile opens what it names — an asset opens its page, a segment opens its asset AT
 * the segment (`?seg=`, seeking to the in point and highlighting to the out point) — so
 * a collection of moments can be played from where each one starts. A segment of a
 * video shows the frame at its in point rather than the asset's poster, so several
 * moments of one asset are told apart at a glance.
 */
import { Link } from '@tanstack/react-router';
import { Clock, Trash2 } from 'lucide-react';

import { Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { describeExtent, extentDurationMs } from '@/features/asset-bin/utils/toBinItem';
import type { FavoriteDisplayInfo } from '@/features/dashboard/hooks/useFavoriteEnrichment';
import { useAssetPoster } from '@/shared/media/useAssetPoster';
import { extentSeekSeconds, serializeExtentParam, type Ref } from '@/shared/types/ref';
import { formatDuration, formatRelativeTime } from '@/shared/utils/format';

export interface CollectionItemTileMember {
  ref: Ref;
  refKey: string;
  addedAt?: string;
  provenance?: Array<{ namespace: string }>;
}

export interface CollectionItemTileProps {
  member: CollectionItemTileMember;
  info: FavoriteDisplayInfo | undefined;
  unavailable: boolean;
  isEnriching: boolean;
  collection: { id: string; name: string };
  canEdit: boolean;
  removing: boolean;
  onRemove: () => void;
}

export function CollectionItemTile({
  member,
  info,
  unavailable,
  isEnriching,
  collection,
  canEdit,
  removing,
  onRemove,
}: CollectionItemTileProps) {
  const { t } = useI18n(['collections', 'common']);
  const { ref } = member;
  const ownerId = ref.kind === 'entity' ? '' : ref.assetId;
  const segment = ref.kind === 'asset_segment' ? ref : null;
  const extentLabel = segment ? describeExtent(segment.extent) : null;
  const durationMs = segment ? extentDurationMs(segment.extent) : null;
  const seek = segment ? extentSeekSeconds(segment.extent) : null;
  const ownerName = info?.displayName ?? ownerId;
  const accessibleName = segment
    ? t('DETAIL.ITEM_SEGMENT_LABEL', { extent: extentLabel, name: ownerName })
    : ownerName;
  const lane = member.provenance?.[0]?.namespace;

  // The frame at the in point for a segment of a video; the asset's poster otherwise.
  const poster = useAssetPoster({
    assetId: ownerId || undefined,
    thumbnail: info?.thumbnailUrl,
    enabled: Boolean(seek) && info?.assetType === 'video' && !unavailable,
    seconds: seek?.startSeconds,
  });
  const imageUrl = seek && info?.assetType === 'video' ? poster.url : info?.thumbnailUrl;

  const added = member.addedAt ? formatRelativeTime(member.addedAt) : '';
  const details = [
    durationMs !== null ? formatDuration(durationMs / 1000) : null,
    segment && lane ? t('DETAIL.ITEM_FROM', { lane }) : null,
    added ? t('DETAIL.ADDED_AT', { date: added }) : null,
  ]
    .filter(Boolean)
    .join(' · ');

  const preview = (
    <div className="relative flex aspect-video items-center justify-center bg-[var(--color-surface-secondary)]">
      {imageUrl && !unavailable ? (
        <img src={imageUrl} alt="" className="h-full w-full object-cover" />
      ) : (
        <span className="px-2 text-center text-xs text-[var(--color-text-secondary)]">
          {unavailable
            ? t('DETAIL.ASSET_UNAVAILABLE')
            : isEnriching
              ? t('LOADING')
              : t('DETAIL.NO_PREVIEW')}
        </span>
      )}
      {segment && !unavailable && (
        <span
          className="absolute bottom-1 right-1 inline-flex items-center gap-1 rounded bg-black/75 px-1.5 py-0.5 text-[11px] tabular-nums text-white"
          data-testid="segment-extent"
        >
          <Clock className="h-3 w-3" aria-hidden="true" />
          {extentLabel}
        </span>
      )}
    </div>
  );

  return (
    <li
      className="group overflow-hidden rounded-md border border-[var(--color-border)] transition-colors hover:border-[var(--color-primary)] focus-within:border-[var(--color-primary)]"
      data-testid="asset-tile"
      aria-label={accessibleName}
    >
      {unavailable || !ownerId ? (
        preview
      ) : (
        <Link
          to="/assets/$assetId"
          params={{ assetId: ownerId }}
          search={{
            source: 'collection',
            sourceId: collection.id,
            sourceName: collection.name,
            ...(segment ? { seg: serializeExtentParam(segment.extent) } : {}),
            ...(segment && lane ? { lane } : {}),
          }}
          aria-label={t(segment ? 'DETAIL.OPEN_SEGMENT' : 'DETAIL.OPEN_ITEM', {
            name: accessibleName,
          })}
          data-testid="open-item"
          className="block focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--color-primary)]"
        >
          {preview}
        </Link>
      )}
      <div className="flex items-start justify-between gap-2 p-2">
        <div className="min-w-0">
          <p className="truncate text-sm text-[var(--color-text)]" title={ownerName}>
            {ownerName}
          </p>
          {details && (
            <p
              className="truncate text-xs text-[var(--color-text-secondary)]"
              title={member.addedAt}
            >
              {details}
            </p>
          )}
        </div>
        {canEdit && (
          <Button
            variant="ghost"
            size="sm"
            onPress={onRemove}
            isDisabled={removing}
            aria-label={t('DETAIL.REMOVE_ITEM', { name: accessibleName })}
            data-testid="remove-asset"
          >
            <Trash2 className="h-4 w-4" />
          </Button>
        )}
      </div>
    </li>
  );
}
