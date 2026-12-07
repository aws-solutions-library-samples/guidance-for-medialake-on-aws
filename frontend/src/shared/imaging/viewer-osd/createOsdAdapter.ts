/**
 * createOsdAdapter — ViewerAdapter over an OpenSeadragon viewer.
 *
 * Implements the renderer-neutral contract from `../viewer-adapter`:
 * master-pixel-space geometry (proxies scaled INTO master space by
 * ratio), fit-relative zoom, dual-space pointer events, an overlay mount
 * that tracks the image frame, and interaction modes.
 */

import OpenSeadragon from 'openseadragon';
import type {
  ViewerAdapter,
  ViewerInteractionMode,
  ViewerPointerEvent,
  ViewerPointerType,
  ViewerSource,
  ViewerViewport,
} from '../viewer-adapter';

/** Multiplicative step for zoomIn/zoomOut (matches OSD button defaults). */
const ZOOM_STEP = 1.4;

type CanvasEventName = 'canvas-press' | 'canvas-drag' | 'canvas-release' | 'canvas-click';

const POINTER_EVENTS: Array<[CanvasEventName, ViewerPointerType]> = [
  ['canvas-press', 'down'],
  ['canvas-drag', 'move'],
  ['canvas-release', 'up'],
  ['canvas-click', 'click'],
];

export function createOsdAdapter(
  viewer: OpenSeadragon.Viewer,
  source: ViewerSource
): ViewerAdapter {
  let interactionMode: ViewerInteractionMode = 'navigate';
  let destroyed = false;

  // Dimensions — master space, with the displayed derivative as fallback

  /** Displayed source's pixel size (proxy or pyramid level 0). */
  const contentSize = (): { width: number; height: number } => {
    const item = viewer.world.getItemAt(0);
    if (!item) return { width: 1, height: 1 };
    const size = item.getContentSize();
    return { width: Math.max(1, size.x), height: Math.max(1, size.y) };
  };

  const getImageSize = (): { widthPx: number; heightPx: number } => {
    if (source.masterWidthPx && source.masterHeightPx) {
      return { widthPx: source.masterWidthPx, heightPx: source.masterHeightPx };
    }
    const { width, height } = contentSize();
    return { widthPx: width, heightPx: height };
  };

  /** Scale factor from displayed-derivative px to master px. */
  const masterScale = (): number => {
    const master = getImageSize();
    const displayed = contentSize();
    return master.widthPx / displayed.width;
  };

  // Viewport

  const getViewport = (): ViewerViewport => {
    const vp = viewer.viewport;
    const home = vp.getHomeZoom() || 1;
    const center = vp.getCenter(true);
    const imageCenter = vp.viewportToImageCoordinates(center);
    const { width, height } = contentSize();
    return {
      zoom: vp.getZoom(true) / home,
      centerX: imageCenter.x / width,
      centerY: imageCenter.y / height,
      rotation: vp.getRotation(),
    };
  };

  const setViewport = (next: Partial<ViewerViewport>, animate = true): void => {
    const vp = viewer.viewport;
    const immediately = !animate;
    if (next.zoom !== undefined) {
      vp.zoomTo(next.zoom * (vp.getHomeZoom() || 1), undefined, immediately);
    }
    if (next.centerX !== undefined || next.centerY !== undefined) {
      const current = getViewport();
      const { width, height } = contentSize();
      const point = viewer.viewport.imageToViewportCoordinates(
        (next.centerX ?? current.centerX) * width,
        (next.centerY ?? current.centerY) * height
      );
      vp.panTo(point, immediately);
    }
    if (next.rotation !== undefined) {
      vp.setRotation(next.rotation, immediately);
    }
    vp.applyConstraints(immediately);
  };

  // Pointer stream (dual-space)

  const pointerListeners = new Set<(event: ViewerPointerEvent) => void>();

  const toPointerEvent = (
    type: ViewerPointerType,
    position: OpenSeadragon.Point,
    originalEvent?: Event
  ): ViewerPointerEvent => {
    const viewportPoint = viewer.viewport.pointFromPixel(position, true);
    const imagePoint = viewer.viewport.viewportToImageCoordinates(viewportPoint);
    const scale = masterScale();
    const master = getImageSize();
    return {
      type,
      elementX: position.x,
      elementY: position.y,
      imageX: imagePoint.x * scale,
      imageY: imagePoint.y * scale,
      normalizedX: (imagePoint.x * scale) / master.widthPx,
      normalizedY: (imagePoint.y * scale) / master.heightPx,
      originalEvent,
    };
  };

  const canvasHandlers: Array<[CanvasEventName, (event: unknown) => void]> = POINTER_EVENTS.map(
    ([osdName, type]) => {
      const handler = (event: unknown) => {
        if (pointerListeners.size === 0) return;
        const e = event as { position?: OpenSeadragon.Point; originalEvent?: Event };
        if (!e.position) return;
        const pointerEvent = toPointerEvent(type, e.position, e.originalEvent);
        for (const listener of pointerListeners) listener(pointerEvent);
      };
      viewer.addHandler(osdName as never, handler as never);
      return [osdName, handler];
    }
  );

  // Viewport-change stream

  const viewportListeners = new Set<(viewport: ViewerViewport) => void>();
  const emitViewport = () => {
    if (viewportListeners.size === 0 || destroyed) return;
    const viewport = getViewport();
    for (const listener of viewportListeners) listener(viewport);
  };
  const viewportEvents = ['zoom', 'pan', 'rotate', 'resize', 'animation'] as const;
  for (const name of viewportEvents) {
    viewer.addHandler(name as never, emitViewport as never);
  }

  // Adapter

  return {
    source,
    getImageSize,
    getViewport,
    setViewport,

    zoomIn: () => {
      viewer.viewport.zoomBy(ZOOM_STEP);
      viewer.viewport.applyConstraints();
    },
    zoomOut: () => {
      viewer.viewport.zoomBy(1 / ZOOM_STEP);
      viewer.viewport.applyConstraints();
    },
    fit: () => {
      viewer.viewport.goHome();
    },
    reset: () => {
      viewer.viewport.setRotation(0, true);
      viewer.viewport.goHome();
    },

    onViewportChange: (listener) => {
      viewportListeners.add(listener);
      return () => viewportListeners.delete(listener);
    },

    onPointer: (listener) => {
      pointerListeners.add(listener);
      return () => pointerListeners.delete(listener);
    },

    mountOverlay: (element) => {
      const { width, height } = contentSize();
      viewer.addOverlay({
        element,
        location: viewer.viewport.imageToViewportRectangle(
          new OpenSeadragon.Rect(0, 0, width, height)
        ),
      });
      return () => {
        if (!destroyed) viewer.removeOverlay(element);
      };
    },

    setInteractionMode: (mode) => {
      interactionMode = mode;
      // Overlay tooling owns gestures — suspend OSD's own pan/zoom drag.
      viewer.setMouseNavEnabled(mode === 'navigate');
    },
    getInteractionMode: () => interactionMode,

    destroy: () => {
      if (destroyed) return;
      destroyed = true;
      for (const [name, handler] of canvasHandlers) {
        viewer.removeHandler(name as never, handler as never);
      }
      for (const name of viewportEvents) {
        viewer.removeHandler(name as never, emitViewport as never);
      }
      viewportListeners.clear();
      pointerListeners.clear();
    },
  };
}
