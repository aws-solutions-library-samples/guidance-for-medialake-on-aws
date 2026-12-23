/**
 * OsdViewer — OpenSeadragon host component.
 *
 * Renders a ViewerSource: plain viewing proxy (untiled path) today, DZI
 * pyramid (tiled path) when `source.dziPath` is present. Exposes
 * the renderer-neutral ViewerAdapter via `onAdapterReady` — the surface
 * the reviews branch mounts annotation tooling on.
 *
 * Chrome: zoom out / percent / zoom in / fit / reset toolbar (parity with
 * the retired panzoom viewer, same i18n keys), keyboard +/-/0, loading and
 * error states, and the proxy-ceiling indicator (visible when the view is
 * magnified beyond the displayed derivative's native pixels).
 *
 * Serving note (A-9): sources ride the cookie-gated /media/* CloudFront
 * behavior — same-origin requests carry the media-session cookie; no
 * per-request signing.
 */

import { useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import OpenSeadragon from 'openseadragon';
import { ZoomIn, ZoomOut, Maximize2, RotateCcw } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Spinner } from '@/shared/components/ui/primitives';
import {
  isSignedMediaSrc,
  whenMediaRetryIsWorthIt,
  whenMediaSessionReady,
} from '@/shared/api/mediaSession';
import type { ViewerAdapter, ViewerSource } from '../viewer-adapter';
import { createOsdAdapter } from './createOsdAdapter';

export interface OsdViewerProps {
  source: ViewerSource;
  /** Accessible name (usually the asset name). */
  'aria-label': string;
  className?: string;
  /**
   * Receives the adapter once the source is open; called with null on
   * teardown. Overlay tooling (reviews branch) attaches through this.
   */
  onAdapterReady?: (adapter: ViewerAdapter | null) => void;
}

/** Zoom percent shown in the toolbar (100% = fit). */
function toPercent(zoom: number): string {
  return `${Math.round(zoom * 100)}%`;
}

/** Give OSD's focusable canvas the image role and accessible name. */
function labelCanvas(viewer: OpenSeadragon.Viewer, label: string | undefined): void {
  const canvas = viewer.canvas as HTMLElement | undefined;
  if (!canvas) return;
  canvas.setAttribute('role', 'img');
  if (label) canvas.setAttribute('aria-label', label);
  else canvas.removeAttribute('aria-label');
}

