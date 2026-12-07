/**
 * ReviewStatsCards — four summary tiles showing total / pending / approved /
 * rejected counts. Uses Surface cards with semantic status backgrounds for
 * the leading icon so glass + solid modes both read correctly.
 */

import { AlertCircle, CheckCircle2, ClipboardList, Clock } from 'lucide-react';
import { clsx } from 'clsx';
import { Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { ReviewStats } from '../types/review';

interface ReviewStatsCardsProps {
  /** Server-derived tallies; `null` when the summary is unavailable (renders "—"). */
  stats: ReviewStats | null;
}

type Tile = {
  key: string;
  label: string;
  value: number | null;
  icon: React.ComponentType<{ size?: number; className?: string }>;
  tone: 'primary' | 'warning' | 'success' | 'danger';
};

const toneClasses: Record<Tile['tone'], string> = {
  primary: 'bg-[var(--color-primary)]/15 text-[var(--color-primary)]',
  warning: 'bg-status-warning-bg text-status-warning-text',
  success: 'bg-status-success-bg text-status-success-text',
  danger: 'bg-status-error-bg text-status-error-text',
};

export function ReviewStatsCards({ stats }: ReviewStatsCardsProps) {
  const { t } = useI18n('review');

  const tiles: Tile[] = [
    {
      key: 'total',
      label: t('STATS.TOTAL'),
      value: stats?.total ?? null,
      icon: ClipboardList,
      tone: 'primary',
    },
    {
      key: 'pending',
      label: t('STATS.PENDING'),
      value: stats?.pending ?? null,
      icon: Clock,
      tone: 'warning',
    },
    {
      key: 'approved',
      label: t('STATS.APPROVED'),
      value: stats?.approved ?? null,
      icon: CheckCircle2,
      tone: 'success',
    },
    {
      key: 'rejected',
      label: t('STATS.REJECTED'),
      value: stats?.rejected ?? null,
      icon: AlertCircle,
      tone: 'danger',
    },
  ];

  return (
    <div
      className="grid gap-4 grid-cols-1 sm:grid-cols-2 md:grid-cols-4"
      data-onboarding="review-stats"
    >
      {tiles.map((tile) => {
        const Icon = tile.icon;
        return (
          <Surface key={tile.key} variant="card" className="p-4">
            <div className="flex items-center justify-between gap-3">
              <div className="min-w-0">
                <p className="text-xs font-semibold uppercase tracking-wide text-text-secondary">
                  {tile.label}
                </p>
                <p className="mt-1 text-2xl font-bold text-text">{tile.value ?? '\u2014'}</p>
              </div>
              <span
                className={clsx(
                  'inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-xl',
                  toneClasses[tile.tone]
                )}
                aria-hidden="true"
              >
                <Icon size={20} />
              </span>
            </div>
          </Surface>
        );
      })}
    </div>
  );
}
