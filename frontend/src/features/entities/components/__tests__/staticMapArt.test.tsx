/**
 * StaticMapArt — the location card's basemap PNG.
 *
 * What's pinned: the fetch goes through the standard API client (Bearer-header
 * auth — the maps proxy is NOT the cookie-authorized /media/* plane, so an
 * `<img src>` could never work), the query key rounds coordinates so float
 * noise cannot fragment the cache, the theme drives the colour scheme, and
 * both the loading and failure states render the caller's fallback — the
 * monogram floor, never a broken image.
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api', () => ({
  getApiClient: () => ({ get: mockGet }),
}));

const colorMode = vi.hoisted(() => ({ current: 'light' as 'light' | 'dark' }));
vi.mock('@/stores/themeStore', () => ({
  useColorMode: () => colorMode.current,
}));

import { MAP_ART_PX, StaticMapArt } from '../StaticMapArt';

function subject(overrides: Record<string, unknown> = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <StaticMapArt
        lat={48.856600001}
        lon={2.352199999}
        title="Paris Studio"
        fallback={<div data-testid="monogram-floor" />}
        {...overrides}
      />
    </QueryClientProvider>
  );
}

/** Whether the observer reports the card as near the viewport (the default: yes). */
let nearViewport = true;
const observed: Array<() => void> = [];
// A local callback type: `IntersectionObserverCallback` is a DOM type, which `no-undef`
// reads as an undefined global.
type IntersectCallback = (
  entries: IntersectionObserverEntry[],
  observer: IntersectionObserver
) => void;
class FiringObserver {
  constructor(private readonly callback: IntersectCallback) {}
  observe() {
    const fire = () =>
      this.callback(
        [{ isIntersecting: true } as IntersectionObserverEntry],
        this as unknown as IntersectionObserver
      );
    if (nearViewport) queueMicrotask(fire);
    else observed.push(fire);
  }
  disconnect() {}
  unobserve() {}
  takeRecords() {
    return [];
  }
}

beforeEach(() => {
  nearViewport = true;
  observed.length = 0;
  vi.stubGlobal('IntersectionObserver', FiringObserver);
  mockGet.mockReset();
  colorMode.current = 'light';
  vi.stubGlobal('URL', {
    ...URL,
    createObjectURL: vi.fn(() => 'blob:map-1'),
    revokeObjectURL: vi.fn(),
  });
});

describe('StaticMapArt', () => {
  it('fetches nothing until the card nears the viewport, at the reduced size', async () => {
    nearViewport = false;
    mockGet.mockReturnValue({ blob: () => Promise.resolve(new Blob(['png'])) });
    subject();
    await new Promise((r) => setTimeout(r, 20));
    expect(mockGet).not.toHaveBeenCalled();
    expect(screen.getByTestId('monogram-floor')).toBeInTheDocument();
    await act(async () => observed.forEach((fire) => fire()));
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(1));
    expect(mockGet.mock.calls[0][1].searchParams.w).toBe(String(MAP_ART_PX));
    expect(MAP_ART_PX).toBeLessThanOrEqual(320);
  });

  it('fetches through the API client with ROUNDED coordinates and renders the PNG', async () => {
    mockGet.mockReturnValue({ blob: () => Promise.resolve(new Blob(['png'])) });

    subject();

    const img = await screen.findByTestId('entity-card-map-art');
    expect(img).toHaveAttribute('src', 'blob:map-1');
    expect(img).toHaveAttribute('alt', 'Paris Studio');
    expect(screen.getByTestId('monogram-floor')).toBeInTheDocument();
    fireEvent.load(img);
    expect(screen.queryByTestId('monogram-floor')).not.toBeInTheDocument();

    const [url, options] = mockGet.mock.calls[0];
    expect(url).toBe('entities/maps/static');
    // 4-decimal rounding: float noise on a stored point must not become a
    // second network fetch and a second cache entry.
    expect(options.searchParams.lat).toBe('48.8566');
    expect(options.searchParams.lon).toBe('2.3522');
    expect(options.searchParams.scheme).toBe('light');
    // API Gateway only decodes the binary response when Accept names a
    // configured binary media type; the default *\/* returns base64 text and
    // the <img> cannot decode it. (Regression: map cards rendered nothing.)
    expect(options.headers.Accept).toBe('image/png');
  });

  it('requests the dark scheme under a dark theme', async () => {
    colorMode.current = 'dark';
    mockGet.mockReturnValue({ blob: () => Promise.resolve(new Blob(['png'])) });

    subject();

    await screen.findByTestId('entity-card-map-art');
    expect(mockGet.mock.calls[0][1].searchParams.scheme).toBe('dark');
  });

  it('renders the fallback while loading', () => {
    mockGet.mockReturnValue({ blob: () => new Promise(() => {}) }); // never settles

    subject();

    expect(screen.getByTestId('monogram-floor')).toBeInTheDocument();
    expect(screen.queryByTestId('entity-card-map-art')).not.toBeInTheDocument();
  });

  it('forwards React Query cancellation and uses finite inactive cache retention', async () => {
    let requestSignal: AbortSignal | undefined;
    mockGet.mockImplementation((_url, options) => {
      requestSignal = options.signal;
      return { blob: () => new Promise<Blob>(() => undefined) };
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = render(
      <QueryClientProvider client={client}>
        <StaticMapArt
          lat={48.8566}
          lon={2.3522}
          title="Paris Studio"
          fallback={<div data-testid="abort-fallback" />}
        />
      </QueryClientProvider>
    );

    await waitFor(() => expect(requestSignal).toBeInstanceOf(AbortSignal));
    const query = client.getQueryCache().find({
      queryKey: ['entity-card-map-art', 48.8566, 2.3522, 12, 'light', MAP_ART_PX],
    });
    expect(query?.options.gcTime).toBeGreaterThan(0);
    expect(query?.options.gcTime).toBeLessThan(Number.POSITIVE_INFINITY);

    view.unmount();
    expect(requestSignal?.aborted).toBe(true);
  });

  it('keeps the fallback visible until the fetched image actually loads', async () => {
    mockGet.mockReturnValue({ blob: () => Promise.resolve(new Blob(['png'])) });

    subject();

    const image = await screen.findByTestId('entity-card-map-art');
    expect(screen.getByTestId('monogram-floor')).toBeInTheDocument();
    fireEvent.load(image);
    expect(screen.queryByTestId('monogram-floor')).not.toBeInTheDocument();
  });

  it('renders the fallback on a fetch failure — never a broken image', async () => {
    mockGet.mockReturnValue({ blob: () => Promise.reject(new Error('403')) });

    subject();

    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2), { timeout: 3000 });
    expect(screen.getByTestId('monogram-floor')).toBeInTheDocument();
    expect(screen.queryByTestId('entity-card-map-art')).not.toBeInTheDocument();
  });
});

