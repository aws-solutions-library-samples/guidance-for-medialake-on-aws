/**
 * CardSkeleton — Loading skeleton component matching the shape of each
 * card variant. Uses the existing Skeleton primitive for pulse animation.
 *
 * Supports 6 variants: asset, compact-asset, collection, compact-collection,
 * entity, compact-entity.
 *
 * Requirements: 12.1, 12.2, 12.3, 12.4
 */

import { Skeleton } from '@/shared/components/ui/primitives';
import type { CardSize } from './types';

// Types

export interface CardSkeletonProps {
  variant:
    | 'asset'
    | 'compact-asset'
    | 'collection'
    | 'compact-collection'
    | 'entity'
    | 'compact-entity';
  size?: CardSize;
  count?: number;
}

// Variant renderers

/** Asset skeleton: media rectangle + 2-3 metadata lines + action bar */
function AssetSkeleton() {
  return (
    <div className="rounded-xl overflow-hidden" data-testid="card-skeleton-asset">
      <Skeleton variant="rectangular" height="160px" className="w-full" />
      <div className="p-3 space-y-2">
        <Skeleton variant="text" width="70%" />
        <Skeleton variant="text" width="50%" />
        <Skeleton variant="text" width="40%" />
      </div>
      <div className="px-3 pb-3">
        <Skeleton variant="rectangular" height="32px" className="w-full rounded-lg" />
      </div>
    </div>
  );
}

/** Compact asset skeleton: square/short rectangle + optional 1-line label */
function CompactAssetSkeleton() {
  return (
    <div className="rounded-xl overflow-hidden" data-testid="card-skeleton-compact-asset">
      <Skeleton variant="rectangular" height="140px" className="w-full" />
      <div className="p-2">
        <Skeleton variant="text" width="80%" />
      </div>
    </div>
  );
}

/** Collection skeleton: cover rectangle + name + stats + description */
function CollectionSkeleton() {
  return (
    <div className="rounded-xl overflow-hidden" data-testid="card-skeleton-collection">
      <Skeleton variant="rectangular" height="140px" className="w-full" />
      <div className="p-3 space-y-2">
        <Skeleton variant="text" width="60%" />
        <Skeleton variant="text" width="40%" />
        <Skeleton variant="text" width="90%" />
      </div>
    </div>
  );
}

/** Compact collection skeleton: cover rectangle + badge overlay + 1-line name */
function CompactCollectionSkeleton() {
  return (
    <div className="rounded-xl overflow-hidden" data-testid="card-skeleton-compact-collection">
      <Skeleton variant="rectangular" height="140px" className="w-full" />
      <div className="p-2">
        <Skeleton variant="text" width="70%" />
      </div>
    </div>
  );
}

/** Entity skeleton: avatar/icon + name + subtitle + metadata rows + action bar */
function EntitySkeleton() {
  return (
    <div className="rounded-xl overflow-hidden" data-testid="card-skeleton-entity">
      <div className="p-4 flex items-center gap-3">
        <Skeleton variant="circular" width="48px" height="48px" />
        <div className="flex-1 space-y-2">
          <Skeleton variant="text" width="60%" />
          <Skeleton variant="text" width="40%" />
        </div>
      </div>
      <div className="px-4 pb-3 space-y-2">
        <Skeleton variant="text" width="80%" />
        <Skeleton variant="text" width="50%" />
      </div>
      <div className="px-4 pb-3">
        <Skeleton variant="rectangular" height="32px" className="w-full rounded-lg" />
      </div>
    </div>
  );
}

/** Compact entity skeleton: gradient/thumbnail rectangle + type badge + name */
function CompactEntitySkeleton() {
  return (
    <div className="rounded-xl overflow-hidden" data-testid="card-skeleton-compact-entity">
      <Skeleton variant="rectangular" height="140px" className="w-full" />
      <div className="p-2 space-y-1">
        <Skeleton variant="text" width="40%" height="0.75rem" />
        <Skeleton variant="text" width="70%" />
      </div>
    </div>
  );
}

// Variant map

const VARIANT_COMPONENTS: Record<CardSkeletonProps['variant'], React.FC> = {
  asset: AssetSkeleton,
  'compact-asset': CompactAssetSkeleton,
  collection: CollectionSkeleton,
  'compact-collection': CompactCollectionSkeleton,
  entity: EntitySkeleton,
  'compact-entity': CompactEntitySkeleton,
};

// CardSkeleton

export function CardSkeleton({ variant, count = 1 }: CardSkeletonProps) {
  const VariantComponent = VARIANT_COMPONENTS[variant];

  return (
    <>
      {Array.from({ length: count }, (_, i) => (
        <VariantComponent key={i} />
      ))}
    </>
  );
}
