/**
 * `MapTileImpl` — the real basemap layer for the entity-view map card.
 *
 * Loaded only through the lazy boundary in `MapTile.tsx`, which keeps MapLibre out of
 * the chunks of pages that never show a map. Import `MapTile`, never this module.
 *
 * Renders a MapLibre GL map (via `react-map-gl/maplibre`) with a set of design-tokened
 * MARKERS. It is the tile layer the card always had a placeholder for: `MapSection` owns
 * the card chrome (zoom readout, expand, geo lines, Copy GPS, legend, the keyboard pin
 * list) and hands this component the markers, the view and the zoom.
 *
 * ## Markers, not a coordinate
 *
 * The props used to be ONE `lat`/`lon`. A map can now draw the page entity's own point
 * (the ANCHOR — draggable in edit mode, nothing else is) and a relationship's located
 * counterparts (numbered pins, ringed by their edge category). The single-pin location
 * card is the one-marker case: the anchor at the caller's centre and zoom, exactly as
 * before.
 *
 * Related pins that would COLLIDE at the current zoom are clustered — a deterministic
 * pixel-distance grouping (`geoExtent.clusterPoints`) rather than MapLibre's native
 * GeoJSON clustering; the reasons are on that function. A cluster shows its count and
 * SPLITS on click (it zooms to the first level that separates it) and on zoom (every
 * world distance doubles per level). The anchor never clusters: it is the page's own
 * place, and it must stay where the reader can grab it.
 *
 * Pins are `aria-hidden`: the card renders a visually hidden list of buttons mirroring
 * them (`MapSection`), which is the keyboard and screen-reader path — focusing one raises
 * its pin through the same `highlightedId` a hovered card does.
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
 * Mounted only when a basemap is configured AND at least one marker resolved. Until the
 * token is present and the style has loaded it shows a neutral fill; a failed style
 * load falls back (returns null) so the card shows its placeholder rather than a
 * broken canvas.
 *
 * ## The view is controlled by the card
 *
 * The card owns the zoom number (+/- buttons + readout) and the centre. The map is
 * controlled on both and reports its own scroll/pinch zoom back through `onZoomChange`.
 * A caller that passes `onCenterChange` makes the map PANNABLE by hand (a multi-pin map
 * has more than one place worth looking at); a caller that does not keeps the centre
 * locked on its point, which is the single-location card's long-standing behaviour.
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
import { CATEGORY_RING_CLASS, PIN_FACE_CLASS } from '../linking/linkedRows';
import { boundsCenter, boundsOfPoints, clusterPoints, splitZoomFor } from './geoExtent';
import type { MapMarker } from './mapModel';
import { MAP_ZOOM } from './supportSectionModel';

maplibregl.setWorkerUrl(maplibreWorkerUrl);

export interface MapTileProps {
  /** Everything the map draws. At most one may be the `anchor`. */
  markers: readonly MapMarker[];
  /**
   * The view centre. Omitted → the centre of the markers' extent (or the one marker),
   * which is what a caller that only wants "show these" passes.
   */
  center?: { lat: number; lon: number };
  /** The same-origin proxy style URL from `getMapStyleUrl()`. */
  styleUrl: string;
  zoom: number;
  onZoomChange: (zoom: number) => void;
  /** Given → the map can be panned by hand, and reports the centre it moved to. */
  onCenterChange?: (center: { lat: number; lon: number }) => void;
  sectionId: string;
  /**
   * EDIT mode. When set, the ANCHOR pin is draggable and
   * a click on the ground moves it; the new WGS-84 point is reported here. Related pins
   * are never draggable — they are other entities' places. The read-only card leaves it
   * unset and nothing about any pin changes.
   */
  onPointChange?: (point: { lat: number; lon: number }) => void;
  /** The linked highlight: this marker is raised and outlined. */
  highlightedId?: string | null;
  /** Markers dimmed by a period brush. */
  dimmedIds?: ReadonlySet<string>;
  /** Pointer over / off a related pin — the card publishes it to the link bus. */
  onMarkerHover?: (id: string | null) => void;
  /**
   * The related pins this map DRAWS as their own numbered pin, whenever that set changes
   * — none while the basemap loads or after it failed, none merged into a cluster, and an
   * empty list on unmount. What a linked card's pin badge is allowed to name.
   */
  onDrawnPinsChange?: (ids: readonly string[]) => void;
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

