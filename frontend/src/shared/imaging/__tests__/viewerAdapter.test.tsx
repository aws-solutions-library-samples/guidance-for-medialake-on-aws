/**
 * shared/imaging — viewer-adapter + viewer-osd tests.
 *
 * Locks in:
 * 1. resolveViewerSource: tiled path wins, untiled fallback, null when
 *    sourceless (spec A-9).
 * 2. createOsdAdapter: fit-relative zoom, normalized centers, MASTER-space
 *    pointer coordinates (proxy scaled INTO master space).
 * 3. OsdViewer: untiled sources open as OSD image sources, the adapter is
 *    surfaced via onAdapterReady, open-failed shows the error state.
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup, act } from '@testing-library/react';

// Mocks

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

// The viewer retries a failed open once behind the media-session mint; resolve it
// immediately so the tests drive the retry deterministically.
vi.mock('@/shared/api/mediaSession', () => ({
  isSignedMediaSrc: (src: string) => src.startsWith('/media/'),
  whenMediaSessionReady: () => Promise.resolve(),
  whenMediaRetryIsWorthIt: () => Promise.resolve(),
}));

// Minimal OSD double: enough surface for the adapter + host component.
// vi.hoisted: the vi.mock factory below is hoisted above module scope.
const { MockViewer, MockPoint, MockRect } = vi.hoisted(() => {
  type Handler = (event: unknown) => void;

  class MockPoint {
    constructor(
      public x: number,
      public y: number
    ) {}
  }

  class MockRect {
    constructor(
      public x: number,
      public y: number,
      public width: number,
      public height: number
    ) {}
  }

  class MockViewer {
    static instances: MockViewer[] = [];
    handlers = new Map<string, Set<Handler>>();
    options: Record<string, unknown>;
    container = { clientWidth: 800 };
    navEnabled = true;
    destroyed = false;
    overlays: HTMLElement[] = [];
    /** Sources passed to `open()` after construction (the reopen path). */
    reopened: unknown[] = [];

    zoomValue = 1;
    homeZoom = 1;
    rotation = 0;
    center = new MockPoint(0.5, 0.4);
    contentSize = new MockPoint(1000, 800);

    world = {
      getItemAt: () => ({
        getContentSize: () => this.contentSize,
        viewportToImageZoom: (viewportZoom: number) => viewportZoom / this.contentSize.x,
      }),
    };

    viewport = {
      getHomeZoom: () => this.homeZoom,
      getZoom: () => this.zoomValue,
      getCenter: () => this.center,
      getRotation: () => this.rotation,
      zoomTo: (zoom: number) => {
        this.zoomValue = zoom;
      },
      zoomBy: (factor: number) => {
        this.zoomValue *= factor;
      },
      panTo: (point: InstanceType<typeof MockPoint>) => {
        this.center = point;
      },
      setRotation: (degrees: number) => {
        this.rotation = degrees;
      },
      goHome: () => {
        this.zoomValue = this.homeZoom;
      },
      applyConstraints: () => {},
      // Identity-ish transforms scaled against contentSize for testability:
      // viewport coords are normalized-by-width in this double.
      pointFromPixel: (pixel: InstanceType<typeof MockPoint>) =>
        new MockPoint(pixel.x / this.container.clientWidth, pixel.y / this.container.clientWidth),
      viewportToImageCoordinates: (point: InstanceType<typeof MockPoint>) =>
        new MockPoint(point.x * this.contentSize.x, point.y * this.contentSize.x),
      imageToViewportCoordinates: (x: number, y: number) =>
        new MockPoint(x / this.contentSize.x, y / this.contentSize.x),
      imageToViewportRectangle: (rect: InstanceType<typeof MockRect>) => rect,
    };

    constructor(options: Record<string, unknown>) {
      this.options = options;
      MockViewer.instances.push(this);
    }

    addHandler(name: string, handler: Handler) {
      if (!this.handlers.has(name)) this.handlers.set(name, new Set());
      this.handlers.get(name)!.add(handler);
    }
    removeHandler(name: string, handler: Handler) {
      this.handlers.get(name)?.delete(handler);
    }
    fire(name: string, event: unknown = {}) {
      for (const handler of this.handlers.get(name) ?? []) handler(event);
    }
    open(tileSources: unknown) {
      this.reopened.push(tileSources);
    }
    setMouseNavEnabled(enabled: boolean) {
      this.navEnabled = enabled;
    }
    addOverlay({ element }: { element: HTMLElement }) {
      this.overlays.push(element);
    }
    removeOverlay(element: HTMLElement) {
      this.overlays = this.overlays.filter((el) => el !== element);
    }
    destroy() {
      this.destroyed = true;
    }
  }

  return { MockViewer, MockPoint, MockRect };
});

