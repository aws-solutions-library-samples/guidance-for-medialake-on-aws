/**
 * Turning a place's EXTENT into a map view — pure, so it is testable without a map.
 *
 * ## Why this exists
 *
 * A geocoder answers a coarse query with a representative POINT, not a centroid of
 * the thing you asked for. Amazon Location returns Washington DC for "United States"
 * and Paris for "France". A map given only that point shows a city and implies it is
 * the country, which is what a reader reported: *"for countries, the map doesn't show
 * the country; it just shows some city in the country."*
 *
 * The provider also returns an EXTENT (`MapView`, a WGS-84 `[west, south, east,
 * north]` box). Fitting the map to that box is what makes a country read as a country.
 *
 * ## Why centre+zoom rather than `fitBounds`
 *
 * `MapTile` is a CONTROLLED map: the caller owns `lat`/`lon`/`zoom` because the
 * header and the card both drive zoom from their own +/- buttons. Calling
 * `map.fitBounds()` would fight those props on the next render. Deriving a centre and
 * a zoom keeps one source of truth for the view and leaves the zoom controls working,
 * at the cost of the arithmetic below — which is the standard Web-Mercator inverse and
 * is unit-tested rather than trusted.
 */

import { MAP_ZOOM, clampZoom } from './supportSectionModel';

/** A WGS-84 extent, `[west, south, east, north]`. */
export type Bounds = [number, number, number, number];

/** Web-Mercator tile size the zoom scale is defined against. */
const TILE_PX = 512;

/**
 * A validated {@link Bounds} from an untrusted array, or `null`.
 *
 * Mirrors the backend's `_bbox`: four finite in-range numbers describing a
 * non-degenerate box. A bad box is dropped rather than fitted, because fitting a
 * degenerate box yields an absurd zoom and is worse than falling back to the point.
 */
export function toBounds(value: unknown): Bounds | null {
  if (!Array.isArray(value) || value.length !== 4) return null;
  const [west, south, east, north] = value.map(Number);
  if (![west, south, east, north].every((n) => Number.isFinite(n))) return null;
  if (west < -180 || west > 180 || east < -180 || east > 180) return null;
  if (south < -90 || south > 90 || north < -90 || north > 90) return null;
  if (south >= north || west === east) return null;
  return [west, south, east, north];
}

/** The centre of an extent. Longitude spans are treated as non-antimeridian. */
export function boundsCenter(bounds: Bounds): { lat: number; lon: number } {
  const [west, south, east, north] = bounds;
  return { lat: (south + north) / 2, lon: (west + east) / 2 };
}

