/**
 * BrandMark — the Media Lake logo.
 *
 * The exact artwork used for the browser favicon (`frontend/public/favicon.svg`):
 * a peak above two lake ripples. Kept in sync by hand — if the favicon paths
 * change, mirror them here.
 *
 * The stroke is `currentColor` rather than the favicon's hardcoded blue so the
 * mark inherits the active theme's semantic color (callers set `text-primary`,
 * `text-text`, …) and stays legible across all themes and both color modes.
 */

export interface BrandMarkProps {
  /** Sizing / color classes, e.g. `h-6 w-6 text-primary`. */
  className?: string;
  /**
   * Accessible name. Omit for a decorative mark that sits next to a visible
   * "Media Lake" label — the icon is then hidden from assistive tech.
   */
  label?: string;
}

export function BrandMark({ className, label }: BrandMarkProps) {
  const isDecorative = label === undefined;

  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
      role={isDecorative ? undefined : 'img'}
      aria-hidden={isDecorative ? true : undefined}
      aria-label={label}
    >
      <path d="m8 3 4 8 5-5 5 15H2L8 3z" />
      <path d="M4.14 15.08c2.62-1.57 5.24-1.43 7.86.42 2.74 1.94 5.49 2 8.23.19" />
    </svg>
  );
}
