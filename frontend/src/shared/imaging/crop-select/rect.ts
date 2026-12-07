/**
 * crop-select — pure rect math (renderer-free).
 *
 * The crop UI operates on a DISPLAYED derivative (the viewing proxy);
 * stored geometry is MASTER pixel space (the coordinate
 * model). These helpers convert between the two.
 */

/** A pixel-space rectangle. */
export interface PixelRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

/**
 * Scale a rect measured against the displayed image's natural pixels into
 * master pixel space, clamped to the master bounds. When master dims are
 * unknown, the displayed space stands in as master space (identity).
 */
export function toMasterRect(
  displayed: PixelRect,
  naturalWidth: number,
  naturalHeight: number,
  masterWidthPx?: number,
  masterHeightPx?: number
): PixelRect {
  const scaleX = masterWidthPx && naturalWidth > 0 ? masterWidthPx / naturalWidth : 1;
  const scaleY = masterHeightPx && naturalHeight > 0 ? masterHeightPx / naturalHeight : 1;
  const maxW = masterWidthPx ?? naturalWidth;
  const maxH = masterHeightPx ?? naturalHeight;

  const x = Math.max(0, Math.round(displayed.x * scaleX));
  const y = Math.max(0, Math.round(displayed.y * scaleY));
  return {
    x: Math.min(x, Math.max(0, maxW - 1)),
    y: Math.min(y, Math.max(0, maxH - 1)),
    width: Math.max(1, Math.min(Math.round(displayed.width * scaleX), maxW - x)),
    height: Math.max(1, Math.min(Math.round(displayed.height * scaleY), maxH - y)),
  };
}
