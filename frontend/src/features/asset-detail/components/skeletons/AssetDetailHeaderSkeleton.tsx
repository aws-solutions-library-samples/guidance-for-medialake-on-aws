/**
 * AssetDetailHeaderSkeleton Component
 *
 * Loading skeleton for the asset detail header.
 *
 * @requirements 1.3
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';

export interface AssetDetailHeaderSkeletonProps {
  /** Optional className */
  className?: string;
}

export function AssetDetailHeaderSkeleton({ className }: AssetDetailHeaderSkeletonProps) {
  const { t } = useI18n('common');

  return (
    <div
      className={clsx(
        'flex items-center justify-between gap-4 px-4 h-14 animate-pulse',
        'bg-[var(--surface-bg)] surface-backdrop border-b border-border',
        className
      )}
      role="status"
      aria-label={t('ACCESSIBILITY.LOADING_HEADER')}
    >
      {/* Left section: Breadcrumb skeleton */}
      <div className="flex items-center gap-3 min-w-0 flex-1">
        {/* Back button */}
        <div className="w-8 h-8 rounded-lg bg-surface" />

        {/* Breadcrumb segments */}
        <div className="flex items-center gap-2">
          <div className="w-16 h-4 rounded bg-surface" />
          <div className="w-3 h-3 rounded bg-surface/50" />
          <div className="w-24 h-4 rounded bg-surface" />
          <div className="w-3 h-3 rounded bg-surface/50" />
          <div className="w-32 h-4 rounded bg-surface" />
        </div>
      </div>

      {/* Center section: History and Navigation skeleton */}
      <div className="flex items-center gap-2">
        <div className="w-20 h-8 rounded-lg bg-surface" />
        <div className="w-24 h-8 rounded-lg bg-surface" />
      </div>

      {/* Right section: Actions skeleton */}
      <div className="flex items-center gap-2">
        <div className="w-16 h-8 rounded-lg bg-surface" />
        <div className="w-20 h-8 rounded-lg bg-surface" />
        <div className="w-8 h-8 rounded-lg bg-surface" />
      </div>
    </div>
  );
}
