/**
 * Location lookup + the atomic location write.
 *
 * Every call here goes through the entities API, which proxies Amazon Location
 * Service with the Lambda's own role — the browser never holds AWS credentials
 * and never signs SigV4 (the same model the basemap tiles use). See
 * `backend/src/entities/api/routes/geo_places.py` and `routes/location.py`.
 *
 * ## The write is ONE call
 *
 * `PUT entities/{id}/location` carries the address, the point and every sibling
 * together, so they land in one metadata version. The server resolves the
 * namespace from the entity's TYPE and finds the geoPoint field by declared type
 * — the client sends the canonical `coordinates` and never names a namespace or
 * a field. It also applies the provenance rule (a manual edit clears `placeId`),
 * which is why `source` is part of the body: the client says whether the values
 * came from an applied place or from a human.
 *
 * ## Outcome classification is the shared one
 *
 * The write answers exactly like a namespace field write — saved, landed as
 * candidate, 422 with field messages, 403 grant change — so it is classified with
 * the same helpers `useNamespaceFieldWriter` uses (the three rejections),
 * including the capabilities invalidation on 403.
 *
 * `.ts`, not `.tsx`: hooks and types.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, ApiError } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { capabilitiesKey } from '@/shared/api/capabilities';
import { logger } from '@/utils/logger';
import {
  forbiddenMessage,
  isForbidden,
  landedAsCandidate,
} from '@/features/asset-detail/components/panels/asset-metadata/metadata-edit-model';
import { entityKeys, entityNamespaceVersionsKey, type EntityMetadataWriteResult } from './index';

// ---------------------------------------------------------------------------
// Types — the wire shapes of `domain/geo.py`
// ---------------------------------------------------------------------------

/** The compiled `geoPoint` shape: WGS-84, both members required. */
export interface GeoPoint {
  lat: number;
  lon: number;
}

/**
 * The location fields as ONE value. Every member optional; `null` on a write
 * means "clear this field". Mirrors `LocationValue.to_wire()`.
 */
export interface LocationValue {
  address?: string | null;
  coordinates?: GeoPoint | null;
  country?: string | null;
  countryCode?: string | null;
  region?: string | null;
  locality?: string | null;
  postalCode?: string | null;
  timezone?: string | null;
  placeId?: string | null;
  placeProvider?: string | null;
  /** The provider's grain: `Country`, `Region`, `Locality`, `PointAddress`, … */
  placeType?: string | null;
  /**
   * The place's extent as WGS-84 `[west, south, east, north]`.
   *
   * Load-bearing for country-grain places: a provider answers "United States" with a
   * representative POINT (Washington DC), so a map with only `coordinates` shows a
   * city and calls it the country. The map fits this box instead when it is present.
   */
  mapView?: number[] | null;
}

/** The keys of {@link LocationValue}, for iteration without a cast. */
export const LOCATION_FIELDS = [
  'address',
  'coordinates',
  'country',
  'countryCode',
  'region',
  'locality',
  'postalCode',
  'timezone',
  'placeId',
  'placeProvider',
  'placeType',
  'mapView',
] as const satisfies readonly (keyof LocationValue)[];

/** One typeahead row from `GET entities/geo/suggest`. */
export interface PlaceSuggestion {
  placeId: string;
  title: string;
  address?: string | null;
  placeType?: string | null;
  coordinates?: GeoPoint | null;
}

/** What `PUT entities/{id}/location` answers. */
export interface LocationWriteResponse {
  entityId: string;
  namespace: string;
  geoField?: string;
  complianceStatus?: string;
  results: EntityMetadataWriteResult[];
  /** The location as it LANDED (production mirror), canonical `coordinates`. */
  location?: LocationValue;
}

/** Body of the write: the value plus where it came from. */
export interface LocationWriteInput extends LocationValue {
  /**
   * `place` — the user applied a suggestion; `placeId`/`placeProvider` are kept.
   * `manual` (default) — a human typed or moved something; the server clears
   * stale provenance.
   */
  source?: 'manual' | 'place';
}

// ---------------------------------------------------------------------------
// Query keys
// ---------------------------------------------------------------------------

export const geoKeys = {
  suggest: (q: string, bias: GeoPoint | null, lang: string | undefined) =>
    ['entities', 'geo', 'suggest', q, bias?.lat ?? null, bias?.lon ?? null, lang ?? null] as const,
  place: (placeId: string, lang: string | undefined) =>
    ['entities', 'geo', 'place', placeId, lang ?? null] as const,
};

// ---------------------------------------------------------------------------
// Lookup
// ---------------------------------------------------------------------------

