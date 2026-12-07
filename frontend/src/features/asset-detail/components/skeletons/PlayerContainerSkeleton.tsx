/**
 * PlayerContainerSkeleton Component
 *
 * Loading skeleton for the player container.
 *
 * @requirements 1.3
 */

import { clsx } from 'clsx';
import { Loader2 } from 'lucide-react';
import { useI18n } from '@/i18n';

export interface PlayerContainerSkeletonProps {
  /** Optional className */
  className?: string;
}

export function PlayerContainerSkeleton({ className }: PlayerContainerSkeletonProps) {
  const { t } = useI18n(['common']);

  return (
    <div
      className={clsx(
        'flex flex-col items-center justify-center h-full animate-pulse',
        'bg-surface',
        className
      )}
      role="status"
      aria-label={t('LOADING.PLAYER')}
    >
      {/* Player area skeleton */}
      <div className="relative w-full max-w-4xl aspect-video mx-auto">
        {/* Video frame skeleton */}
        <div className="absolute inset-0 rounded-lg bg-surface" />

        {/* Loading spinner */}
        <div className="absolute inset-0 flex items-center justify-center">
          <Loader2 className="w-12 h-12 animate-spin text-text-secondary" />
        </div>

        {/* Play button skeleton */}
        <div className="absolute inset-0 flex items-center justify-center">
          <div className="w-16 h-16 rounded-full bg-surface" />
        </div>
      </div>

      {/* Controls skeleton */}
      <div className="w-full max-w-4xl mt-4 px-4">
        {/* Progress bar */}
        <div className="w-full h-1 rounded-full bg-surface mb-3" />

        {/* Control buttons */}
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <div className="w-10 h-10 rounded-lg bg-surface" />
            <div className="w-10 h-10 rounded-lg bg-surface" />
            <div className="w-24 h-4 rounded bg-surface" />
          </div>

          <div className="flex items-center gap-2">
            <div className="w-10 h-10 rounded-lg bg-surface" />
            <div className="w-10 h-10 rounded-lg bg-surface" />
            <div className="w-10 h-10 rounded-lg bg-surface" />
          </div>
        </div>
      </div>

      {/* Loading text */}
      <p className="mt-4 text-sm text-text-secondary">{t('LOADING.PLAYER')}</p>
    </div>
  );
}
