/**
 * `MapTile` — the real basemap layer for the entity-view Location card.
 *
 * Renders a MapLibre GL map (via `react-map-gl/maplibre`) centred on the entity's
 * resolved coordinate, with a design-tokened marker. It is the tile layer the card
 * always had a placeholder for: `MapSection` owns the card chrome (zoom readout,
 * expand, geo lines, Copy GPS) and hands this component the coordinate + zoom.
 *
 * ## Auth: the standard API client, not SigV4
 *
 * The map style + tiles are served by the same-origin `/v1/entities/maps/*` proxy,
 * which calls Amazon Location server-side. The browser holds NO AWS credentials
 * and signs nothing — every proxy request carries the ordinary Cognito Bearer
 * token, the exact credential the rest of the app's API calls use.
 *
 * ## Why the style is FETCHED, not handed to MapLibre as a URL
 *
 * The proxy emits RELATIVE URLs (`/v1/entities/maps/*`) so every request stays
 * same-origin behind CloudFront (CORS- and CSP-clean). But MapLibre requires the
 * `sprite` URL to be ABSOLUTE at parse time. So this component fetches the style
 * JSON itself (with the Bearer token), absolutizes the proxy URLs against the page
 * origin — keeping them same-origin — and hands MapLibre the ready style OBJECT.
 * Tiles/sprites/glyphs then flow through `transformRequest`, which re-attaches the
 * token to each.
 *
 * ## When it renders vs. the placeholder
 *
 * Mounted by `MapSection` only when a basemap is configured AND a coordinate
 * resolved. Until the token is present and the style has loaded it shows a neutral
 * fill; a failed style load falls back (returns null) so the card shows its
 * placeholder rather than a broken canvas.
 *
 * ## Zoom is controlled by the card
 *
 * The card owns the zoom number (+/- buttons + readout). The map is controlled on
 * `zoom` and reports its own scroll/pinch zoom back through `onZoomChange`.
 * `reuseMaps` keeps one WebGL context across re-renders.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { clsx } from 'clsx';
import Map, {
  Marker,
  type MapLayerMouseEvent,
  type MarkerDragEvent,
  type ViewStateChangeEvent,
} from 'react-map-gl/maplibre';
import * as maplibregl from 'maplibre-gl';
import type { RequestTransformFunction, StyleSpecification } from 'maplibre-gl';
// The MapLibre 6 tile-parsing worker. Imported with Vite's `?worker&url` so it is
// emitted as a hashed same-origin asset and served correctly — otherwise MapLibre
// falls back to `/assets/maplibre-gl-worker.mjs`, which Vite never emits (404/403),
// the worker fails to load, and NO tiles are parsed (a blank basemap that will not
// zoom). Set once at module load, before any map mounts.
import maplibreWorkerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url';
import { MapPin } from 'lucide-react';
import 'maplibre-gl/dist/maplibre-gl.css';
import './MapTile.css';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useAuthTokens } from '@/features/auth';
import { MAP_ZOOM } from './supportSectionModel';

maplibregl.setWorkerUrl(maplibreWorkerUrl);

export interface MapTileProps {
  lat: number;
  lon: number;
  /** The same-origin proxy style URL from `getMapStyleUrl()`. */
  styleUrl: string;
  zoom: number;
  onZoomChange: (zoom: number) => void;
  sectionId: string;
  /**
   * Edit mode: when set, the pin is draggable and
   * a click on the ground moves it; the new WGS-84 point is reported here. The
   * read-only card leaves it unset and nothing about the pin changes.
   */
  onPointChange?: (point: { lat: number; lon: number }) => void;
}

/** Same-origin proxy prefix every basemap request goes through. */
const PROXY_PREFIX = '/v1/entities/maps/';

/** Absolutize a relative proxy URL against the page origin (kept same-origin). */
function absolutize(url: string | undefined): string | undefined {
  if (typeof url === 'string' && url.startsWith(PROXY_PREFIX)) {
    return `${window.location.origin}${url}`;
  }
  return url;
}

