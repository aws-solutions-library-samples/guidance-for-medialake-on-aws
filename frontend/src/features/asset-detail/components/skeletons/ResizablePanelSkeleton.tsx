/**
 * ResizablePanelSkeleton Component
 *
 * Loading skeleton for resizable metadata panels.
 *
 * @requirements 1.3
 */

import { clsx } from 'clsx';

export interface ResizablePanelSkeletonProps {
  /** Panel position */
  position: 'left' | 'right';
  /** Panel width */
  width?: number;
  /** Optional className */
  className?: string;
}

export function ResizablePanelSkeleton({
  position,
  width = 320,
  className,
}: ResizablePanelSkeletonProps) {
  const isLeft = position === 'left';

  return (
    <div
      className={clsx(
        'flex flex-col h-full animate-pulse',
        'surface-backdrop bg-[var(--surface-bg)] border-border',
        isLeft ? 'border-r' : 'border-l',
        className
      )}
      style={{ width }}
      role="status"
      aria-label={`Loading ${position} panel`}
    >
      {/* Panel header skeleton */}
      <div className="p-4">
        <div className="w-32 h-5 rounded bg-surface mb-4" />

        {/* Metadata sections skeleton */}
        {[1, 2, 3].map((section) => (
          <div key={section} className="mb-4">
            {/* Section header */}
            <div className="flex items-center gap-2 py-3">
              <div className="w-4 h-4 rounded bg-surface" />
              <div className="w-24 h-4 rounded bg-surface" />
            </div>

            {/* Section fields */}
            <div className="space-y-3 pl-6">
              {[1, 2, 3, 4].map((field) => (
                <div key={field} className="flex flex-col gap-1">
                  <div className="w-16 h-3 rounded bg-surface/50" />
                  <div
                    className="h-4 rounded bg-surface"
                    style={{ width: `${60 + Math.random() * 40}%` }}
                  />
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
