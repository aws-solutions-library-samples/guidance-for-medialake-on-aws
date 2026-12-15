/**
 * `LocationEditor`.
 *
 * Pins the contract the editor has with `PUT entities/{id}/location`: only CHANGED
 * fields travel, a cleared field travels as `null`, `source` says where the values
 * came from; plus the two behaviours the self-review fixed — a stale reverse-geocode
 * answer for a pin that has since moved is dropped, and the typeahead does not
 * refetch when the pin moves — and the degraded path when lookup is not deployed.
 *
 * The API layer is mocked at `@/shared/api` (the same seam every other feature test
 * uses); `MapTile` is stubbed so jsdom never hosts MapLibre, and its `onPointChange`
 * is exposed so a test can "drag the pin".
 */

import { render, screen, waitFor, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockApi = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
}));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, ...mockApi } };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${JSON.stringify(vars)}` : key,
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));

vi.mock('@/hooks/useDebouncedValue', () => ({
  // No debounce in tests: the typeahead fires on the next render.
  useDebouncedValue: <T,>(value: T) => value,
}));

vi.mock('@/features/asset-detail/api/queries', () => ({
  useAsset: () => ({
    isFetching: false,
    refetch: mockRefetchAsset,
  }),
}));
const mockRefetchAsset = vi.hoisted(() => vi.fn());

/** The map stub exposes its `onPointChange` so a test can move the pin. */
const mapProps = vi.hoisted(() => ({
  current: null as null | { onPointChange?: (p: { lat: number; lon: number }) => void },
}));
vi.mock('../MapTile', () => ({
  MapTile: (props: {
    markers: { lat: number; lon: number; anchor?: boolean }[];
    onPointChange?: (p: { lat: number; lon: number }) => void;
  }) => {
    mapProps.current = props;
    // The editor draws ONE marker, the draggable anchor.
    const anchor = props.markers.find((marker) => marker.anchor);
    return <div data-testid="map-stub" data-lat={anchor?.lat} data-lon={anchor?.lon} />;
  },
}));

import { LocationEditor } from '../LocationEditor';

const ENTITY_ID = 'e-1';
const EIFFEL = { lat: 48.85837, lon: 2.294481 };

function ok<T>(data: T) {
  return Promise.resolve({ data });
}

function renderEditor(props: Partial<React.ComponentProps<typeof LocationEditor>> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onClose = vi.fn();
  render(
    <QueryClientProvider client={client}>
      <LocationEditor
        isOpen
        onClose={onClose}
        entityId={ENTITY_ID}
        initial={{}}
        mapStyleUrl="/v1/entities/maps/style-descriptor"
        sectionId="map"
        {...props}
      />
    </QueryClientProvider>
  );
  return { onClose };
}

beforeEach(() => {
  vi.clearAllMocks();
  mapProps.current = null;
  mockApi.get.mockImplementation((url: string) => {
    if (url.startsWith('entities/geo/suggest')) return ok({ items: [] });
    if (url.startsWith('entities/geo/reverse')) return ok({ address: null });
    return Promise.reject(new Error(`unexpected GET ${url}`));
  });
  mockApi.post.mockImplementation(() => ok({ coordinates: null, source: null }));
  mockApi.put.mockImplementation(() =>
    ok({
      entityId: ENTITY_ID,
      namespace: 'ns',
      results: [{ namespace: 'ns', version: 1, state: 'production' }],
    })
  );
});

describe('LocationEditor — the save body', () => {
  it('sends only CHANGED fields, a cleared field as null, and source=manual for typing', async () => {
    const user = userEvent.setup();
    const { onClose } = renderEditor({
      initial: { address: 'Old address', timezone: 'Europe/Paris', region: 'IDF' },
    });

    // Type a new address, clear the timezone, leave region alone.
    const address = screen.getByRole('combobox');
    await user.clear(address);
    await user.type(address, 'New address');
    const timezone = screen.getByTestId('location-editor-timezone-map');
    await user.clear(timezone);

    await user.click(screen.getByTestId('location-editor-save-map'));

    await waitFor(() => expect(mockApi.put).toHaveBeenCalledTimes(1));
    const [url, body] = mockApi.put.mock.calls[0];
    expect(url).toBe(`entities/${ENTITY_ID}/location`);
    expect(body).toEqual({ address: 'New address', timezone: null, source: 'manual' });
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('disables Save until something changed', () => {
    renderEditor({ initial: { address: 'Same' } });
    expect(screen.getByTestId('location-editor-save-map')).toBeDisabled();
  });

  it('keeps the editor open and shows the field message on a 422', async () => {
    const { ApiError } = await import('@/shared/api');
    mockApi.put.mockImplementation(() =>
      Promise.reject(
        new ApiError({
          status: 422,
          error: {
            code: 'ENTITY_VALIDATION_FAILED',
            message: 'nope',
            validationErrors: [{ field: 'ns.countryCode', message: 'must be alpha-2' }],
          },
        } as never)
      )
    );
    const user = userEvent.setup();
    const { onClose } = renderEditor();
    await user.type(screen.getByTestId('location-editor-countryCode-map'), 'FRA');
    await user.click(screen.getByTestId('location-editor-save-map'));

    expect(await screen.findByText('must be alpha-2')).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe('LocationEditor — the pin and reverse geocoding', () => {
  it('moving the pin sets the coordinate and OFFERS the nearest address, never applies it', async () => {
    mockApi.get.mockImplementation((url: string) => {
      if (url.startsWith('entities/geo/reverse'))
        return ok({ address: '5 Avenue Anatole France', coordinates: EIFFEL, placeId: 'p-1' });
      return ok({ items: [] });
    });
    const user = userEvent.setup();
    renderEditor({ initial: { address: 'Typed by hand', coordinates: { lat: 1, lon: 2 } } });

    act(() => mapProps.current?.onPointChange?.(EIFFEL));

    const suggestion = await screen.findByTestId('location-editor-address-suggestion-map');
    expect(suggestion).toHaveTextContent('5 Avenue Anatole France');
    // The typed address is untouched until the user accepts.
    expect(screen.getByRole('combobox')).toHaveValue('Typed by hand');
    expect(screen.getByTestId('location-editor-coordinates-map')).toHaveValue(
      '48.858370, 2.294481'
    );

    await user.click(screen.getByText('LOCATION_EDITOR.USE_ADDRESS'));
    expect(screen.getByRole('combobox')).toHaveValue('5 Avenue Anatole France');
    // Accepting a provider-named place is `source: place` — provenance travels.
    await user.click(screen.getByTestId('location-editor-save-map'));
    await waitFor(() => expect(mockApi.put).toHaveBeenCalled());
    expect(mockApi.put.mock.calls[0][1]).toMatchObject({
      source: 'place',
      placeId: 'p-1',
      coordinates: EIFFEL,
      address: '5 Avenue Anatole France',
    });
  });

  it('drops a reverse-geocode answer that arrives for a pin the user has already moved', async () => {
    // Two lookups in flight; the FIRST resolves LAST.
    let resolveFirst: (v: unknown) => void = () => {};
    let calls = 0;
    mockApi.get.mockImplementation((url: string) => {
      if (url.startsWith('entities/geo/reverse')) {
        calls += 1;
        if (calls === 1) return new Promise((r) => (resolveFirst = r));
        return ok({ address: 'SECOND pin address' });
      }
      return ok({ items: [] });
    });
    renderEditor({ initial: { coordinates: { lat: 1, lon: 2 } } });

    act(() => mapProps.current?.onPointChange?.({ lat: 10, lon: 10 }));
    act(() => mapProps.current?.onPointChange?.({ lat: 20, lon: 20 }));

    expect(await screen.findByText('SECOND pin address')).toBeInTheDocument();
    // Now the stale first answer lands — it must NOT replace the suggestion.
    await act(async () => {
      resolveFirst({ data: { address: 'FIRST pin address (stale)' } });
    });
    expect(screen.queryByText('FIRST pin address (stale)')).not.toBeInTheDocument();
    expect(screen.getByText('SECOND pin address')).toBeInTheDocument();
  });

  it('does not refetch the typeahead when the pin moves (bias is frozen)', async () => {
    const user = userEvent.setup();
    renderEditor({ initial: { coordinates: { lat: 1, lon: 2 } } });
    const suggestCalls = () =>
      mockApi.get.mock.calls.filter(([u]) => String(u).startsWith('entities/geo/suggest'));
    await user.type(screen.getByRole('combobox'), 'eiffel');
    // (Debounce is mocked away, so each keystroke past the minimum fired one.)
    await waitFor(() => expect(suggestCalls().length).toBeGreaterThan(0));
    const before = suggestCalls().length;
    // Every request so far was biased on the INITIAL point, never the live pin.
    expect(suggestCalls().every(([u]) => String(u).includes('bias=2%2C1'))).toBe(true);

    act(() => mapProps.current?.onPointChange?.({ lat: 30, lon: 30 }));
    act(() => mapProps.current?.onPointChange?.({ lat: 31, lon: 31 }));
    await waitFor(() =>
      expect(
        mockApi.get.mock.calls.filter(([u]) => String(u).startsWith('entities/geo/reverse'))
      ).toHaveLength(2)
    );
    // The pin moved twice; the typeahead did not re-run.
    expect(suggestCalls()).toHaveLength(before);
  });
});

describe('LocationEditor — the other ways in', () => {
  it('parses pasted text through the server and shows the typed message when it is not a coordinate', async () => {
    mockApi.post.mockImplementationOnce(() => ok({ coordinates: EIFFEL, source: 'text' }));
    const user = userEvent.setup();
    renderEditor();
    const coords = screen.getByTestId('location-editor-coordinates-map');
    await user.type(coords, 'https://maps.google.com/?q=48.85837,2.294481{Enter}');
    await waitFor(() => expect(coords).toHaveValue('48.858370, 2.294481'));
    expect(mockApi.post).toHaveBeenCalledWith('entities/geo/parse', {
      text: 'https://maps.google.com/?q=48.85837,2.294481',
    });

    mockApi.post.mockImplementationOnce(() => ok({ coordinates: null, source: null }));
    await user.clear(coords);
    await user.type(coords, 'Paris, France{Enter}');
    expect(await screen.findByTestId('location-editor-coordinates-error-map')).toHaveTextContent(
      'LOCATION_EDITOR.NOT_A_COORDINATE'
    );
  });

  it('takes the primary asset GPS, and says so when the asset has none', async () => {
    const user = userEvent.setup();
    mockRefetchAsset.mockResolvedValueOnce({
      data: {
        metadata: {
          ns: {
            exif: {
              'exif-ifd3-GPSLatitude': '48/1 51/1 3013/100',
              'exif-ifd3-GPSLongitude': '2/1 17/1 4013/100',
            },
          },
        },
      },
    });
    mockApi.post.mockImplementationOnce(() => ok({ coordinates: EIFFEL, source: 'exif' }));
    renderEditor({ primaryAssetId: 'a-1' });
    await user.click(screen.getByTestId('location-editor-asset-gps-map'));
    await waitFor(() =>
      expect(screen.getByTestId('location-editor-coordinates-map')).toHaveValue(
        '48.858370, 2.294481'
      )
    );
    const [, body] = mockApi.post.mock.calls[0];
    expect(Object.keys((body as { exif: Record<string, unknown> }).exif)).toEqual([
      'exif-ifd3-GPSLatitude',
      'exif-ifd3-GPSLongitude',
    ]);
  });

  it('hides the asset-GPS affordance when there is no primary asset', () => {
    renderEditor();
    expect(screen.queryByTestId('location-editor-asset-gps-map')).not.toBeInTheDocument();
  });
});

describe('LocationEditor — degraded lookup', () => {
  it('falls back to plain address entry with a notice when lookup is not deployed', async () => {
    const { ApiError } = await import('@/shared/api');
    mockApi.get.mockImplementation((url: string) => {
      if (url.startsWith('entities/geo/suggest'))
        return Promise.reject(
          new ApiError({ status: 404, error: { code: 'GEO-001', message: 'no lookup' } } as never)
        );
      return ok({});
    });
    const user = userEvent.setup();
    renderEditor();
    await user.type(screen.getByRole('combobox'), 'anywhere');
    expect(await screen.findByTestId('location-editor-lookup-unavailable-map')).toBeInTheDocument();
    // Manual entry still works and still saves.
    await user.click(screen.getByTestId('location-editor-save-map'));
    await waitFor(() => expect(mockApi.put).toHaveBeenCalled());
    expect(mockApi.put.mock.calls[0][1]).toEqual({ address: 'anywhere', source: 'manual' });
  });
});
