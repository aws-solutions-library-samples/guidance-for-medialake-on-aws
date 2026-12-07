import { useMemo } from 'react';

import { useAssetEntities } from '../api/entities';
import { useAsset } from '../api/queries';
import { useMarkerBars, useNamespaceSegments, type SegmentAlias } from '../api/segments';
import { usePlayerSettled } from '../store/assetDetailStore';
import { isLiveSourceAsset } from '../utils/liveSource';

interface SegmentLaneRef {
  namespace: string;
  alias: SegmentAlias;
}

function EntityRelationsPreloader({ assetId }: { assetId: string }): null {
  useAssetEntities(assetId, { autoFetchAll: true });
  return null;
}

function SegmentLanePreloader({
  assetId,
  namespace,
  alias,
}: {
  assetId: string;
  namespace: string;
  alias: SegmentAlias;
}): null {
  useNamespaceSegments(assetId, namespace, alias, { autoFetchAll: true });
  return null;
}

/**
 * Starts every asset-detail relation and segment read once the player has settled.
 *
 * Nothing on screen waits for this preload (the tabs and the timeline read the same
 * keys themselves when shown), so it starts when the player reports ready, or when
 * `PlayerContainer` stops waiting for it, instead of competing with the player's
 * start-up requests at page mount.
 */
export function AssetDetailInitialLoad({ assetId }: { assetId: string }) {
  const settled = usePlayerSettled(assetId);
  return settled ? <InitialReads assetId={assetId} /> : null;
}

/**
 * Each dynamic lane gets a stable child component so hook order never depends on
 * the marker-bar projection. Lane queries use the same namespace+alias keys as the
 * timeline and metadata tab, making their complete page sets shared cache data.
 */
function InitialReads({ assetId }: { assetId: string }) {
  const { data: asset } = useAsset(assetId);
  const { data: bars = [] } = useMarkerBars(assetId);
  // A live source's lanes grow for as long as it is watched — months — so reading
  // every page of every lane at mount is unbounded. Its surfaces read the window in
  // view when they need it; only a file asset's lanes are preloaded whole.
  const preloadLanes = asset !== undefined && !isLiveSourceAsset(asset);
  const lanes = useMemo(() => {
    if (!preloadLanes) return [] as [string, SegmentLaneRef][];
    const unique = new Map<string, SegmentLaneRef>();
    for (const bar of bars) {
      const key = JSON.stringify([bar.namespace, bar.alias]);
      if (!unique.has(key)) {
        unique.set(key, { namespace: bar.namespace, alias: bar.alias });
      }
    }
    return [...unique.entries()];
  }, [bars, preloadLanes]);

  return (
    <>
      <EntityRelationsPreloader assetId={assetId} />
      {lanes.map(([key, lane]) => (
        <SegmentLanePreloader
          key={key}
          assetId={assetId}
          namespace={lane.namespace}
          alias={lane.alias}
        />
      ))}
    </>
  );
}