/** Minimum characters before the typeahead fires — a single letter is noise and cost. */
export const SUGGEST_MIN_CHARS = 3;

/**
 * Typeahead over Places. Disabled below {@link SUGGEST_MIN_CHARS}; the caller
 * debounces the query text. A 404 `GEO-001` (lookup not deployed) or 503
 * `GEO-002` (not permitted) surfaces as the query's error, which the editor
 * reads to say "lookup unavailable — type the address" rather than failing.
 */
export function useSuggestPlaces(
  query: string,
  options?: { bias?: GeoPoint | null; lang?: string; enabled?: boolean }
) {
  const q = query.trim();
  const bias = options?.bias ?? null;
  return useQuery<PlaceSuggestion[], Error>({
    queryKey: geoKeys.suggest(q, bias, options?.lang),
    enabled: (options?.enabled ?? true) && q.length >= SUGGEST_MIN_CHARS,
    queryFn: async () => {
      const params = new URLSearchParams({ q });
      if (bias) params.set('bias', `${bias.lon},${bias.lat}`);
      if (options?.lang) params.set('lang', options.lang);
      const response = await api.get<ApiResponse<{ items: PlaceSuggestion[] }>>(
        `entities/geo/suggest?${params.toString()}`
      );
      return response.data.items;
    },
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
}

/** Resolve one suggestion to the full place (server calls with `IntendedUse=Storage`). */
export function useResolvePlace() {
  return useMutation<LocationValue, Error, { placeId: string; lang?: string }>({
    mutationFn: async ({ placeId, lang }) => {
      const params = lang ? `?${new URLSearchParams({ lang }).toString()}` : '';
      const response = await api.get<ApiResponse<LocationValue>>(
        `entities/geo/places/${encodeURIComponent(placeId)}${params}`
      );
      return response.data;
    },
  });
}

/** Pin → nearest address. The response keeps the pin's own coordinates. */
export function useReverseGeocode() {
  return useMutation<LocationValue, Error, { point: GeoPoint; lang?: string }>({
    mutationFn: async ({ point, lang }) => {
      const params = new URLSearchParams({ lat: String(point.lat), lon: String(point.lon) });
      if (lang) params.set('lang', lang);
      const response = await api.get<ApiResponse<LocationValue>>(
        `entities/geo/reverse?${params.toString()}`
      );
      return response.data;
    },
  });
}

/** What `POST entities/geo/parse` answers. `coordinates: null` = not a coordinate. */
export interface ParsedCoordinate {
  coordinates: GeoPoint | null;
  source: 'text' | 'exif' | null;
}

/**
 * Reduce pasted text (a `lat, lon` pair, a map URL, a `geo:` URI) or an EXIF GPS
 * block to a point, via the ONE server-side parser. A 400 `GEO-003` means the
 * text IS a coordinate but out of WGS-84 bounds — a typo to show, not a
 * fall-through to geocoding.
 */
export function useParseCoordinate() {
  return useMutation<ParsedCoordinate, Error, { text?: string; exif?: Record<string, unknown> }>({
    mutationFn: async (body) => {
      const response = await api.post<ApiResponse<ParsedCoordinate>>('entities/geo/parse', body);
      return response.data;
    },
  });
}

/**
 * The proxy routes' own codes. Domain codes are not in the generated
 * `ErrorCode` catalog (it reads the shared exception classes only), so they are
 * compared as strings — the same convention `DeleteNodeDialog` / `InviteAcceptPage`
 * use for theirs.
 */
const GEO_UNAVAILABLE_CODES = new Set(['GEO-001', 'GEO-002']);
const GEO_BAD_COORDINATE_CODE = 'GEO-003';

/**
 * Whether a lookup error means "this deployment cannot look places up" (as
 * opposed to a transient failure). Both typed codes come from the proxy routes.
 */
export function isLookupUnavailable(error: unknown): boolean {
  return ApiError.isApiError(error) && GEO_UNAVAILABLE_CODES.has(String(error.code));
}

/** The out-of-bounds coordinate rejection, so the editor can show it inline. */
export function coordinateErrorMessage(error: unknown): string | null {
  if (ApiError.isApiError(error) && String(error.code) === GEO_BAD_COORDINATE_CODE) {
    return error.message ?? null;
  }
  return null;
}

// ---------------------------------------------------------------------------
// The write
// ---------------------------------------------------------------------------

/**
 * What one location write resolved to — the same algebra as
 * `NamespaceWriteOutcome`, because the server answers the same way.
 */
export type LocationWriteOutcome =
  | { status: 'saved'; response: LocationWriteResponse }
  | { status: 'candidate'; response: LocationWriteResponse }
  | { status: 'invalid'; messages: Record<string, string>; message: string }
  | { status: 'forbidden'; message: string }
  | { status: 'failed' };

export interface LocationWriter {
  /** Write the location and classify the answer. Never throws. */
  write: (input: LocationWriteInput) => Promise<LocationWriteOutcome>;
  isPending: boolean;
}

/**
 * The atomic location write for one entity.
 *
 * On success the entity detail and the type namespace's version chain are
 * invalidated (the response names the namespace, so the client need not know
 * it). On 403 the capabilities document is invalidated so the ✎ follows the
 * grant that just changed — the half of "the affordance refreshes" a toast
 * alone misses.
 */
export function useLocationWriter(entityId: string, forbiddenFallback: string): LocationWriter {
  const queryClient = useQueryClient();
  const mutation = useMutation<LocationWriteResponse, Error, LocationWriteInput>({
    mutationFn: async (input) => {
      const response = await api.put<ApiResponse<LocationWriteResponse>>(
        `entities/${encodeURIComponent(entityId)}/location`,
        input
      );
      return response.data;
    },
    onSuccess: (data) => {
      queryClient.invalidateQueries({ queryKey: entityKeys.detail(entityId) });
      queryClient.invalidateQueries({ queryKey: entityKeys.lists() });
      if (data.namespace) {
        queryClient.invalidateQueries({
          queryKey: entityNamespaceVersionsKey(entityId, data.namespace),
        });
      }
    },
  });

  const write: LocationWriter['write'] = async (input) => {
    try {
      const response = await mutation.mutateAsync(input);
      return landedAsCandidate(response.results, response.namespace)
        ? { status: 'candidate', response }
        : { status: 'saved', response };
    } catch (error) {
      if (ApiError.isApiError(error) && error.validationErrors?.length) {
        // Field paths arrive dotted (`namespace.field`) or bare; key by the bare
        // name so the editor can place each message beside its input.
        const messages: Record<string, string> = {};
        for (const item of error.validationErrors) {
          const field = String(item.field ?? '');
          const bare = field.includes('.') ? field.slice(field.lastIndexOf('.') + 1) : field;
          if (bare && item.message) messages[bare] = item.message;
        }
        return {
          status: 'invalid',
          messages,
          message: error.message || Object.values(messages)[0] || '',
        };
      }
      if (isForbidden(error)) {
        void queryClient.invalidateQueries({ queryKey: capabilitiesKey(true) });
        return { status: 'forbidden', message: forbiddenMessage(error, forbiddenFallback) };
      }
      const geo = coordinateErrorMessage(error);
      if (geo) return { status: 'invalid', messages: { coordinates: geo }, message: geo };
      logger.error('[EntityView] location write failed', { entityId });
      return { status: 'failed' };
    }
  };

  return { write, isPending: mutation.isPending };
}

// ---------------------------------------------------------------------------
// EXIF discovery — the "use the primary asset's GPS" way in
// ---------------------------------------------------------------------------

/**
 * Collect every GPS-looking entry from an asset's metadata, flat, for
 * `POST entities/geo/parse {exif}`.
 *
 * The extractor decides the spelling (`exif-ifd3-GPSLatitude` from libvips,
 * `GPSInfo` with numeric tags from Pillow, `GPSLatitude` from exiftool), and it
 * may sit at any depth under any namespace. Rather than teach the client every
 * shape, gather anything whose key mentions `gps` and let the one server-side
 * normaliser decide. Returns `null` when nothing GPS-like exists, so the caller
 * can hide the affordance instead of firing a request that will say "nothing".
 */
export function collectGpsEntries(value: unknown, depth = 0): Record<string, unknown> | null {
  if (depth > 8 || value === null || typeof value !== 'object') return null;
  const found: Record<string, unknown> = {};
  const visit = (node: unknown, level: number) => {
    if (level > 8 || node === null || typeof node !== 'object') return;
    if (Array.isArray(node)) {
      for (const item of node) visit(item, level + 1);
      return;
    }
    for (const [key, entry] of Object.entries(node as Record<string, unknown>)) {
      if (key.toLowerCase().includes('gps')) {
        if (key === 'GPSInfo' && entry && typeof entry === 'object') {
          found.GPSInfo = entry;
        } else if (!(key in found)) {
          found[key] = entry;
        }
      }
      if (entry && typeof entry === 'object') visit(entry, level + 1);
    }
  };
  visit(value, depth);
  return Object.keys(found).length > 0 ? found : null;
}