// The reported bug: a country card rendered a picture of Washington DC because the
// PNG was always requested at a street-level zoom around the provider's
// representative point, while the detail page's map already fitted the extent.
describe('StaticMapArt — a place with an extent', () => {
  const US_EXTENT = [-124.749, 24.5018, -66.9406, 49.3845];
  const US_POINT = { lat: 38.89036, lon: -77.03196 }; // what ALS returns for the country

  it('fits the extent: a wide zoom centred on the country, not on its capital', async () => {
    mockGet.mockReturnValue({ blob: async () => new Blob(['png']) });
    subject({ ...US_POINT, extent: US_EXTENT });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    const params = mockGet.mock.calls[0][1].searchParams;
    expect(Number(params.zoom)).toBeLessThanOrEqual(3);
    // Centre is the extent's middle, ~1500km from the representative point.
    expect(Number(params.lon)).toBeCloseTo(-95.845, 1);
    expect(Math.abs(Number(params.lon) - US_POINT.lon)).toBeGreaterThan(15);
  });

  it('keeps the street-level zoom for a bare point with no extent', async () => {
    mockGet.mockReturnValue({ blob: async () => new Blob(['png']) });
    subject({ ...US_POINT, extent: null });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    const params = mockGet.mock.calls[0][1].searchParams;
    expect(Number(params.zoom)).toBe(12);
    expect(Number(params.lat)).toBeCloseTo(US_POINT.lat, 3);
  });

  it('ignores a malformed extent and falls back to the point', async () => {
    mockGet.mockReturnValue({ blob: async () => new Blob(['png']) });
    subject({ ...US_POINT, extent: [0, 30, 10, 20] });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    expect(Number(mockGet.mock.calls[0][1].searchParams.zoom)).toBe(12);
  });
});

