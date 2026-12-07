/**
 * The arithmetic behind {@link ./VideoStage}: how the player and the marker-timeline
 * drawer share the centre column. Pure, so it is tested without a layout engine.
 */

/** The shape used when the asset does not report its dimensions. */
export const DEFAULT_ASPECT = 16 / 9;

/** The video is never squeezed below this height by dragging the drawer up. */
export const MIN_VIDEO_HEIGHT_PX = 220;

/** The drawer never shrinks below its header row. */
export const MIN_DRAWER_HEIGHT_PX = 30;

/** Width / height of the picture, from the asset's `typeMetadata`, else 16:9. */
export function videoAspect(typeMetadata: unknown): number {
  const meta = (typeMetadata ?? {}) as { width?: unknown; height?: unknown };
  const width = Number(meta.width);
  const height = Number(meta.height);
  if (Number.isFinite(width) && Number.isFinite(height) && width > 0 && height > 0) {
    return width / height;
  }
  return DEFAULT_ASPECT;
}

/**
 * The aspect ratio of a loaded video element, or null before it knows its size.
 * Rounded to 4 decimals so a re-fired event with the same size does not re-lay out.
 */
export function mediaShape(videoWidth: number, videoHeight: number): number | null {
  if (!(videoWidth > 0) || !(videoHeight > 0)) return null;
  return Math.round((videoWidth / videoHeight) * 10000) / 10000;
}

export interface StageInput {
  stageWidth: number;
  stageHeight: number;
  /** Height of the drag handle between the player and the drawer. */
  handle: number;
  aspect: number;
  /** The height the user dragged the drawer to, or null for the default. */
  preferredDrawer: number | null;
}

export interface StageLayout {
  video: { width: number; height: number };
  /** The drawer's maximum height: its content scrolls past it. */
  drawer: number;
  /** The drawer height the default gives: the video at the column's full width. */
  defaultDrawer: number;
  /** The range the handle may drag the drawer through. */
  minDrawer: number;
  maxDrawer: number;
}

/**
 * Lay the stage out: the video at the column's full width by default, the drawer
 * taking what that leaves; a dragged drawer height is honoured within limits.
 *
 * The video box always has the picture's shape and fits what the drawer leaves; the
 * player fills its box's width, so a box of the wrong shape would crop the picture.
 * Returns null until the stage has been measured.
 */
export function layoutStage(input: StageInput, drawerRendered: number): StageLayout | null {
  const { stageWidth, stageHeight, handle, aspect, preferredDrawer } = input;
  if (stageWidth <= 0 || stageHeight <= 0 || !(aspect > 0)) return null;

  const minDrawer = MIN_DRAWER_HEIGHT_PX;
  const maxDrawer = Math.max(
    minDrawer,
    stageHeight - handle - Math.min(MIN_VIDEO_HEIGHT_PX, stageHeight / 2)
  );
  const fullWidthVideo = stageWidth / aspect;
  const defaultDrawer = clamp(stageHeight - handle - fullWidthVideo, minDrawer, maxDrawer);
  const drawer = clamp(preferredDrawer ?? defaultDrawer, minDrawer, maxDrawer);

  // The drawer may render SHORTER than its maximum (few lanes, or collapsed); the
  // video gets that space back rather than leaving a gap.
  const used = drawerRendered > 0 ? Math.min(drawerRendered, drawer) + handle : 0;
  const available = stageHeight - used;
  // Width-limited: the full column width exactly (no rounding sliver at the edge).
  const video =
    available >= fullWidthVideo
      ? { width: Math.floor(stageWidth), height: Math.floor(fullWidthVideo) }
      : { width: Math.floor(available * aspect), height: Math.floor(available) };
  return { video, drawer, defaultDrawer, minDrawer, maxDrawer };
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}
