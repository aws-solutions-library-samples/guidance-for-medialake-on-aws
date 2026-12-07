/**
 * Shared styling for floating "chrome" overlays on the workflow canvas —
 * the top-left header, bottom-center control bar, minimap caption, etc.
 *
 * Keeps all glass-surface floating panels visually consistent. Mirrors the
 * pattern established by `surfaceClasses()` in `@/config/surface`.
 *
 * Two variants:
 *   - `solid` (default) — full glass pill: bg, border, shadow. Use for
 *     interactive toolbars (bottom-center action bar, canvas controls).
 *   - `ghost` — transparent, no border, no shadow. Use for metadata-only
 *     regions that should read as text floating directly on the canvas
 *     (e.g. the workflow header's name + caption cluster).
 *
 * Usage:
 *   <div className={canvasChromeClasses()}>...</div>
 *   <div className={canvasChromeClasses({ padding: 'sm' })}>...</div>
 *   <div className={canvasChromeClasses({ variant: 'ghost', padding: 'none' })}>...</div>
 */
import clsx from 'clsx';

export interface CanvasChromeOptions {
  /** Visual weight. `solid` = glass pill; `ghost` = transparent. */
  variant?: 'solid' | 'ghost';
  /** Rounding — `xl` default matches existing header/control-bar styling. */
  rounded?: 'lg' | 'xl' | '2xl';
  /** Internal padding. `md` = px-4 py-2, matching existing chrome. */
  padding?: 'none' | 'sm' | 'md' | 'lg';
  /** Extra classes appended by caller. */
  className?: string;
}

const ROUNDED: Record<NonNullable<CanvasChromeOptions['rounded']>, string> = {
  lg: 'rounded-lg',
  xl: 'rounded-xl',
  '2xl': 'rounded-2xl',
};

const PADDING: Record<NonNullable<CanvasChromeOptions['padding']>, string> = {
  none: '',
  sm: 'px-3 py-1.5',
  md: 'px-4 py-2',
  lg: 'px-5 py-3',
};

const SOLID_SURFACE =
  'bg-[var(--surface-bg)] surface-backdrop surface-noise ' +
  'border border-[var(--surface-border)] ' +
  'shadow-[0_8px_32px_var(--surface-shadow)]';

/**
 * Returns Tailwind classes for a floating canvas chrome surface.
 */
export function canvasChromeClasses(options: CanvasChromeOptions = {}): string {
  const { variant = 'solid', rounded = 'xl', padding = 'md', className } = options;

  return clsx(variant === 'solid' && SOLID_SURFACE, ROUNDED[rounded], PADDING[padding], className);
}
