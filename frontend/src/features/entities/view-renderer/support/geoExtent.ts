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
