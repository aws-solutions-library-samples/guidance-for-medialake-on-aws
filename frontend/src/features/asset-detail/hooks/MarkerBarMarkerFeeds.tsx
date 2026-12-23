/**
 * Marker feeds — the fan-out that fetches rows for each MOUNTED bar.
 *
 * Components rather than a loop inside `useMarkerBars`, because each bar needs its
 * own `useNamespaceSegments` and hooks cannot be called in a loop whose length
 * varies between renders. Kept in their own file so the hook module stays
 * component-free (mixing the two trips `react-refresh/only-export-components`).
 *
 * Only MOUNTED bars are fetched. A lane can hold thousands of rows, so reading
 * every lane to paint ten bars would mean pulling data for lanes the user cannot
 * see.
 */

import { useEffect, useMemo } from 'react';
import { useI18n } from '@/i18n';
import { resolveEntityMarkerColor } from '@/config/marker-colors';
import type { MarkerBarRegistry } from '@/shared/player/MarkerBarRegistry';
import { projectSegmentsToMarkers } from '@/shared/player/markerBarProjection';
import { useMarkerPalette } from '@/shared/player/useMarkerPalette';
import { useNamespaceFieldDisplay } from '../api/namespace-catalog';
import { segmentsFromPages, useNamespaceSegments, type MarkerBar } from '../api/segments';
import {
  itemEntityKey,
  itemTitle,
  rowAdBreak,
} from '../components/panels/segment-metadata/segment-model';
import { STORY_LANE_NAMESPACE, storyBandColor, storyBandLink } from './storyBand';

/** One bar's rows, pushed at the registry. Renders nothing. */
export interface MarkerBarMarkersProps {
  assetId: string;
  bar: MarkerBar;
  registry: MarkerBarRegistry | null;
}

export function MarkerBarMarkers({ assetId, bar, registry }: MarkerBarMarkersProps): null {
  const { data } = useNamespaceSegments(assetId, bar.namespace, bar.alias);
  const { t } = useI18n(['assets']);
  const adBreak = t('DETAIL.SHELL.SEGMENTS.ROW_AD_BREAK');
  // The lane block's `row_kind` job names the field that marks an ad break.
  const display = useNamespaceFieldDisplay(bar.namespace);
  // Memoised on the pages, because the effect below re-pushes markers whenever `items`
  // changes identity.
  const items = useMemo(() => segmentsFromPages(data), [data]);
  // A marker is named by the lane's `title` field; an ad break's row carries the writer's
  // English title, so its marker names it in the reader's language. Both come from the
  // lane block's jobs, so no payload field is named here.
  const resolveLabel = useMemo(
    () => (item: Parameters<typeof itemEntityKey>[0]) =>
      rowAdBreak(item, display) ? adBreak : itemTitle(item, display),
    [adBreak, display]
  );
  const palette = useMarkerPalette();

  /**
   * Per-entity colour for the CANVAS, not just the tab.
   *
   * The tab has coloured its rows per entity for a while; the bars did not, so a
   * lane with two speakers showed two colours in one surface and one colour in the
   * other for the same rows. A user found that immediately. `undefined` for a lane
   * with no `colorBy`, which leaves every marker on the lane colour and skips the
   * per-marker style work entirely.
   */
  const resolveColor = useMemo(() => {
    const colorBy = bar.colorBy;
    if (!colorBy) return undefined;
    return (item: Parameters<typeof itemEntityKey>[0]) => {
      const entityKey = itemEntityKey(item, colorBy);
      if (!entityKey) return undefined;
      // A story band is the story colour at reduced alpha, so its parts read on top.
      return storyBandColor(
        bar.namespace,
        item,
        resolveEntityMarkerColor(
          { colorOverride: bar.colorOverride, colorToken: bar.colorToken },
          palette,
          entityKey
        )
      );
    };
  }, [bar.colorBy, bar.colorOverride, bar.colorToken, bar.namespace, palette]);

  // A click on a story band opens the story (handled by `useMarkerBars`' click handler).
  const resolveLink = useMemo(
    () =>
      bar.namespace === STORY_LANE_NAMESPACE
        ? (item: Parameters<typeof itemEntityKey>[0]) => storyBandLink(bar.namespace, item)
        : undefined,
    [bar.namespace]
  );

  useEffect(() => {
    if (!registry) return;
    // The label is the lane's `title` field, never a guess at another field, which is what
    // the old `itemPrimaryText` did.
    registry.setMarkers(
      bar.id,
      projectSegmentsToMarkers(items, { barId: bar.id, resolveLabel, resolveColor, resolveLink })
    );
  }, [registry, bar.id, items, resolveLabel, resolveColor, resolveLink]);

  return null;
}

/** The fetchers for whatever is currently mounted — one `<MarkerBarMarkerFeeds/>` per player. */
export function MarkerBarMarkerFeeds({
  assetId,
  bars,
  registry,
}: {
  assetId: string | undefined;
  bars: readonly MarkerBar[];
  registry: MarkerBarRegistry | null;
}): React.ReactElement | null {
  if (!assetId || bars.length === 0) return null;
  return (
    <>
      {bars.map((bar) => (
        <MarkerBarMarkers key={bar.id} assetId={assetId} bar={bar} registry={registry} />
      ))}
    </>
  );
}
