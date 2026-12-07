/**
 * The one AssetViewer contract.
 *
 * Every viewer — video, image, audio, document — exposes this identical
 * imperative handle. The workspace shell, annotation layer, and decision panel
 * NEVER branch on asset type; they drive viewers exclusively through this
 * interface. Per-type behaviour is expressed through `capabilities`, not
 * `instanceof`/`type ===` checks.
 *
 * Coordinate law: the overlay projects normalised 0–1 geometry through
 * `getContentRect()` / `fromNormalized()`, and converts pointer coordinates to
 * normalised space through `toNormalized()`. `getContentRect()` returns the
 * *content* rectangle — the pixels actually occupied by media, EXCLUDING
 * letterbox bars and INCLUDING the current zoom/pan transform. No pixel
 * coordinates are ever stored.
 *
 * Playback law: one-way. The viewer emits `onTimeUpdate` into the store;
 * the store never drives the viewer reactively. Seeks happen only through
 * `seekTo()`.
 */

import type { AnchorKind } from '../../types/review';

/** A rectangle in CSS pixels relative to the viewport (as from getBoundingClientRect). */
export interface ContentRect {
  /** Left edge, px (viewport-relative). */
  left: number;
  /** Top edge, px (viewport-relative). */
  top: number;
  /** Width of the content region, px (post-zoom, letterbox excluded). */
  width: number;
  /** Height of the content region, px (post-zoom, letterbox excluded). */
  height: number;
}

/** A point in the viewer's content space, normalised to 0–1 (RV-2). */
export interface NormalizedPoint {
  x: number;
  y: number;
}

/** A point in CSS pixels (viewport-relative — e.g. a PointerEvent's clientX/Y). */
export interface PixelPoint {
  x: number;
  y: number;
}

/**
 * How the overlay should treat pointer input right now (pointer arbitration):
 * when an annotation tool is armed the overlay captures pointer events;
 * otherwise the viewer owns them (pan/zoom/scrub).
 */
export type InteractionMode = 'annotate' | 'inspect';

/**
 * Frame-accuracy context captured on video annotations. Populated from
 * the video viewer's media metadata at gesture-commit time.
 */
export interface FrameContext {
  /** Frames per second. */
  frameRate: number;
  /** `'constant'` (CFR) or `'variable'` (VFR). */
  frameRateMode: 'constant' | 'variable';
  /** Whether the timecode is drop-frame. */
  dropFrame: boolean;
}

/**
 * Per-type capability flags. The shell reads these to decide which tools and
 * affordances to offer — it never inspects the concrete viewer type.
 */
export interface ViewerCapabilities {
  /** Supports a playback timeline (video/audio) → timecode tools, seekTo(ms). */
  timeline: boolean;
  /** Supports zoom/pan (image) → getContentRect reflects the transform. */
  zoomPan: boolean;
  /** Supports discrete pages (document) → page anchors, page navigation. */
  pages: boolean;
  /** Supports frame stepping and reports a FrameContext (video). */
  frameStepping: boolean;
  /** Supports 2-D region drawing (image/video frame). */
  regionDrawing: boolean;
  /** Supports text-selection highlights (document). */
  textSelection: boolean;
  /** Anchor kinds this viewer can snap to when a segment rail entry is clicked. */
  anchorKinds: AnchorKind[];
}

/**
 * The imperative handle a viewer exposes to the workspace. Obtained via a
 * ref; stable for the life of the mounted viewer.
 */
export interface AssetViewerHandle {
  /** Per-type capabilities (never branch on concrete type; read these). */
  readonly capabilities: ViewerCapabilities;

  /**
   * The content rectangle right now — the media pixels excluding letterbox and
   * including zoom/pan. Returns `null` before the media has laid out.
   */
  getContentRect: () => ContentRect | null;

  /** Convert a viewport-pixel point to normalised 0–1 content space (gesture end). */
  toNormalized: (point: PixelPoint) => NormalizedPoint;

  /** Convert a normalised 0–1 content point to a viewport-pixel point (render). */
  fromNormalized: (point: NormalizedPoint) => PixelPoint;

  /**
   * Seek the viewer. For timeline viewers `positionMs` is a playback time; for
   * document viewers it is interpreted as a 1-based page (see `seekToPage`).
   * The store never calls this reactively — only in response to user intent
   * (segment-rail click, annotation focus).
   */
  seekTo: (positionMs: number) => void;

  /** Navigate a paged viewer to a 1-based page (no-op for non-paged viewers). */
  seekToPage?: (page: number) => void;

  /**
   * The frame context at the current position (video only; `null` otherwise).
   * Read at gesture-commit time to stamp video annotations.
   */
  getFrameContext: () => FrameContext | null;

  /** Step one frame forward/back (video only; no-op otherwise). */
  stepFrame?: (direction: 1 | -1) => void;

  /**
   * Subscribe to content-rect changes the viewer makes on its own — zoom/pan,
   * media load, intrinsic size discovery, page render — none of which resize or
   * scroll the DOM, so an overlay listening only for layout events would keep
   * projecting against a stale rect. Returns an unsubscribe function.
   */
  subscribeContentRect?: (listener: () => void) => () => void;
}

/** Events a viewer emits upward into the workspace. */
export interface AssetViewerEvents {
  /** One-way playback ingest: emits the current position in ms. */
  onTimeUpdate?: (positionMs: number) => void;
  /** Fired once the viewer's content has laid out and `getContentRect` is valid. */
  onReady?: () => void;
  /** Fired when the visible page changes (paged viewers). */
  onPageChange?: (page: number) => void;
}

/** The React asset shape a viewer needs to load its media. */
export interface ViewerAsset {
  assetId: string;
  /** Resolved/signed media URL (empty until resolved). */
  url: string;
  /**
   * The resolved representation's file format (`"mp4"`, `"mp3"`…), when the resolver
   * reported one. Lets the media viewers tell the player its container up front instead of
   * probing the bytes; see `canSkipMetadataResolution` in `@/shared/player`.
   */
  format?: string;
  /** MIME or friendly type used only for player selection at the registry edge. */
  type?: string | null;
  name?: string;
}

/** Common props every viewer component accepts. */
export interface AssetViewerProps {
  asset: ViewerAsset;
  events?: AssetViewerEvents;
  /** Ref to receive the imperative {@link AssetViewerHandle}. */
  handleRef?: React.Ref<AssetViewerHandle>;
  className?: string;
}