vi.mock('openseadragon', () => ({
  default: { Viewer: MockViewer, Point: MockPoint, Rect: MockRect },
}));

import { resolveViewerSource } from '../viewer-adapter';
import { createOsdAdapter } from '../viewer-osd/createOsdAdapter';
import { OsdViewer } from '../viewer-osd';
import type { ViewerAdapter } from '../viewer-adapter';
import type OpenSeadragon from 'openseadragon';

afterEach(() => {
  cleanup();
  MockViewer.instances = [];
});

// resolveViewerSource

describe('resolveViewerSource', () => {
  it('returns null when no source exists', () => {
    expect(resolveViewerSource({})).toBeNull();
    expect(resolveViewerSource({ url: null, dziPath: null })).toBeNull();
  });

  it('untiled: plain proxy URL', () => {
    expect(resolveViewerSource({ url: '/media/proxy/a.webp' })).toEqual({
      url: '/media/proxy/a.webp',
      dziPath: undefined,
      tiled: false,
      masterWidthPx: undefined,
      masterHeightPx: undefined,
    });
  });

  it('tiled path wins when a DZI pyramid exists', () => {
    const source = resolveViewerSource({
      url: '/media/proxy/a.webp',
      dziPath: '/media/tiles/v1/image.dzi',
      masterWidthPx: 8000,
      masterHeightPx: 6000,
    });
    expect(source).toMatchObject({ tiled: true, dziPath: '/media/tiles/v1/image.dzi' });
    expect(source?.masterWidthPx).toBe(8000);
  });
});

// createOsdAdapter — master-space math

function makeAdapter(master?: { w: number; h: number }) {
  const viewer = new MockViewer({});
  const adapter = createOsdAdapter(viewer as unknown as OpenSeadragon.Viewer, {
    url: '/media/proxy/a.webp',
    tiled: false,
    masterWidthPx: master?.w,
    masterHeightPx: master?.h,
  });
  return { viewer, adapter };
}

describe('createOsdAdapter', () => {
  it('reports fit-relative zoom and normalized center', () => {
    const { viewer, adapter } = makeAdapter();
    viewer.homeZoom = 0.5;
    viewer.zoomValue = 1.0; // 2x fit
    const viewport = adapter.getViewport();
    expect(viewport.zoom).toBeCloseTo(2);
    // center 0.5 viewport-x → image x = 500 of 1000 → normalized 0.5
    expect(viewport.centerX).toBeCloseTo(0.5);
  });

  it('uses master dimensions when present, derivative size otherwise', () => {
    expect(makeAdapter({ w: 4000, h: 3200 }).adapter.getImageSize()).toEqual({
      widthPx: 4000,
      heightPx: 3200,
    });
    expect(makeAdapter().adapter.getImageSize()).toEqual({ widthPx: 1000, heightPx: 800 });
  });

  it('pointer events carry MASTER-space coordinates (proxy scaled up)', () => {
    // Displayed derivative 1000px wide; master 4000px → scale 4.
    const { viewer, adapter } = makeAdapter({ w: 4000, h: 3200 });
    const events: Array<{ imageX: number; normalizedX: number }> = [];
    adapter.onPointer((e) => events.push(e));

    // Click at element x=400 of 800 → viewport 0.5 → displayed image 500px
    // → master 2000px → normalized 0.5.
    viewer.fire('canvas-click', { position: new MockPoint(400, 100) });
    expect(events).toHaveLength(1);
    expect(events[0].imageX).toBeCloseTo(2000);
    expect(events[0].normalizedX).toBeCloseTo(0.5);
  });

  it('interaction mode toggles OSD mouse navigation', () => {
    const { viewer, adapter } = makeAdapter();
    adapter.setInteractionMode('overlay');
    expect(viewer.navEnabled).toBe(false);
    adapter.setInteractionMode('navigate');
    expect(viewer.navEnabled).toBe(true);
  });

  it('mountOverlay adds and removes the overlay element', () => {
    const { viewer, adapter } = makeAdapter();
    const el = document.createElement('div');
    const unmount = adapter.mountOverlay(el);
    expect(viewer.overlays).toContain(el);
    unmount();
    expect(viewer.overlays).not.toContain(el);
  });

  it('destroy detaches handlers (no pointer delivery after)', () => {
    const { viewer, adapter } = makeAdapter();
    const events: unknown[] = [];
    adapter.onPointer((e) => events.push(e));
    adapter.destroy();
    viewer.fire('canvas-click', { position: new MockPoint(10, 10) });
    expect(events).toHaveLength(0);
  });
});