/**
 * Session cache of the resolved (absolutized) basemap style.
 *
 * The style descriptor is IDENTICAL for every location entity and only changes
 * when the deployed basemap changes, so fetching + rewriting it on every map
 * mount is wasted work: three serial round trips (style → sprites → tiles) gate
 * every open, and the style leg repeats needlessly. Cache the in-flight promise
 * (not just the result) so concurrent mounts share one request, and so
 * {@link prefetchMapStyle} on the list can warm it before the first click.
 *
 * Keyed by the proxy style URL (a constant in practice). Cleared implicitly on
 * reload — a redeploy that changes the basemap ships a new bundle anyway.
 */
const styleCache: Record<string, Promise<StyleSpecification>> = {};

async function loadMapStyle(styleUrl: string, accessToken: string): Promise<StyleSpecification> {
  const cached = styleCache[styleUrl];
  if (cached) return cached;

  const promise = (async () => {
    const res = await fetch(styleUrl, {
      headers: { Authorization: `Bearer ${accessToken}` },
    });
    if (!res.ok) throw new Error(`style descriptor ${res.status}`);
    const raw = (await res.json()) as StyleSpecification;
    if (typeof raw.sprite === 'string') raw.sprite = absolutize(raw.sprite);
    if (typeof raw.glyphs === 'string') raw.glyphs = absolutize(raw.glyphs);
    if (raw.sources) {
      for (const src of Object.values(raw.sources)) {
        const s = src as { tiles?: string[] };
        if (Array.isArray(s.tiles)) s.tiles = s.tiles.map((u) => absolutize(u) as string);
      }
    }
    return raw;
  })();

  // Cache the promise so parallel mounts dedupe; drop it on failure so a later
  // mount can retry rather than replaying a rejected promise forever.
  styleCache[styleUrl] = promise;
  promise.catch(() => {
    delete styleCache[styleUrl];
  });
  return promise;
}

