/**
 * ToastProgress — optional progress bar for a toast.
 *
 * Two modes:
 *  - **task**: determinate bar driven by an externally supplied `progress`
 *    percent (uploads/imports/media processing).
 *  - **lifetime**: a bar that depletes from 100% → 0% over the toast's timeout,
 *    recreating react-toastify-style auto-dismiss feedback. Pauses when the
 *    toast region is hovered/focused (React Aria pauses the timer too), so we
 *    honor a `paused` flag to keep the visual in sync.
 *
 * Colored with the same status token as the toast severity for a consistent
 * severity language across the product.
 */

import { useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import type { ToastSeverity } from './policy';

const severityBar: Record<ToastSeverity, string> = {
  success: 'bg-[var(--dt-status-success-text)]',
  error: 'bg-[var(--dt-status-error-text)]',
  warning: 'bg-[var(--dt-status-warning-text)]',
  info: 'bg-[var(--dt-status-info-text)]',
  loading: 'bg-[var(--color-primary)]',
};

export interface ToastProgressProps {
  severity: ToastSeverity;
  /** Task-progress percent [0..100]. When provided, renders a determinate bar. */
  progress?: number;
  /** Lifetime timeout in ms. When provided (and no `progress`), depletes over time. */
  lifetimeMs?: number;
  /** Pause the lifetime animation (region hovered/focused). */
  paused?: boolean;
}

export function ToastProgress({ severity, progress, lifetimeMs, paused }: ToastProgressProps) {
  const isTask = typeof progress === 'number';

  // Lifetime countdown: track remaining time, pausing when `paused`.
  const [pct, setPct] = useState(100);
  const startRef = useRef<number>(0);
  const remainingRef = useRef<number>(lifetimeMs ?? 0);

  useEffect(() => {
    if (isTask || !lifetimeMs || lifetimeMs <= 0) return;
    if (paused) {
      // Freeze: bank the elapsed portion.
      if (startRef.current > 0) {
        remainingRef.current = Math.max(0, remainingRef.current - (Date.now() - startRef.current));
      }
      return;
    }
    startRef.current = Date.now();
    let raf = 0;
    const tick = () => {
      const elapsed = Date.now() - startRef.current;
      const remaining = Math.max(0, remainingRef.current - elapsed);
      setPct((remaining / lifetimeMs) * 100);
      if (remaining > 0) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [isTask, lifetimeMs, paused]);

  if (!isTask && (!lifetimeMs || lifetimeMs <= 0)) return null;

  const width = isTask ? Math.max(0, Math.min(100, progress!)) : pct;

  return (
    <div
      className="mt-2 h-1 w-full overflow-hidden rounded-full bg-[var(--surface-border)]"
      role="progressbar"
      aria-valuenow={Math.round(width)}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-label={isTask ? 'Task progress' : 'Time remaining'}
    >
      <div
        className={clsx('h-full rounded-full', severityBar[severity])}
        style={{ width: `${width}%`, transition: isTask ? 'width 200ms linear' : undefined }}
      />
    </div>
  );
}
