/**
 * ViewerAdapter — the renderer-neutral viewer contract.
 *
 *  (v3.2 A-14).
 *
 * This module is the consumption contract for everything that mounts OVER
 * a viewer (the reviews branch's annotations-ui, future overlays): tooling
 * written against this interface works over any renderer that implements
 * it (viewer-osd today; a video adapter later).
 *
 * HARD RULE (dependency-cruiser): this module imports NO
 * renderer (no openseadragon, konva, react-easy-crop) and nothing from the
 * other imaging modules. Types + pure helpers only.
 *
 * Coordinate model:
 * - The MASTER pixel space is the authoritative geometry space: coordinates
 *   are expressed against the original's `masterWidthPx × masterHeightPx`,
 *   regardless of which derivative (proxy / tile pyramid) is displayed.
 *   Proxies are scaled INTO master space by the adapter.
 * - Pointer events carry dual-space positions: element px (for UI) and
 *   master px + normalized 0..1 (for geometry).
 * - Rotation is applied at projection time — stored geometry is unrotated.
 */

// Source

/** What the viewer displays. Exactly one of `url` / `dziPath` drives it. */
export interface ViewerSource {
  /** Plain raster URL (viewing proxy) — the untiled path. */
  url?: string;
  /** DZI descriptor path (`/media/tiles/{key}/image.dzi`) — the tiled path. */
  dziPath?: string;
  /** True when a tile pyramid backs the viewer (`Boolean(dziPath)`). */
  tiled: boolean;
  /**
   * Master pixel dimensions from version technical metadata. When absent
   * (older assets), the displayed derivative's natural size stands in as
   * master space — geometry against it is still self-consistent.
   */
  masterWidthPx?: number;
  masterHeightPx?: number;
}

// Viewport

/** The visible-region model, renderer-independent. */
export interface ViewerViewport {
  /** Zoom as a multiple of the fit-to-screen zoom (1 = fit). */
  zoom: number;
  /** View center in normalized image coordinates (0..1 per axis). */
  centerX: number;
  centerY: number;
  /** Clockwise degrees (projection-time only — never baked into geometry). */
  rotation: number;
}

// Pointer events (dual-space)

export type ViewerPointerType = 'down' | 'move' | 'up' | 'click';

export interface ViewerPointerEvent {
  type: ViewerPointerType;
  /** Position in the viewer element's CSS pixel space. */
  elementX: number;
  elementY: number;
  /** Position in MASTER pixel space (see ViewerSource dimension fallback). */
  imageX: number;
  imageY: number;
  /** Position normalized to 0..1 of master space (percent-fallback basis). */
  normalizedX: number;
  normalizedY: number;
  /** The DOM event that produced this, when one exists. */
  originalEvent?: Event;
}

// Interaction modes

/**
 * 'navigate' — pan/zoom gestures belong to the viewer (default).
 * 'overlay'  — gestures are captured by mounted overlay tooling (drawing);
 *              the viewer suspends its own drag handling.
 */
export type ViewerInteractionMode = 'navigate' | 'overlay';

// Adapter

export interface ViewerAdapter {
  /** The source this adapter was configured with. */
  readonly source: ViewerSource;

  /** Master-space dimensions in effect (metadata or derivative fallback). */
  getImageSize(): { widthPx: number; heightPx: number };

  // Viewport -----------------------------------------------------------
  getViewport(): ViewerViewport;
  /** Apply a partial viewport; unspecified fields keep their value. */
  setViewport(viewport: Partial<ViewerViewport>, animate?: boolean): void;
  zoomIn(): void;
  zoomOut(): void;
  /** Fit the full image in the element (zoom = 1, centered). */
  fit(): void;
  /** Fit + clear rotation. */
  reset(): void;
  /** Subscribe to viewport changes. Returns an unsubscribe function. */
  onViewportChange(listener: (viewport: ViewerViewport) => void): () => void;

  // Pointer ------------------------------------------------------------
  /** Dual-space pointer stream. Returns an unsubscribe function. */
  onPointer(listener: (event: ViewerPointerEvent) => void): () => void;

  // Overlay ------------------------------------------------------------
  /**
   * Mount an element that tracks the image's coordinate frame (scales and
   * moves with pan/zoom, covering the full image bounds). This is the
   * annotations-ui attachment surface. Returns an unmount function.
   */
  mountOverlay(element: HTMLElement): () => void;

  // Modes --------------------------------------------------------------
  setInteractionMode(mode: ViewerInteractionMode): void;
  getInteractionMode(): ViewerInteractionMode;

  // Lifecycle ----------------------------------------------------------
  destroy(): void;
}