export function MapTileImpl({
  lat,
  lon,
  styleUrl,
  zoom,
  onZoomChange,
  sectionId,
  onPointChange,
}: MapTileProps) {
  const { t } = useI18n('entities');
  const tokens = useAuthTokens();
  const accessToken = tokens?.accessToken ?? '';
  const editable = onPointChange !== undefined;

  // Edit mode: the pin follows the pointer. Rounded to 6 places (~11 cm), the
  // same precision the server stores, so what the caller sees is what lands.
  const reportPoint = useCallback(
    (lngLat: { lng: number; lat: number }) => {
      if (!onPointChange) return;
      onPointChange({
        lat: Math.round(lngLat.lat * 1e6) / 1e6,
        lon: Math.round(lngLat.lng * 1e6) / 1e6,
      });
    },
    [onPointChange]
  );
  const handleMarkerDragEnd = useCallback(
    (event: MarkerDragEvent) => reportPoint(event.lngLat),
    [reportPoint]
  );
  const handleMapClick = useCallback(
    (event: MapLayerMouseEvent) => {
      if (editable) reportPoint(event.lngLat);
    },
    [editable, reportPoint]
  );

  const [style, setStyle] = useState<StyleSpecification | null>(null);
  const [failed, setFailed] = useState(false);

  // Load the style from the session cache (fetched at most once), so a second
  // location open — or one warmed by the list prefetch — mounts the map with no
  // style round trip on the critical path.
  useEffect(() => {
    if (accessToken === '') return;
    let cancelled = false;
    loadMapStyle(styleUrl, accessToken)
      .then((raw) => {
        if (!cancelled) setStyle(raw);
      })
      .catch((error) => {
        if (cancelled) return;
        logger.warn('[EntityView] the basemap style could not be loaded', {
          sectionId,
          error: error instanceof Error ? error.message : String(error),
        });
        setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [styleUrl, accessToken, sectionId]);

  // Re-attach the Bearer token to every proxy request (tiles/sprites/glyphs),
  // and set an Accept header that matches the API Gateway binary media types —
  // API Gateway only base64-DECODES the Lambda's response to raw bytes when the
  // request Accept matches a configured binary type. MapLibre's default `*/*`
  // would return the tile/sprite as undecoded base64 text (a broken image), so
  // we name the concrete binary type per asset. The style JSON is left as JSON.
  const transformRequest = useMemo<RequestTransformFunction>(
    () => (url) => {
      if (!url.includes(PROXY_PREFIX)) return { url };
      const headers: Record<string, string> = { Authorization: `Bearer ${accessToken}` };
      if (url.includes('/tiles/') || url.includes('/glyphs/')) {
        headers.Accept = 'application/x-protobuf';
      } else if (url.endsWith('.png')) {
        headers.Accept = 'image/png';
      }
      return { url, headers };
    },
    [accessToken]
  );

  const handleZoom = useCallback(
    (event: ViewStateChangeEvent) => onZoomChange(Math.round(event.viewState.zoom)),
    [onZoomChange]
  );

  // Force the provider attribution (Esri, TomTom, Garmin, …) COLLAPSED by default.
  //
  // Attribution is a licensing requirement, so it is not removed — only collapsed to the
  // "ⓘ" toggle, expandable on click. `compact: true` alone is not enough: MapLibre
  // AUTO-ADDS `maplibregl-compact-show` (expanding the text) whenever the container is
  // wide enough, and re-applies it on resize. So on load — and on every resize — we
  // strip that class and close the `<details>` the control uses, which the reader's own
  // click on the ⓘ still re-opens. The CSS file is the hover/focus reveal + a fallback;
  // this makes the DEFAULT deterministic regardless of the map's width.
  const handleLoad = useCallback((event: { target: maplibregl.Map }) => {
    const map = event.target;
    const container = map.getContainer();
    const collapse = () => {
      container
        .querySelectorAll<HTMLElement>('.maplibregl-ctrl-attrib.maplibregl-compact')
        .forEach((el) => {
          el.classList.remove('maplibregl-compact-show');
          if (el.tagName.toLowerCase() === 'details') {
            (el as HTMLDetailsElement).open = false;
          }
        });
    };
    collapse();
    // MapLibre re-expands on resize; re-collapse after it runs its own handler.
    map.on('resize', () => window.setTimeout(collapse, 0));
  }, []);

  // Style failed to load → fall back to the card's placeholder.
  if (failed) return null;

  // Token or style not ready: a neutral fill, no unauthenticated requests.
  if (accessToken === '' || style === null) {
    return (
      <div
        className="absolute inset-0 animate-pulse bg-ev-marker-ground"
        data-testid={`map-gl-loading-${sectionId}`}
        aria-hidden="true"
      />
    );
  }

  return (
    <div className="entity-map-gl absolute inset-0" data-testid={`map-gl-${sectionId}`}>
      <Map
        longitude={lon}
        latitude={lat}
        zoom={zoom}
        mapStyle={style}
        transformRequest={transformRequest}
        // A single-location card never needs infinite horizontal world repetition.
        // With world copies on (the default), zooming out makes MapLibre request
        // WRAPPED tiles whose x/y fall outside [0, 2^z) — which the ALS proxy
        // rejects with 400, leaving unpainted (blue) gaps. Turning copies off, and
        // flooring the zoom above the whole-world scale, keeps every requested
        // tile in range so the basemap stays painted at every zoom.
        renderWorldCopies={false}
        minZoom={MAP_ZOOM.min}
        maxZoom={MAP_ZOOM.max}
        onError={(e) =>
          logger.warn('[EntityView] map error', {
            sectionId,
            error: (e as { error?: { message?: string } })?.error?.message ?? String(e),
          })
        }
        onZoom={handleZoom}
        onLoad={handleLoad}
        onClick={handleMapClick}
        dragRotate={false}
        touchZoomRotate={false}
        attributionControl={{ compact: true }}
        style={{ width: '100%', height: '100%' }}
        cursor={editable ? 'crosshair' : undefined}
        reuseMaps
      >
        <Marker
          longitude={lon}
          latitude={lat}
          anchor="center"
          draggable={editable}
          onDragEnd={editable ? handleMarkerDragEnd : undefined}
        >
          <span
            role="img"
            aria-label={
              editable ? t('VIEW_RENDERER.MAP_PIN_DRAGGABLE') : t('VIEW_RENDERER.MAP_PIN_PLOTTED')
            }
            data-testid={`map-pin-plotted-${sectionId}`}
            data-pin-editable={editable ? 'true' : undefined}
            className={clsx(
              'flex size-7 items-center justify-center rounded-full border-2 border-ev-pin-ring bg-ev-marker-ground',
              editable && 'cursor-grab active:cursor-grabbing'
            )}
          >
            <MapPin aria-hidden="true" className="size-3.5 text-ev-pin-ring" />
          </span>
        </Marker>
      </Map>
    </div>
  );
}