describe('StaticMapArt object URL ownership', () => {
  function card(key: string) {
    return (
      <StaticMapArt
        key={key}
        lat={48.8566}
        lon={2.3522}
        title={key}
        fallback={<div data-testid={`fallback-${key}`} />}
        data-testid={`map-${key}`}
      />
    );
  }

  function withClient(client: QueryClient, children: React.ReactNode) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  }

  it('revokes a shared URL only after its last mounted consumer releases it', async () => {
    const blob = new Blob(['png']);
    mockGet.mockReturnValue({ blob: async () => blob });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = render(
      withClient(
        client,
        <>
          {card('one')}
          {card('two')}
        </>
      )
    );

    await screen.findByTestId('map-one');
    await screen.findByTestId('map-two');
    expect(URL.createObjectURL).toHaveBeenCalledOnce();

    view.rerender(withClient(client, card('two')));
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();

    view.unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledOnce();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:map-1');
  });

  it('creates a fresh URL when cached Blob data is remounted after release', async () => {
    const blob = new Blob(['png']);
    mockGet.mockReturnValue({ blob: async () => blob });
    vi.mocked(URL.createObjectURL)
      .mockReturnValueOnce('blob:map-1')
      .mockReturnValueOnce('blob:map-2');
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    const first = render(withClient(client, card('first')));
    expect(await screen.findByTestId('map-first')).toHaveAttribute('src', 'blob:map-1');
    first.unmount();

    const second = render(withClient(client, card('second')));
    expect(await screen.findByTestId('map-second')).toHaveAttribute('src', 'blob:map-2');
    expect(URL.createObjectURL).toHaveBeenCalledTimes(2);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:map-1');
    second.unmount();
  });

  it('renders the existing fallback when object URL creation fails', async () => {
    const blob = new Blob(['png']);
    mockGet.mockReturnValue({ blob: async () => blob });
    vi.mocked(URL.createObjectURL).mockImplementation(() => {
      throw new Error('object URL unavailable');
    });

    subject();

    await waitFor(() => expect(URL.createObjectURL).toHaveBeenCalledOnce());
    expect(screen.getByTestId('monogram-floor')).toBeInTheDocument();
    expect(screen.queryByTestId('entity-card-map-art')).not.toBeInTheDocument();
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();
  });

  it('releases a decode-failed image once and renders the fallback', async () => {
    const blob = new Blob(['invalid-png']);
    mockGet.mockReturnValue({ blob: async () => blob });
    const view = subject();
    const image = await screen.findByTestId('entity-card-map-art');

    fireEvent.error(image);

    expect(await screen.findByTestId('monogram-floor')).toBeInTheDocument();
    expect(image).not.toHaveAttribute('src');
    expect(URL.revokeObjectURL).toHaveBeenCalledOnce();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:map-1');
    view.unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledOnce();
  });

  it('keeps replacement Blob ownership when a queued stale error listener runs', async () => {
    const firstBlob = new Blob(['first']);
    const secondBlob = new Blob(['second']);
    vi.mocked(URL.createObjectURL)
      .mockReturnValueOnce('blob:map-1')
      .mockReturnValueOnce('blob:map-2');
    const addListener = vi.spyOn(HTMLImageElement.prototype, 'addEventListener');
    const removeListener = vi.spyOn(HTMLImageElement.prototype, 'removeEventListener');
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const queryKey = ['entity-card-map-art', 48.8566, 2.3522, 12, 'light', MAP_ART_PX];
    client.setQueryData(queryKey, firstBlob);
    const view = render(withClient(client, card('replacement')));
    const image = await screen.findByTestId('map-replacement');
    expect(image).toHaveAttribute('src', 'blob:map-1');
    const staleError = addListener.mock.calls
      .filter(([eventName]) => eventName === 'error')
      .slice(-1)[0]?.[1] as (event: Event) => void;

    await act(async () => {
      client.setQueryData(queryKey, secondBlob);
    });
    await waitFor(() => expect(image).toHaveAttribute('src', 'blob:map-2'));
    expect(removeListener).toHaveBeenCalledWith('error', staleError);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:map-1');

    await act(async () => {
      staleError(new Event('error'));
    });
    const replacementImage = screen.getByTestId('map-replacement');
    expect(replacementImage).toHaveAttribute('src', 'blob:map-2');
    expect(screen.getByTestId('fallback-replacement')).toBeInTheDocument();
    expect(URL.revokeObjectURL).not.toHaveBeenCalledWith('blob:map-2');

    fireEvent.load(replacementImage);
    expect(screen.queryByTestId('fallback-replacement')).not.toBeInTheDocument();

    view.unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:map-2');
  });

  it('does not create or leak an object URL when a fetch resolves after every consumer leaves', async () => {
    let resolveBlob!: (blob: Blob) => void;
    const blobPromise = new Promise<Blob>((resolve) => {
      resolveBlob = resolve;
    });
    mockGet.mockReturnValue({ blob: () => blobPromise });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = render(withClient(client, card('late')));

    view.unmount();
    await act(async () => {
      resolveBlob(new Blob(['png']));
      await blobPromise;
    });

    expect(URL.createObjectURL).not.toHaveBeenCalled();
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();
  });
});
