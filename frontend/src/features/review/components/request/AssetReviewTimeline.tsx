/**
 * AssetReviewTimeline — the asset-side review list for the Reviews tab.
 *
 * Lists reviews for a single asset (`GET reviews?assetId=`) with a status chip
 * and, when the review is segmented, per-segment decision chips derived from the
 * `segmentStates` map. Read-only: opening the full workspace is the
 * `$reviewId` route's job (out of scope for this ticket).
 *
 * NOTE: the list endpoint is projection-backed, so item ids arrive as `id`
 * (not `reviewId`); we normalize with a fallback.
 */

import { useMemo } from 'react';
import { useI18n } from '@/i18n';
import { Badge, Spinner } from '@/shared/components/ui/primitives';
import { useReviews } from '../../api';
import type { Review, ReviewStatus, SubjectDecision } from '../../types/review';
import {
  segmentDecisionBadgeVariant,
  segmentDecisionKey,
  statusBadgeVariant,
  statusKey,
} from '../../utils/review-formatters';

export interface AssetReviewTimelineProps {
  assetId: string;
}

/** Projection list rows carry `id`; single-item reads carry `reviewId`. */
type ReviewRow = Review & { id?: string; segmentLabels?: string[] };

function rowId(row: ReviewRow): string {
  return row.reviewId ?? row.id ?? '';
}

export function AssetReviewTimeline({ assetId }: AssetReviewTimelineProps) {
  const { t } = useI18n(['review', 'common']);
  const { data, isLoading, error } = useReviews({ assetId });

  const reviews = useMemo(() => (data ?? []) as ReviewRow[], [data]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-8">
        <Spinner size="md" label={t('DETAIL.LOADING')} />
      </div>
    );
  }

  if (error) {
    return (
      <p className="text-xs text-[var(--color-text-secondary)]">
        {t('REQUEST.TIMELINE.LOAD_FAILED')}
      </p>
    );
  }

  if (reviews.length === 0) {
    return (
      <p className="text-xs text-[var(--color-text-tertiary)]" data-testid="asset-reviews-empty">
        {t('REQUEST.TIMELINE.EMPTY')}
      </p>
    );
  }

  return (
    <ul className="space-y-2" data-testid="asset-review-timeline">
      {reviews.map((review) => {
        const id = rowId(review);
        // The list projection carries aggregate per-subject counts, not the
        // per-subject rows: one chip per decision bucket that has subjects in it.
        const counts = review.subjectCounts;
        const segmentStates: Array<[SubjectDecision, number]> = counts
          ? (
              [
                ['approved', counts.approved],
                ['rejected', counts.rejected],
                ['undecided', Math.max(counts.total - counts.decided, 0)],
              ] as Array<[SubjectDecision, number]>
            ).filter(([, n]) => n > 0)
          : [];
        return (
          <li
            key={id}
            className="rounded-lg border border-border bg-surface/60 p-2"
            data-testid="asset-review-row"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="truncate text-sm text-[var(--color-text)]">
                {review.title || id}
              </span>
              <Badge variant={statusBadgeVariant(review.status as ReviewStatus)}>
                {t(statusKey(review.status as ReviewStatus))}
              </Badge>
            </div>

            {segmentStates.length > 0 && (
              <div className="mt-1 flex flex-wrap gap-1" data-testid="segment-chips">
                {segmentStates.map(([decision, n]) => (
                  <Badge key={decision} variant={segmentDecisionBadgeVariant(decision)}>
                    {`${t(segmentDecisionKey(decision))} ${n}`}
                  </Badge>
                ))}
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
}