export function OsdViewer({
  source,
  'aria-label': ariaLabel,
  className,
  onAdapterReady,
}: OsdViewerProps) {
  const { t } = useI18n(['assets']);
  const hostRef = useRef<HTMLDivElement>(null);
  const adapterRef = useRef<ViewerAdapter | null>(null);
  const viewerRef = useRef<OpenSeadragon.Viewer | null>(null);
  const onAdapterReadyRef = useRef(onAdapterReady);
  useEffect(() => {
    onAdapterReadyRef.current = onAdapterReady;
  });

  const [isLoading, setIsLoading] = useState(true);
  const [hasError, setHasError] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [beyondSource, setBeyondSource] = useState(false);

  const sourceKey = source.dziPath ?? source.url ?? '';

  useEffect(() => {
    const host = hostRef.current;
    if (!host || !sourceKey) return;

    setIsLoading(true);
    setHasError(false);

    const tileSources = source.tiled
      ? source.dziPath
      : ({ type: 'image', url: source.url, buildPyramid: false } as never);

    // A same-origin /media/* source needs the media cookies, and OpenSeadragon fetches
    // through detached Image objects the DOM repair listener cannot see. Open it only
    // once the cookies exist (immediately with a remembered session), instead of
    // racing the mint into a 403 and retrying.
    const needsCookies = isSignedMediaSrc(
      String((source.tiled ? source.dziPath : source.url) ?? '')
    );
    const viewer = new OpenSeadragon.Viewer({
      element: host,
      tileSources: needsCookies ? undefined : tileSources,
      showNavigationControl: false,
      animationTime: 0.3,
      blendTime: 0.1,
      zoomPerScroll: 1.2,
      // Let users inspect actual pixels; the ceiling indicator flags it.
      maxZoomPixelRatio: 4,
      minZoomImageRatio: 0.7,
      visibilityRatio: 0.8,
      constrainDuringPan: true,
      gestureSettingsMouse: { clickToZoom: false, dblClickToZoom: true },
    });
    viewerRef.current = viewer;
    // OSD's canvas is the element that takes keyboard focus (tabIndex 0), so it is the one
    // announced as the image.
    labelCanvas(viewer, ariaLabel);

    let adapter: ViewerAdapter | null = null;
    let unsubscribeViewport: (() => void) | null = null;
    let cancelled = false;
    let retriedAfterMint = false;
    if (needsCookies && tileSources) {
      void whenMediaSessionReady().then(() => {
        if (!cancelled) viewer.open(tileSources as never);
      });
    }

    const syncIndicators = () => {
      if (!adapter) return;
      const viewport = adapter.getViewport();
      setZoom(viewport.zoom);
      // Screen px per DISPLAYED-source px: > 1 means magnified beyond what
      // the derivative actually has — the proxy ceiling.
      const item = viewer.world.getItemAt(0);
      if (item) {
        const imageZoom = item.viewportToImageZoom(viewer.viewport.getZoom(true));
        const containerWidth = viewer.container.clientWidth || 1;
        setBeyondSource(imageZoom * containerWidth > item.getContentSize().x * 1.05);
      }
    };

    const handleOpen = () => {
      adapter = createOsdAdapter(viewer, source);
      adapterRef.current = adapter;
      unsubscribeViewport = adapter.onViewportChange(() => syncIndicators());
      setIsLoading(false);
      syncIndicators();
      onAdapterReadyRef.current?.(adapter);
    };
    const handleOpenFailed = () => {
      // OpenSeadragon fetches through detached `Image` objects, whose errors
      // never reach the capture-phase repair listener in `mediaSession.ts`. So a
      // cold load that races ahead of the `/media/*` signed cookies stuck as a
      // permanent "Failed to load image" that only a manual page reload cleared —
      // reproducible on the first asset opened after login, where the proxy
      // answered 403 and a reload then answered 200.
      //
      // Retry once behind the mint. `whenMediaRetryIsWorthIt` is bounded, so it
      // resolves even when no mint is coming (unauthenticated, or an environment
      // with no media plane) and the second failure reports the error properly.
      // Once is enough, for the same reason `mediaSession` retries an element
      // once: "the cookies were not there yet" can only be true one time.
      if (!retriedAfterMint && tileSources) {
        retriedAfterMint = true;
        void whenMediaRetryIsWorthIt().then(() => {
          if (cancelled) return;
          setIsLoading(true);
          // `as never` for the same reason the constructor above needs it: OSD's
          // types don't cover every tile-source shape it accepts at runtime.
          viewer.open(tileSources as never);
        });
        return;
      }
      setIsLoading(false);
      setHasError(true);
    };

    viewer.addHandler('open', handleOpen);
    viewer.addHandler('open-failed', handleOpenFailed as never);

    return () => {
      cancelled = true;
      onAdapterReadyRef.current?.(null);
      unsubscribeViewport?.();
      adapter?.destroy();
      adapterRef.current = null;
      viewerRef.current = null;
      viewer.destroy();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- viewer lifecycle keys on the source identity only
  }, [sourceKey]);

  // Keep the canvas name in step with the prop without rebuilding the viewer.
  useEffect(() => {
    if (viewerRef.current) labelCanvas(viewerRef.current, ariaLabel);
  }, [ariaLabel]);

  // Keyboard shortcuts (parity with the retired viewer): + / - / 0.
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return;
      const adapter = adapterRef.current;
      if (!adapter) return;
      switch (e.key) {
        case '+':
        case '=':
          e.preventDefault();
          adapter.zoomIn();
          break;
        case '-':
          e.preventDefault();
          adapter.zoomOut();
          break;
        case '0':
          e.preventDefault();
          adapter.reset();
          break;
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, []);

  const buttonClass = clsx(
    'p-2 rounded-full transition-colors duration-150',
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
    'hover:bg-overlay-light text-text'
  );

  if (hasError) {
    return (
      <div
        className={clsx(
          'flex flex-col items-center justify-center h-full p-8',
          'bg-status-error-bg',
          className
        )}
      >
        <p className="text-status-error-text">{t('PLAYER.FAILED_TO_LOAD_IMAGE')}</p>
      </div>
    );
  }

  return (
    <div className={clsx('relative h-full overflow-hidden rounded-b-xl bg-surface', className)}>
      {/* OSD host — fills the shell; OSD manages its own canvas inside. The image role and
          name are set on OSD's canvas (see `labelCanvas`), not on this shell: the shell holds
          the zoom buttons, and focusable children inside role="img" are hidden from assistive
          technology (WCAG 4.1.2). */}
      <div ref={hostRef} className="absolute inset-0" data-testid="osd-host" />

      {isLoading && (
        <div className="absolute inset-0 flex items-center justify-center">
          <Spinner size="lg" />
        </div>
      )}

      {/* Proxy-ceiling indicator — magnified beyond the source's pixels. */}
      {!isLoading && beyondSource && (
        <div
          className={clsx(
            'absolute top-3 left-1/2 -translate-x-1/2 px-2.5 py-1 rounded-full',
            'bg-[var(--surface-bg)] surface-backdrop text-xs text-text-secondary'
          )}
          data-testid="fidelity-indicator"
        >
          {t('PLAYER.BEYOND_SOURCE_RESOLUTION')}
        </div>
      )}

      {/* Controls */}
      {!isLoading && (
        <div
          className={clsx(
            'absolute bottom-4 left-1/2 -translate-x-1/2',
            'flex items-center gap-2 px-4 py-2 rounded-full',
            'bg-[var(--surface-bg)] surface-backdrop shadow-lg'
          )}
        >
          <button
            type="button"
            onClick={() => adapterRef.current?.zoomOut()}
            className={buttonClass}
            aria-label={`${t('PLAYER.ZOOM_OUT')} (-)`}
            title={`${t('PLAYER.ZOOM_OUT')} (-)`}
          >
            <ZoomOut className="w-5 h-5" />
          </button>

          <span className="text-sm text-text min-w-[4rem] text-center">{toPercent(zoom)}</span>

          <button
            type="button"
            onClick={() => adapterRef.current?.zoomIn()}
            className={buttonClass}
            aria-label={`${t('PLAYER.ZOOM_IN')} (+)`}
            title={`${t('PLAYER.ZOOM_IN')} (+)`}
          >
            <ZoomIn className="w-5 h-5" />
          </button>

          <div className="w-px h-6 bg-border mx-2" />

          <button
            type="button"
            onClick={() => adapterRef.current?.fit()}
            className={buttonClass}
            aria-label={t('PLAYER.FIT_TO_SCREEN')}
            title={t('PLAYER.FIT_TO_SCREEN')}
          >
            <Maximize2 className="w-5 h-5" />
          </button>

          <button
            type="button"
            onClick={() => adapterRef.current?.reset()}
            className={buttonClass}
            aria-label={`${t('PLAYER.RESET_VIEW')} (0)`}
            title={`${t('PLAYER.RESET_VIEW')} (0)`}
          >
            <RotateCcw className="w-5 h-5" />
          </button>
        </div>
      )}
    </div>
  );
}