/** The centre that shows every marker, when the caller did not choose one. */
function centreOfMarkers(markers: readonly MapMarker[]): { lat: number; lon: number } {
  if (markers.length === 0) return { lat: 0, lon: 0 };
  const bounds = boundsOfPoints(markers);
  return bounds === null ? { lat: markers[0].lat, lon: markers[0].lon } : boundsCenter(bounds);
}

/**
 * A numbered pin: the marker ground under the pin ring, the number in `text-text` (the
 * pair that clears AA on the ground in both modes — the pin ring's 3:1 is a NON-text
 * guarantee and would not carry a digit), and an outer category ring when categorised.
 *
 * Highlight and dimming move only `transform` and `opacity` (GPU-friendly), and
 * `motion-reduce` drops the transition. The face is shared with a linked card's pin
 * badge (`PIN_FACE_CLASS`), so the number on a card reads as this pin.
 */
const PIN_CLASS = clsx(
  'cursor-pointer',
  PIN_FACE_CLASS,
  'transition-[transform,opacity] duration-150 motion-reduce:transition-none'
);

const CLUSTER_CLASS = clsx(
  'flex size-8 cursor-zoom-in select-none items-center justify-center rounded-full',
  'border-2 border-dashed border-ev-pin-ring bg-ev-marker-ground text-[11px] font-extrabold text-text',
  'shadow-md transition-[transform,opacity] duration-150 motion-reduce:transition-none'
);

