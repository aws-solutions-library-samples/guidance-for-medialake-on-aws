/**
 * ImageViewer — zoom/pan image viewer.
 *
 * Exposes the one {@link AssetViewerHandle}. `getContentRect()` returns the
 * media pixels excluding letterbox and INCLUDING the current zoom/pan transform
 * so the overlay projects normalised geometry correctly at any
 * zoom. Has no timeline — `seekTo`/`getFrameContext` are inert.
 */

import { useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { Minus, Plus, RotateCcw } from 'lucide-react';
import { Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { containRect, fromNormalized, toNormalized } from './geometry';
import { createContentRectNotifier } from './contentRectNotifier';
import type { AssetViewerHandle, AssetViewerProps, ContentRect, ViewerCapabilities } from './types';

const CAPABILITIES: ViewerCapabilities = {
  timeline: false,
  zoomPan: true,
  pages: false,
  frameStepping: false,
  regionDrawing: true,
  textSelection: false,
  anchorKinds: ['REGION'],
};

const MIN_ZOOM = 1;
const MAX_ZOOM = 8;
const ZOOM_STEP = 0.5;

export function ImageViewer({ asset, events, handleRef, className }: AssetViewerProps) {
  const { t } = useI18n('review');
  const containerRef = useRef<HTMLDivElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [loaded, setLoaded] = useState(false);

  /** Content rect = letterbox-contained base rect scaled by zoom + panned. */
  const computeContentRect = useCallback((): ContentRect | null => {
    const container = containerRef.current;
    const img = imgRef.current;
    if (!container || !img || !img.naturalWidth) return null;
    const cb = container.getBoundingClientRect();
    const base = containRect(cb.width, cb.height, img.naturalWidth, img.naturalHeight);
    const width = base.width * zoom;
    const height = base.height * zoom;
    // Keep the zoom centred on the container, then apply pan.
    const left = cb.left + base.left - (width - base.width) / 2 + pan.x;
    const top = cb.top + base.top - (height - base.height) / 2 + pan.y;
    return { left, top, width, height };
  }, [zoom, pan]);

  // Stable handle (deps []) — reads the latest content-rect closure via a ref so
  // the shell can safely read the handle at render time. The ref is
  // updated in an effect, never during render.
  const latest = useRef(computeContentRect);
  useEffect(() => {
    latest.current = computeContentRect;
  }, [computeContentRect]);

  // Zoom/pan is a CSS transform and the image load fills in naturalWidth —
  // neither resizes nor scrolls anything, so tell subscribers (the annotation
  // overlay) explicitly. Runs after `latest` is updated above.
  const [rectNotifier] = useState(createContentRectNotifier);
  useEffect(() => {
    rectNotifier.notify();
  }, [computeContentRect, loaded, rectNotifier]);

  useImperativeHandle(
    handleRef,
    (): AssetViewerHandle => ({
      capabilities: CAPABILITIES,
      getContentRect: () => latest.current(),
      toNormalized: (point) => {
        const rect = latest.current();
        return rect ? toNormalized(rect, point) : { x: 0, y: 0 };
      },
      fromNormalized: (point) => {
        const rect = latest.current();
        return rect ? fromNormalized(rect, point) : { x: 0, y: 0 };
      },
      seekTo: () => {},
      getFrameContext: () => null,
      subscribeContentRect: rectNotifier.subscribe,
    }),
    [rectNotifier]
  );

  useEffect(() => {
    if (loaded) events?.onReady?.();
  }, [loaded, events]);

  // Pointer-drag panning (only meaningful when zoomed in).
  const dragState = useRef<{ x: number; y: number; panX: number; panY: number } | null>(null);
  const onPointerDown = (e: React.PointerEvent) => {
    if (zoom <= 1) return;
    dragState.current = { x: e.clientX, y: e.clientY, panX: pan.x, panY: pan.y };
    (e.target as Element).setPointerCapture?.(e.pointerId);
  };
  const onPointerMove = (e: React.PointerEvent) => {
    const d = dragState.current;
    if (!d) return;
    setPan({ x: d.panX + (e.clientX - d.x), y: d.panY + (e.clientY - d.y) });
  };
  const onPointerUp = () => {
    dragState.current = null;
  };

  const zoomIn = () => setZoom((z) => Math.min(MAX_ZOOM, z + ZOOM_STEP));
  const zoomOut = () => setZoom((z) => Math.max(MIN_ZOOM, z - ZOOM_STEP));
  const resetView = () => {
    setZoom(1);
    setPan({ x: 0, y: 0 });
  };

  return (
    <div className={clsx('relative flex h-full w-full flex-col', className)}>
      <div
        ref={containerRef}
        className="relative flex flex-1 items-center justify-center overflow-hidden"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        style={{ cursor: zoom > 1 ? 'grab' : 'default' }}
      >
        <img
          ref={imgRef}
          src={asset.url}
          alt={asset.name ?? t('WORKSPACE.VIEWER.IMAGE_ALT')}
          onLoad={() => setLoaded(true)}
          draggable={false}
          className="max-h-full max-w-full select-none object-contain"
          style={{ transform: `scale(${zoom}) translate(${pan.x / zoom}px, ${pan.y / zoom}px)` }}
        />
      </div>
      <div className="absolute bottom-3 right-3 flex items-center gap-1 rounded-md bg-[var(--surface-elevated-bg)] p-1 shadow-[0_2px_8px_var(--surface-shadow)]">
        <Button
          variant="ghost"
          size="sm"
          onPress={zoomOut}
          isDisabled={zoom <= MIN_ZOOM}
          aria-label={t('WORKSPACE.VIEWER.ZOOM_OUT')}
        >
          <Minus size={16} />
        </Button>
        <span className="min-w-[3ch] text-center text-xs text-text-secondary">
          {Math.round(zoom * 100)}%
        </span>
        <Button
          variant="ghost"
          size="sm"
          onPress={zoomIn}
          isDisabled={zoom >= MAX_ZOOM}
          aria-label={t('WORKSPACE.VIEWER.ZOOM_IN')}
        >
          <Plus size={16} />
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onPress={resetView}
          aria-label={t('WORKSPACE.VIEWER.RESET_VIEW')}
        >
          <RotateCcw size={16} />
        </Button>
      </div>
    </div>
  );
}

export default ImageViewer;
