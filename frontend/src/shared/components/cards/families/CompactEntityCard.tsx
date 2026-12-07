/**
 * CompactEntityCard — minimal entity card for sidebars / relationship panels.
 *
 * Media by art kind: a playable primary asset (video/audio) routes through the
 * shared card media registry — the same pooled stamp player asset cards use —
 * else thumbnail, else entity-type gradient. Type badge + name label.
 * Press = open; no per-card action buttons (minimal by design).
 */

import { clsx } from 'clsx';
import type { PressEvent } from 'react-aria';
import { Badge } from '@/shared/components/ui/primitives';
import { getEntityGradientTokens, tokenVar } from '../tokens';
import { CardRoot, CardMedia, CardOverlay } from '../primitives';
import { MediaRenderer } from '../media/MediaRenderer';
import { useCardConfig } from '../context/CardConfigContext';
import type { AssetCardData } from '../types';
import type { EntityCardData } from './entity-types';

export interface CompactEntityCardProps {
  data: EntityCardData;
  onPress?: (e: PressEvent) => void;
  /**
   * Force the name label on/off. When omitted, the label follows the grid's
   * `CardConfig.showMetadata` — so an embedded section grid honours the entity page's
   * "Hide card details" toggle without every call site threading the flag. Pass an
   * explicit boolean only when a surface must override that (e.g. always-labelled).
   */
  showLabel?: boolean;
  showTypeBadge?: boolean;
  className?: string;
}

/** Whether the card's art is a playable primary asset (see EntityCardData). */
function playableArt(data: EntityCardData): AssetCardData | null {
  const kind = data.thumbnailAssetType;
  if ((kind !== 'video' && kind !== 'audio') || !data.thumbnailAssetId) return null;
  // The smallest truthful projection onto the media registry's model: the id is
  // the primary asset (the lazy playback-resolve target), `mediaUrl` deliberately
  // absent, and the empty date slots are fields no media renderer reads.
  return {
    id: data.thumbnailAssetId,
    filename: data.name,
    fileType: '',
    dateCreated: '',
    dateModified: '',
    type: kind,
    thumbnail: data.thumbnail,
  };
}

export function CompactEntityCard({
  data,
  onPress,
  showLabel,
  showTypeBadge = true,
  className,
}: CompactEntityCardProps) {
  const config = useCardConfig();
  const gradientTokens = getEntityGradientTokens(data.entityTypeId);
  const artData = playableArt(data);
  // The name label is this card's metadata. When the caller does not force it, follow
  // the grid's `showMetadata` — the header `⋯` "Hide card details" toggle flows here
  // through the section's CardConfigProvider. The type badge is kept regardless
  // (identification, like the list card's type chip), and playable media still plays.
  const labelVisible = showLabel ?? config.showMetadata;

  return (
    <CardRoot
      aria-label={data.name}
      onPress={onPress}
      className={clsx('w-full min-w-[120px]', className)}
      data-testid="compact-entity-card"
    >
      <CardMedia aspectRatio="landscape">
        {artData ? (
          <div className="relative size-full" data-testid="compact-entity-playable">
            <MediaRenderer data={artData} size={config.size} thumbnailScale="fill" />
          </div>
        ) : data.thumbnail ? (
          <img
            src={data.thumbnail}
            alt={data.name}
            className="h-full w-full object-cover"
            loading="lazy"
            draggable={false}
            data-testid="compact-entity-thumbnail"
          />
        ) : (
          <div
            className="h-full w-full"
            style={{
              background: `linear-gradient(135deg, ${tokenVar(gradientTokens.from)}, ${tokenVar(gradientTokens.to)})`,
            }}
            data-testid="compact-entity-gradient"
          />
        )}
        <CardOverlay />

        {showTypeBadge && (
          <div className="absolute right-1.5 top-1.5" data-testid="compact-entity-type-badge">
            <Badge
              variant="default"
              className="bg-[var(--card-badge-background)] text-[var(--card-badge-text)]"
            >
              {data.entityTypeName}
            </Badge>
          </div>
        )}
      </CardMedia>

      {labelVisible && (
        <div
          className={clsx(
            'truncate text-xs text-card-metadata-value',
            config.density === 'compact' ? 'px-2 py-1' : 'px-2 py-1.5'
          )}
          title={data.name}
          data-testid="compact-entity-label"
        >
          {data.name}
        </div>
      )}
    </CardRoot>
  );
}