/** Web-Mercator y in [0,1] for a latitude, clamped off the poles. */
function mercatorY(lat: number): number {
  const clamped = Math.max(Math.min(lat, 85.05112878), -85.05112878);
  const rad = (clamped * Math.PI) / 180;
  return (1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2;
}

/**
 * The largest zoom at which `bounds` still fits inside a `width`×`height` viewport.
 *
 * Clamped to the map's own range, so a whole-world extent cannot ask for a zoom the
 * tile proxy would reject and a pinpoint extent cannot ask for absurd magnification.
 *
 * @param padding - fraction of the viewport to leave as margin (0.08 = 8%).
 */
export function zoomForBounds(
  bounds: Bounds,
  width: number,
  height: number,
  padding = 0.08
): number {
  const [west, south, east, north] = bounds;
  const usableW = Math.max(width * (1 - padding * 2), 1);
  const usableH = Math.max(height * (1 - padding * 2), 1);

  const lonFraction = Math.abs(east - west) / 360;
  const latFraction = Math.abs(mercatorY(north) - mercatorY(south));

  // zoom = log2(viewportPx / (tilePx * fraction)) per axis; the smaller wins so both
  // axes fit. A zero fraction means the box is degenerate on that axis — guarded by
  // `toBounds`, but defended here too so this function is safe standalone.
  const zoomX = lonFraction > 0 ? Math.log2(usableW / (TILE_PX * lonFraction)) : MAP_ZOOM.max;
  const zoomY = latFraction > 0 ? Math.log2(usableH / (TILE_PX * latFraction)) : MAP_ZOOM.max;

  return clampZoom(Math.floor(Math.min(zoomX, zoomY)));
}

/**
 * The view a map should open at for a place: its extent when the provider gave one,
 * else the point at the caller's default zoom.
 *
 * Returning the centre as well as the zoom is the point — for a country the extent's
 * centre and the provider's representative point are hundreds of kilometres apart.
 */
export function viewForPlace(
  point: { lat: number; lon: number } | null,
  mapView: unknown,
  viewport: { width: number; height: number },
  defaultZoom: number = MAP_ZOOM.default
): { lat: number; lon: number; zoom: number } | null {
  const bounds = toBounds(mapView);
  if (bounds !== null) {
    const centre = boundsCenter(bounds);
    return { ...centre, zoom: zoomForBounds(bounds, viewport.width, viewport.height) };
  }
  if (point === null) return null;
  return { ...point, zoom: clampZoom(defaultZoom) };
}

// Several points — fit, cluster, split

/**
 * How far a degenerate axis is opened, in degrees, so two points on one parallel (or one
 * meridian) still make a box `toBounds` accepts. ~1km — never what decides the zoom on
 * the OTHER axis, which is the one with the real spread.
 */
const DEGENERATE_AXIS_PAD_DEG = 0.01;

/**
 * The extent of several points, or `null` when they make no box — no points, or every
 * point in the same place (a single location is a POINT, and fits at the default zoom).
 *
 * Longitude is treated as non-antimeridian, like {@link boundsCenter}: a set spanning
 * the date line fits its long way round, which over-zooms out rather than hiding a pin.
 */
export function boundsOfPoints(points: readonly { lat: number; lon: number }[]): Bounds | null {
  if (points.length === 0) return null;
  let west = Infinity;
  let east = -Infinity;
  let south = Infinity;
  let north = -Infinity;
  for (const { lat, lon } of points) {
    west = Math.min(west, lon);
    east = Math.max(east, lon);
    south = Math.min(south, lat);
    north = Math.max(north, lat);
  }
  if (west === east && south === north) return null;
  if (west === east) {
    west = Math.max(-180, west - DEGENERATE_AXIS_PAD_DEG);
    east = Math.min(180, east + DEGENERATE_AXIS_PAD_DEG);
  }
  if (south === north) {
    south = Math.max(-90, south - DEGENERATE_AXIS_PAD_DEG);
    north = Math.min(90, north + DEGENERATE_AXIS_PAD_DEG);
  }
  return toBounds([west, south, east, north]);
}

/**
 * The view that shows every point: the centre and largest zoom at which the points' box
 * fits the viewport (with a margin, so a pin is never half off the edge). One point — or
 * several in the same place — is the degenerate case: that point at `defaultZoom`, which
 * is exactly the single-pin card's behaviour before markers existed.
 *
 * Extents (`mapView`) are folded in when given, so a country-grain place fits its whole
 * extent rather than its representative point.
 */
export function fitPoints(
  points: readonly { lat: number; lon: number; mapView?: unknown }[],
  viewport: { width: number; height: number },
  defaultZoom: number = MAP_ZOOM.default
): { lat: number; lon: number; zoom: number } | null {
  if (points.length === 0) return null;
  if (points.length === 1) return viewForPlace(points[0], points[0].mapView, viewport, defaultZoom);
  const corners: { lat: number; lon: number }[] = [];
  for (const point of points) {
    corners.push(point);
    const extent = toBounds(point.mapView);
    if (extent !== null) {
      corners.push({ lat: extent[1], lon: extent[0] }, { lat: extent[3], lon: extent[2] });
    }
  }
  const bounds = boundsOfPoints(corners);
  if (bounds === null)
    return { lat: points[0].lat, lon: points[0].lon, zoom: clampZoom(defaultZoom) };
  // A wider margin than a single place's fit: these are PINS, ~28px across, centred on
  // their coordinate — at 8% a pin on the box's edge would be clipped in a 200px rail.
  return {
    ...boundsCenter(bounds),
    zoom: zoomForBounds(bounds, viewport.width, viewport.height, 0.15),
  };
}

/** A point's Web-Mercator WORLD pixel at `zoom` (512px tiles, MapLibre's scale). */
export function worldPixel(lat: number, lon: number, zoom: number): { x: number; y: number } {
  const size = TILE_PX * 2 ** zoom;
  return { x: ((lon + 180) / 360) * size, y: mercatorY(lat) * size };
}

/** How close two pins may be, in screen px, before they cluster — about one pin across. */
export const CLUSTER_RADIUS_PX = 30;

/** One cluster: its members in input order, drawn at their mean position. */
export interface PointCluster<T> {
  /** Stable from the member ids, so a cluster keeps its React key while it holds. */
  id: string;
  members: T[];
  lat: number;
  lon: number;
}

/**
 * Group points that would collide at `zoom` — a deterministic pixel-distance grouping.
 *
 * Chosen over MapLibre's native `cluster: true` GeoJSON source for three reasons, each
 * enough on its own: native clusters paint through layer paint properties, which cannot
 * read a CSS custom property, so the category ramp and pin ring would have to be
 * resolved back to literal colours per theme; the pins are DOM markers (focusable,
 * tokened, testable in jsdom) and native clusters are canvas symbols; and this is pure —
 * the same zoom gives the same groups, so it is table-testable without WebGL.
 *
 * Distances are WORLD pixels at the zoom, which is screen distance independent of the
 * centre and the container. Greedy in input order: each unassigned point seeds a cluster
 * and takes every later unassigned point within `radiusPx` of the seed. A cluster SPLITS
 * as the zoom rises because every world distance doubles per level.
 */
export function clusterPoints<T extends { id: string; lat: number; lon: number }>(
  points: readonly T[],
  zoom: number,
  radiusPx: number = CLUSTER_RADIUS_PX
): PointCluster<T>[] {
  const projected = points.map((point) => worldPixel(point.lat, point.lon, zoom));
  const assigned = new Array<boolean>(points.length).fill(false);
  const clusters: PointCluster<T>[] = [];
  for (let seed = 0; seed < points.length; seed++) {
    if (assigned[seed]) continue;
    assigned[seed] = true;
    const members = [points[seed]];
    for (let other = seed + 1; other < points.length; other++) {
      if (assigned[other]) continue;
      const dx = projected[other].x - projected[seed].x;
      const dy = projected[other].y - projected[seed].y;
      if (Math.hypot(dx, dy) < radiusPx) {
        assigned[other] = true;
        members.push(points[other]);
      }
    }
    clusters.push({
      id: members.map((member) => member.id).join('+'),
      members,
      lat: members.reduce((sum, member) => sum + member.lat, 0) / members.length,
      lon: members.reduce((sum, member) => sum + member.lon, 0) / members.length,
    });
  }
  return clusters;
}

/**
 * The zoom a cluster click goes to: the smallest integer level above `zoom` at which
 * its members no longer form one group, or `null` when no level up to the map's maximum
 * separates them (points at one coordinate). `null` is a fact, not an error: those pins
 * are still each reachable from the card's pin list.
 */
export function splitZoomFor<T extends { id: string; lat: number; lon: number }>(
  members: readonly T[],
  zoom: number,
  radiusPx: number = CLUSTER_RADIUS_PX
): number | null {
  for (let level = Math.floor(zoom) + 1; level <= MAP_ZOOM.max; level++) {
    if (clusterPoints(members, level, radiusPx).length > 1) return level;
  }
  return null;
}