// OsdViewer host

describe('OsdViewer', () => {
  it('opens untiled sources as OSD image sources and surfaces the adapter', async () => {
    let adapter: ViewerAdapter | null = null;
    await act(async () => {
      render(
        <OsdViewer
          source={{ url: '/media/proxy/a.webp', tiled: false }}
          aria-label="test.jpg"
          onAdapterReady={(a) => {
            adapter = a;
          }}
        />
      );
    });
    const viewer = MockViewer.instances[0];
    // A /media/* source waits for the media cookies, then opens: never constructed
    // with it, so it cannot race the mint into a 403.
    expect(viewer.options.tileSources).toBeUndefined();
    expect(viewer.reopened[0]).toMatchObject({ type: 'image', url: '/media/proxy/a.webp' });

    act(() => viewer.fire('open'));
    expect(adapter).not.toBeNull();
    // Toolbar appears once open.
    expect(screen.getByRole('button', { name: /PLAYER.ZOOM_IN/ })).toBeInTheDocument();
  });

  it('opens the DZI path directly for tiled sources, once the cookies exist', async () => {
    await act(async () => {
      render(
        <OsdViewer
          source={{ dziPath: '/media/tiles/v1/image.dzi', tiled: true }}
          aria-label="big.tif"
        />
      );
    });
    expect(MockViewer.instances[0].reopened).toEqual(['/media/tiles/v1/image.dzi']);
  });

  it('constructs a source that needs no cookies at once', () => {
    render(
      <OsdViewer source={{ url: 'https://cdn.example.com/a.webp', tiled: false }} aria-label="x" />
    );
    expect(MockViewer.instances[0].options.tileSources).toMatchObject({
      url: 'https://cdn.example.com/a.webp',
    });
    expect(MockViewer.instances[0].reopened).toHaveLength(0);
  });

  it('reopens once behind the media-session mint before reporting an error', async () => {
    await act(async () => {
      render(<OsdViewer source={{ url: '/media/proxy/a.webp', tiled: false }} aria-label="x" />);
    });
    const viewer = MockViewer.instances[0];
    viewer.reopened.length = 0; // the first, cookie-gated open

    // A cold load that beats the /media/* signed cookies: heal it instead of
    // sticking on an error only a page reload could clear.
    await act(async () => {
      viewer.fire('open-failed');
    });
    expect(viewer.reopened).toHaveLength(1);
    expect(screen.queryByText('PLAYER.FAILED_TO_LOAD_IMAGE')).toBeNull();
  });

  it('shows the error state when the open fails again after the retry', async () => {
    await act(async () => {
      render(<OsdViewer source={{ url: '/media/proxy/a.webp', tiled: false }} aria-label="x" />);
    });
    const viewer = MockViewer.instances[0];
    viewer.reopened.length = 0; // the first, cookie-gated open

    await act(async () => {
      viewer.fire('open-failed');
    });
    act(() => viewer.fire('open-failed'));

    expect(screen.getByText('PLAYER.FAILED_TO_LOAD_IMAGE')).toBeInTheDocument();
    // Retried exactly once — a genuinely missing object must not reload forever.
    expect(viewer.reopened).toHaveLength(1);
  });

  it('destroys the viewer on unmount', () => {
    const { unmount } = render(
      <OsdViewer source={{ url: '/media/proxy/a.webp', tiled: false }} aria-label="x" />
    );
    unmount();
    expect(MockViewer.instances[0].destroyed).toBe(true);
  });
});