export function MapTileImpl({
  markers,
  center,
  styleUrl,
  zoom,
  onZoomChange,
  onCenterChange,
  sectionId,
  onPointChange,
  highlightedId = null,
  dimmedIds,
  onMarkerHover,
  onDrawnPinsChange,
}: MapTileProps) {
  const { t } = useI18n('entities');
  const tokens = useAuthTokens();
  const accessToken = tokens?.accessToken ?? '';
  const editable = onPointChange !== undefined;

  const anchor = markers.find((marker) => marker.anchor === true) ?? null;
  const related = markers.filter((marker) => marker.anchor !== true);
  const view = center ?? centreOfMarkers(markers);
  // Clustered at the CONTROLLED zoom, which the card keeps an integer — so the groups
  // change per zoom level, never per animation frame.
  const clusters = clusterPoints(related, Math.round(zoom));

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

  /*
    The pins a reader can find here by their number — what a linked card's pin badge may
    name. Only once the basemap draws (the returns below draw no pins), and never a pin
    merged into a cluster. Joined into one string so a re-render with the same pins
    reports nothing; withdrawn on unmount.
  */
  const drawnPinIds =
    !failed && accessToken !== '' && style !== null
      ? clusters
          .filter((cluster) => cluster.members.length === 1)
          .map((cluster) => cluster.members[0].id)
          .join('|')
      : '';
  useEffect(() => {
    onDrawnPinsChange?.(drawnPinIds === '' ? [] : drawnPinIds.split('|'));
  }, [drawnPinIds, onDrawnPinsChange]);
  useEffect(() => () => onDrawnPinsChange?.([]), [onDrawnPinsChange]);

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
  const handleMove = useCallback(
    (event: ViewStateChangeEvent) =>
      onCenterChange?.({ lat: event.viewState.latitude, lon: event.viewState.longitude }),
    [onCenterChange]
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

  /** Zoom to the first level that separates a cluster, centred on it. */
  const splitCluster = (cluster: { lat: number; lon: number; members: readonly MapMarker[] }) => {
    const level = splitZoomFor(cluster.members, Math.round(zoom)) ?? MAP_ZOOM.max;
    onCenterChange?.({ lat: cluster.lat, lon: cluster.lon });
    onZoomChange(Math.min(Math.max(level, MAP_ZOOM.min), MAP_ZOOM.max));
  };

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
        longitude={view.lon}
        latitude={view.lat}
        zoom={zoom}
        mapStyle={style}
        transformRequest={transformRequest}
        // A location card never needs infinite horizontal world repetition.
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
        onMove={onCenterChange ? handleMove : undefined}
        onLoad={handleLoad}
        onClick={handleMapClick}
        dragRotate={false}
        touchZoomRotate={false}
        attributionControl={{ compact: true }}
        style={{ width: '100%', height: '100%' }}
        cursor={editable ? 'crosshair' : undefined}
        reuseMaps
      >
        {clusters.map((cluster) => {
          if (cluster.members.length === 1) {
            const marker = cluster.members[0];
            const highlighted = marker.id === highlightedId;
            const dimmed = dimmedIds?.has(marker.id) === true && !highlighted;
            return (
              <Marker
                key={marker.id}
                longitude={marker.lon}
                latitude={marker.lat}
                anchor="center"
                // Raised above its neighbours while highlighted. `z-index` on the
                // marker WRAPPER, because each marker is its own positioned element and
                // a class on the child cannot lift it over a sibling marker.
                style={{ zIndex: highlighted ? 3 : 2 }}
              >
                <span
                  aria-hidden="true"
                  title={marker.label}
                  data-testid={`map-marker-${sectionId}-${marker.index ?? marker.id}`}
                  data-marker-id={marker.id}
                  data-highlighted={highlighted ? 'true' : 'false'}
                  data-dimmed={dimmed ? 'true' : 'false'}
                  data-category={marker.category ?? undefined}
                  onMouseEnter={() => onMarkerHover?.(marker.id)}
                  onMouseLeave={() => onMarkerHover?.(null)}
                  className={clsx(
                    PIN_CLASS,
                    marker.slot ? ['ring-2', CATEGORY_RING_CLASS[marker.slot]] : null,
                    highlighted && 'scale-125 shadow-lg',
                    dimmed && 'opacity-30'
                  )}
                >
                  {marker.index}
                </span>
              </Marker>
            );
          }
          const holdsHighlight = cluster.members.some((member) => member.id === highlightedId);
          const allDimmed =
            !holdsHighlight && cluster.members.every((member) => dimmedIds?.has(member.id));
          return (
            <Marker
              key={cluster.id}
              longitude={cluster.lon}
              latitude={cluster.lat}
              anchor="center"
              style={{ zIndex: holdsHighlight ? 3 : 2 }}
            >
              {/*
                Mouse affordance only: `tabIndex={-1}` and `aria-hidden`, because every
                clustered pin is already its own entry in the card's keyboard pin list.
              */}
              <button
                type="button"
                tabIndex={-1}
                aria-hidden="true"
                title={t('VIEW_RENDERER.MAP_CLUSTER_LABEL', { count: cluster.members.length })}
                data-testid={`map-cluster-${sectionId}-${cluster.id}`}
                data-cluster-size={cluster.members.length}
                data-highlighted={holdsHighlight ? 'true' : 'false'}
                data-dimmed={allDimmed ? 'true' : 'false'}
                onClick={() => splitCluster(cluster)}
                className={clsx(
                  CLUSTER_CLASS,
                  holdsHighlight && 'scale-125',
                  allDimmed && 'opacity-30'
                )}
              >
                {cluster.members.length}
              </button>
            </Marker>
          );
        })}
        {anchor !== null ? (
          <Marker
            longitude={anchor.lon}
            latitude={anchor.lat}
            anchor="center"
            draggable={editable}
            onDragEnd={editable ? handleMarkerDragEnd : undefined}
            style={{ zIndex: 4 }}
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
        ) : null}
      </Map>
    </div>
  );
}
