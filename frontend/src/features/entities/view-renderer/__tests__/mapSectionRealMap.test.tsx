/**
 * The map card's REAL-map path.
 *
 * `supportSections.test.tsx` covers the no-provider path (placeholder + centred
 * pin). This file pins the other branch: when a basemap is configured AND a
 * coordinate resolves, the card fetches the style and mounts the MapLibre tile
 * instead of the placeholder — and preserves the placeholder when either the map
 * config or the coordinate is missing.
 *
 * MapLibre needs WebGL (jsdom has none), so the map is mocked to a prop-recording
 * stub. The assertion is that the card WIRES it correctly, not that MapLibre paints.
 */

import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mapProps = vi.hoisted(() => ({ current: null as Record<string, unknown> | null }));

vi.mock('react-map-gl/maplibre', () => ({
  __esModule: true,
  default: (props: Record<string, unknown>) => {
    mapProps.current = props;
    return (
      <div
        data-testid="maplibre-map-stub"
        data-lon={String(props.longitude)}
        data-lat={String(props.latitude)}
        data-zoom={String(props.zoom)}
        data-has-style={String(props.mapStyle != null)}
        data-has-transform={String(typeof props.transformRequest === 'function')}
      >
        {props.children as React.ReactNode}
      </div>
    );
  },
  Marker: ({ children }: { children: React.ReactNode }) => (
    <div data-testid="marker-slot">{children}</div>
  ),
}));

vi.mock('maplibre-gl/dist/maplibre-gl.css', () => ({}));
vi.mock('maplibre-gl', () => ({ setWorkerUrl: vi.fn() }));
vi.mock('maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url', () => ({ default: 'worker.js' }));

const mockStyleUrl = vi.hoisted(() => ({ current: null as string | null }));
vi.mock('@/config/awsConfig', () => ({
  getMapStyleUrl: () => mockStyleUrl.current,
}));

vi.mock('@/features/auth', () => ({
  useAuthTokens: () => ({ accessToken: 'test-access-token' }),
}));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
// The card reads the coordinate ONLY from a capabilities-classified geoPoint field
// (the latitude/longitude string arm is gone), so the
// document has to classify `coordinates` for the real-map path to have a point.
vi.mock('@/shared/api/capabilities', () => ({
  useEffectiveCapabilities: () => ({
    data: { resolvableTypes: { location: { keys: { coordinates: { type: 'geoPoint' } } } } },
  }),
  useEffectiveEditability: () => ({
    canWriteNamespace: () => false,
    isFieldEditable: () => false,
    canPromoteNamespace: () => false,
    canRollbackNamespace: () => false,
    isLoading: false,
    document: undefined,
  }),
}));
vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));

import { MapSection } from '../support/MapSection';
import type { Entity } from '../../types';
import type { ViewSectionDefinition } from '../types';

const MAP_SECTION = {
  id: 'geo',
  component: 'map',
  bindings: { fields: ['coordinates'] },
} as unknown as ViewSectionDefinition;

const LOCATED_ENTITY = {
  entityId: 'e-1',
  entityTypeId: 'location',
  name: 'Seattle',
  metadata: { 'sch-system-entity-location': { coordinates: { lat: 47.6062, lon: -122.3321 } } },
} as unknown as Entity;

const NO_COORD_ENTITY = {
  entityId: 'e-2',
  entityTypeId: 'location',
  name: 'Nowhere',
  metadata: {},
} as unknown as Entity;

function renderCard(entity: Entity | undefined) {
  // The card reads the type catalog (for the edit affordance's namespace), so it
  // needs a QueryClient; the query stays idle here because nothing answers it.
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MapSection section={MAP_SECTION} entityId="e-1" entity={entity} summary={undefined} />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  mapProps.current = null;
  mockStyleUrl.current = null;
});

afterEach(() => vi.clearAllMocks());

describe('MapSection — real map path', () => {
  it('fetches the proxy style and mounts the MapLibre tile centred on the coordinate', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        version: 8,
        sources: { esri: { type: 'vector', tiles: ['/v1/entities/maps/tiles/{z}/{x}/{y}'] } },
        sprite: '/v1/entities/maps/sprites/sprites',
        glyphs: '/v1/entities/maps/glyphs/{fontstack}/{range}',
        layers: [],
      }),
    });
    vi.stubGlobal('fetch', fetchMock);
    mockStyleUrl.current = '/v1/entities/maps/style-descriptor';
    renderCard(LOCATED_ENTITY);

    const map = await screen.findByTestId('maplibre-map-stub');
    expect(map).toHaveAttribute('data-lat', '47.6062');
    expect(map).toHaveAttribute('data-lon', '-122.3321');
    expect(map).toHaveAttribute('data-has-transform', 'true');
    expect(map).toHaveAttribute('data-has-style', 'true');
    // The style was fetched with the Bearer token.
    expect(fetchMock).toHaveBeenCalledWith('/v1/entities/maps/style-descriptor', {
      headers: { Authorization: 'Bearer test-access-token' },
    });
    expect(await screen.findByTestId('map-pin-plotted-geo')).toBeInTheDocument();
    expect(screen.queryByTestId('map-tile-placeholder-geo')).not.toBeInTheDocument();
    expect(screen.queryByTestId('map-pin-geo')).not.toBeInTheDocument();
    vi.unstubAllGlobals();
  });

  it('keeps the provider-pending placeholder when NO map is configured', () => {
    mockStyleUrl.current = null;
    renderCard(LOCATED_ENTITY);
    expect(screen.queryByTestId('maplibre-map-stub')).not.toBeInTheDocument();
    expect(screen.getByTestId('map-tile-placeholder-geo')).toBeInTheDocument();
    expect(screen.getByTestId('map-pin-geo')).toBeInTheDocument();
  });

  it('does not render a map when configured but no coordinate resolves', () => {
    mockStyleUrl.current = '/v1/entities/maps/style-descriptor';
    renderCard(NO_COORD_ENTITY);
    expect(screen.queryByTestId('maplibre-map-stub')).not.toBeInTheDocument();
    expect(screen.getByTestId('map-tile-placeholder-geo')).toBeInTheDocument();
  });
});
