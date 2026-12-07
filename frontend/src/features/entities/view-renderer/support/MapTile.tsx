/**
 * `MapTile` — lazy boundary for the MapLibre basemap.
 *
 * The implementation (`MapTileImpl`) statically imports `maplibre-gl` (~1 MB raw,
 * ~260 KB compressed) and its worker. Three static importers (the entity
 * header, the location editor, the map section) made Rollup place that engine
 * in a shared chunk that several unrelated surfaces — the asset detail players,
 * the layout preset switcher, the subtitle and text viewers — statically
 * depend on, so MapLibre was downloaded and evaluated on pages that never show
 * a map, including the home dashboard. Importing the implementation here
 * through `import()` gives MapLibre a chunk that loads only when a map tile
 * is actually rendered.
 *
 * The fallback is the same neutral fill the implementation shows while its
 * token/style resolve, so the card's geometry does not change when the engine
 * arrives (no layout shift) and nothing else about the Location card differs.
 */
import { lazy, Suspense } from 'react';
import type { MapTileProps } from './MapTileImpl';

export type { MapTileProps } from './MapTileImpl';

const LazyMapTileImpl = lazy(() =>
  import('./MapTileImpl').then((m) => ({ default: m.MapTileImpl }))
);

export function MapTile(props: MapTileProps) {
  return (
    <Suspense
      fallback={
        <div
          className="absolute inset-0 animate-pulse bg-ev-marker-ground"
          data-testid={`map-gl-loading-${props.sectionId}`}
          aria-hidden="true"
        />
      }
    >
      <LazyMapTileImpl {...props} />
    </Suspense>
  );
}
