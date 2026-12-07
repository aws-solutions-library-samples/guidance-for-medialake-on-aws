/**
 * CardProgressBar — thin determinate progress strip under the media area.
 *
 * Rendered only while `progress` is a number (uploading/processing).
 * GPU-only animation: the fill moves via transform scaleX, never width.
 */

import { clsx } from 'clsx';

export interface CardProgressBarProps {
  /** 0..100. undefined ⇒ renders nothing. */
  progress?: number;
  className?: string;
}

export function CardProgressBar({ progress, className }: CardProgressBarProps) {
  if (progress === undefined || Number.isNaN(progress)) return null;
  const clamped = Math.max(0, Math.min(100, progress));

  return (
    <div
      role="progressbar"
      aria-valuenow={Math.round(clamped)}
      aria-valuemin={0}
      aria-valuemax={100}
      className={clsx('h-1 w-full overflow-hidden bg-card-progress-track', className)}
      data-slot="card-progress-bar"
    >
      <div
        className="h-full w-full origin-left bg-card-progress-fill transition-transform duration-300 ease-out"
        style={{ transform: `scaleX(${clamped / 100})` }}
      />
    </div>
  );
}
