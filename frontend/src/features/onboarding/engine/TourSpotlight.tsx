/**
 * TourSpotlight — dims the page around the current target.
 *
 * Four fixed rectangles frame the target instead of one clip-path overlay, so the
 * hole is a real gap in the DOM: when a step is interactive the user's click lands
 * on the actual element (no synthetic event re-dispatch, no `inert` on the app),
 * which is what lets a step say "click Assets" and mean it. A non-interactive step
 * covers the hole with a transparent blocker so a stray click cannot wander off.
 *
 * Clicking the dimmed area does nothing on purpose — a tour that vanishes on a
 * misclick is a tour nobody finishes. Ending is always an explicit button or Esc.
 */

import { clsx } from 'clsx';

export interface SpotlightRect {
  top: number;
  left: number;
  width: number;
  height: number;
}

const PADDING = 6;

/** Overlay z-order: above the app chrome (z-20) and dialogs (z-50). */
export const TOUR_Z = 60;

export function TourSpotlight({
  rect,
  interactive,
}: {
  /** Target bounds, or null for a fully dimmed page (centered step). */
  rect: SpotlightRect | null;
  interactive: boolean;
}) {
  // Position changes are NOT animated: top/left/width/height are layout properties,
  // and animating them repaints every frame (repo rule: transform/opacity only).
  const dim = 'fixed bg-overlay-backdrop';
  const style = { zIndex: TOUR_Z } as const;

  if (!rect) {
    return (
      <div
        aria-hidden="true"
        data-testid="tour-dim"
        className={clsx(dim, 'inset-0')}
        style={style}
      />
    );
  }

  const top = Math.max(rect.top - PADDING, 0);
  const left = Math.max(rect.left - PADDING, 0);
  const width = rect.width + PADDING * 2;
  const height = rect.height + PADDING * 2;
  const bottom = top + height;
  const right = left + width;

  return (
    <div aria-hidden="true" data-testid="tour-spotlight">
      {/* top */}
      <div className={dim} style={{ ...style, top: 0, left: 0, right: 0, height: top }} />
      {/* bottom */}
      <div className={dim} style={{ ...style, top: bottom, left: 0, right: 0, bottom: 0 }} />
      {/* left */}
      <div className={dim} style={{ ...style, top, left: 0, width: left, height }} />
      {/* right */}
      <div className={dim} style={{ ...style, top, left: right, right: 0, height }} />
      {/* the hole: covered unless the step lets the user act on the target */}
      {!interactive && (
        <div
          data-testid="tour-hole-blocker"
          className="fixed"
          style={{ ...style, top, left, width, height }}
        />
      )}
      {/* focus ring around the target — never intercepts the pointer */}
      <div
        className={clsx(
          'pointer-events-none fixed rounded-lg ring-2 ring-primary ring-offset-2 ring-offset-transparent',
          interactive && 'animate-pulse'
        )}
        style={{ ...style, top, left, width, height }}
      />
    </div>
  );
}
