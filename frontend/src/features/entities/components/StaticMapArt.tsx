/**
 * StaticMapArt — one rendered basemap PNG as card art, for location entities.
 *
 * A grid cannot afford an interactive WebGL MapLibre instance per cell (that is
 * `MapTile`, and it is one-per-detail-page for a reason), but it can afford one
 * cached `<img>`-sized PNG per distinct coordinate: the entities API's
 * `/entities/maps/static` route renders it server-side via the standalone
 * geo-maps GetStaticMap API.
 *
 * ## Why this is a FETCH, not an `<img src>`
 *
 * The maps proxy authenticates with the Cognito Bearer HEADER (unlike the
 * `/media/*` plane's session cookie), and an `<img>` tag cannot send headers.
 * The Blob is fetched through the standard API client and cached by React Query,
 * keyed on the ROUNDED coordinate (4 decimals ≈ 11 m) + zoom + colour scheme.
 * Mounted consumers share a ref-counted object URL; the final consumer revokes it.
 *
 * Failure renders the caller's fallback (the monogram): the same never-a-
 * broken-image floor KeyArt guarantees.
 */

import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { getApiClient } from '@/shared/api';
import { useColorMode } from '@/stores/themeStore';
import { viewForPlace } from '../view-renderer/support/geoExtent';
import { useInView } from '../view-renderer/useInView';

/**
 * Rendered edge in px. Card art shows at about 300 CSS px; 512 px PNGs were up to
 * 462 KB each, 13.5 MB for one 50-card page on a test deployment. 320 px cuts that by about 60%.
 */
export const MAP_ART_PX = 320;
const MAP_ART_POINT_ZOOM = 12;
const MAP_ART_GC_TIME_MS = 5 * 60 * 1000;

interface SharedObjectUrl {
  url: string;
  consumers: number;
}

const sharedObjectUrls = new WeakMap<Blob, SharedObjectUrl>();

export interface StaticMapArtProps {
  lat: number;
  lon: number;
  /** The place's extent (`[west, south, east, north]`), when it has one. */
  extent?: number[] | null;
  /** Alt text: the entity's resolved title. */
  title: string;
  /** Rendered while loading and on failure — the monogram floor. */
  fallback: ReactNode;
  'data-testid'?: string;
}

async function fetchMapBlob(
  lat: number,
  lon: number,
  zoom: number,
  scheme: string,
  signal: AbortSignal
): Promise<Blob> {
  return getApiClient()
    .get('entities/maps/static', {
      searchParams: {
        lat: String(lat),
        lon: String(lon),
        zoom: String(zoom),
        w: String(MAP_ART_PX),
        h: String(MAP_ART_PX),
        scheme,
      },
      // API Gateway only base64-DECODES a binary response when the
      // request Accept matches a configured binary media type.
      headers: { Accept: 'image/png' },
      signal,
    })
    .blob();
}

function acquireObjectUrl(blob: Blob): { url: string; release: () => void } {
  let shared = sharedObjectUrls.get(blob);
  if (!shared) {
    shared = { url: URL.createObjectURL(blob), consumers: 0 };
    sharedObjectUrls.set(blob, shared);
  }
  shared.consumers += 1;
  let released = false;
  return {
    url: shared.url,
    release: () => {
      if (released) return;
      released = true;
      shared.consumers -= 1;
      if (shared.consumers === 0) {
        sharedObjectUrls.delete(blob);
        URL.revokeObjectURL(shared.url);
      }
    },
  };
}

interface OwnedMapImageProps {
  blob: Blob;
  title: string;
  testId: string;
  fallback: ReactNode;
}

function OwnedMapImage({ blob, title, testId, fallback }: OwnedMapImageProps) {
  const imageRef = useRef<HTMLImageElement>(null);
  const [loadedBlob, setLoadedBlob] = useState<Blob>();
  const [failedBlob, setFailedBlob] = useState<Blob>();

  useEffect(() => {
    let cancelled = false;
    let ownership: ReturnType<typeof acquireObjectUrl>;
    try {
      ownership = acquireObjectUrl(blob);
    } catch {
      queueMicrotask(() => {
        if (!cancelled) setFailedBlob(blob);
      });
      return () => {
        cancelled = true;
      };
    }

    const image = imageRef.current;
    const removeOwnedSource = () => {
      if (image?.getAttribute('src') === ownership.url) image.removeAttribute('src');
    };
    const handleLoad = () => setLoadedBlob(blob);
    const handleError = () => {
      removeOwnedSource();
      ownership.release();
      setFailedBlob(blob);
    };
    image?.addEventListener('load', handleLoad);
    image?.addEventListener('error', handleError);
    if (image) image.src = ownership.url;

    return () => {
      cancelled = true;
      image?.removeEventListener('load', handleLoad);
      image?.removeEventListener('error', handleError);
      removeOwnedSource();
      ownership.release();
    };
  }, [blob]);

  if (failedBlob === blob) return <>{fallback}</>;

  const loaded = loadedBlob === blob;
  return (
    <div className="relative size-full">
      {loaded ? null : fallback}
      <img
        ref={imageRef}
        alt={title}
        draggable={false}
        className={
          loaded ? 'size-full object-cover' : 'absolute inset-0 invisible size-full object-cover'
        }
        data-testid={testId}
      />
    </div>
  );
}

export function StaticMapArt({
  lat,
  lon,
  extent = null,
  title,
  fallback,
  'data-testid': testId = 'entity-card-map-art',
}: StaticMapArtProps) {
  const scheme = useColorMode() === 'dark' ? 'dark' : 'light';
  const view = viewForPlace(
    { lat, lon },
    extent,
    {
      width: MAP_ART_PX,
      height: MAP_ART_PX,
    },
    MAP_ART_POINT_ZOOM
  ) ?? { lat, lon, zoom: MAP_ART_POINT_ZOOM };
  const roundedLat = Math.round(view.lat * 10_000) / 10_000;
  const roundedLon = Math.round(view.lon * 10_000) / 10_000;

  // Only cards near the viewport fetch their map: a page of 50 no longer pulls 50 images.
  const { ref, inView } = useInView<HTMLDivElement>();
  const { data: blob, isError } = useQuery({
    queryKey: ['entity-card-map-art', roundedLat, roundedLon, view.zoom, scheme, MAP_ART_PX],
    queryFn: ({ signal }) => fetchMapBlob(roundedLat, roundedLon, view.zoom, scheme, signal),
    enabled: inView,
    staleTime: Infinity,
    gcTime: MAP_ART_GC_TIME_MS,
    retry: 1,
  });

  let content: ReactNode;
  if (isError) content = fallback;
  else if (!blob) {
    content = (
      <div className="relative size-full" data-testid={`${testId}-loading`}>
        {fallback}
      </div>
    );
  } else {
    content = <OwnedMapImage blob={blob} title={title} testId={testId} fallback={fallback} />;
  }
  return (
    <div ref={ref} className="size-full">
      {content}
    </div>
  );
}
