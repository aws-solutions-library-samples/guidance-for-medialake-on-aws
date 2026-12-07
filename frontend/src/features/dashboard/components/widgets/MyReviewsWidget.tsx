/**
 * MyReviewsWidget Component
 *
 * Displays the current user's open review assignments, backed by the review
 * service's My Reviews filter (`GET reviews/filters/my-reviews/reviews`: the
 * caller's open assignment rows, the same source as the review page's My Reviews
 * entry and its badge). Only open assignments (pending / in_progress) are listed:
 * finalizing decisions drop reviews out server-side, so no client-side status
 * filtering is needed.
 *
 * Rows show title + status, priority (urgent/high only — normal/low is
 * visual noise at this density), and the due date as a locale-aware relative
 * time (danger-tinted when overdue). Clicking a row opens the review detail;
 * the footer links to the full review workspace.
 *
 * Config: `maxItems` (number) — max rows, default 10, served as `pageSize`.
 */

import { useMemo } from 'react';
import { ClipboardCheck } from 'lucide-react';
import { motion } from 'framer-motion';
import { useNavigate } from '@tanstack/react-router';
import { useQuery, useQueryErrorResetBoundary } from '@tanstack/react-query';
import { reviewKeys } from '@/features/review/api/reviewKeys';
import type { Review, ReviewListSummary } from '@/features/review/types/review';
import {
  statusBadgeVariant,
  statusKey,
  priorityBadgeVariant,
  priorityKey,
} from '@/features/review/utils/review-formatters';
import { api } from '@/shared/api';
import type { ApiListResponse } from '@/shared/api';
import { formatRelativeTime } from '@/shared/utils';
import { useI18n } from '@/i18n';
import { Badge, Button, Skeleton } from '@/shared/components/ui/primitives';
import { EmptyState } from '../EmptyState';
import { WidgetContentGrid } from '../WidgetContentGrid';
import type { BaseWidgetProps } from '../../types';
import { useWidgetConfig } from '../../hooks/useWidgetConfig';

const FALLBACK_MAX_ITEMS = 10;
const CARD_HEIGHT = 44;
const CARD_GAP = 8;

/** The system My Reviews filter: the caller's own open assignments. */
const MY_REVIEWS_FILTER_ID = 'my-reviews';

/** Server list envelope with the reviews `meta.summary` extension. */
type ReviewListEnvelope = ApiListResponse<Review> & {
  meta?: { summary?: ReviewListSummary };
};

export function MyReviewsWidget({ widgetId }: BaseWidgetProps) {
  const { t } = useI18n(['dashboard', 'review', 'common']);
  const navigate = useNavigate();
  const { reset } = useQueryErrorResetBoundary();
  const { getFilter } = useWidgetConfig(widgetId);

  const maxItems = useMemo<number>(() => {
    const configured = getFilter<number>('maxItems');
    return typeof configured === 'number' && configured > 0 ? configured : FALLBACK_MAX_ITEMS;
  }, [getFilter]);

  // Single first page sized to the widget (the review page's infinite query
  // uses its own key/page size — separate cache entries by design).
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: [...reviewKeys.lists(), 'widget-my-reviews', maxItems],
    queryFn: async () => {
      const params = new URLSearchParams({ pageSize: String(maxItems) });
      const response = await api.get<ReviewListEnvelope>(
        `reviews/filters/${MY_REVIEWS_FILTER_ID}/reviews?${params}`
      );
      return response.data.items;
    },
    staleTime: 30 * 1000,
  });

  const reviews = useMemo(() => (data ?? []).slice(0, maxItems), [data, maxItems]);

  const goToReviews = () => {
    void navigate({ to: '/review' });
  };

  const openReviewDetail = (review: Review) => {
    void navigate({ to: '/review/$reviewId', params: { reviewId: review.reviewId } });
  };

  if (isLoading) {
    return (
      <div className="h-full p-4 space-y-3">
        {Array.from({ length: 3 }).map((_, i) => (
          <Skeleton key={i} variant="rectangular" height="40px" />
        ))}
      </div>
    );
  }

  if (isError) {
    return (
      <div className="h-full flex flex-col items-center justify-center gap-3 p-4">
        <p className="text-sm text-text-secondary">{t('common:ERRORS.LOAD_FAILED')}</p>
        <Button
          variant="outline"
          size="sm"
          onPress={() => {
            reset();
            void refetch();
          }}
        >
          {t('common:ACTIONS.RETRY')}
        </Button>
      </div>
    );
  }

  if (reviews.length === 0) {
    return (
      <EmptyState
        icon={<ClipboardCheck className="w-12 h-12" />}
        title={t('WIDGETS.MY_REVIEWS.EMPTY_TITLE')}
        description={t('WIDGETS.MY_REVIEWS.EMPTY_DESC')}
        action={{
          label: t('WIDGETS.MY_REVIEWS.VIEW_ALL'),
          onClick: goToReviews,
        }}
      />
    );
  }

  return (
    <div className="h-full flex flex-col">
      <div className="flex-1 min-h-0">
        <WidgetContentGrid cardHeight={CARD_HEIGHT} gap={CARD_GAP}>
          {reviews.map((review) => {
            const dueCaption = review.dueAt
              ? t('WIDGETS.MY_REVIEWS.DUE_AT', { time: formatRelativeTime(review.dueAt) })
              : t('WIDGETS.MY_REVIEWS.UPDATED_AT', {
                  time: formatRelativeTime(review.updatedAt),
                });
            return (
              <motion.div
                key={review.reviewId}
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                transition={{ duration: 0.3, ease: 'easeOut' }}
                style={{ height: CARD_HEIGHT }}
              >
                <button
                  type="button"
                  onClick={() => openReviewDetail(review)}
                  className="h-full w-full flex flex-col justify-center gap-0.5 rounded-lg px-2.5 text-left transition-colors hover:bg-[var(--surface-bg-hover)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary"
                >
                  <span className="flex items-center gap-2 min-w-0">
                    <span className="text-sm font-medium text-text truncate" title={review.title}>
                      {review.title}
                    </span>
                    <Badge variant={statusBadgeVariant(review.status)} className="shrink-0">
                      {t(`review:${statusKey(review.status)}`)}
                    </Badge>
                  </span>
                  <span className="flex items-center gap-2 text-xs text-text-secondary min-w-0">
                    {(review.priority === 'urgent' || review.priority === 'high') && (
                      <Badge variant={priorityBadgeVariant(review.priority)} className="shrink-0">
                        {t(`review:${priorityKey(review.priority)}`)}
                      </Badge>
                    )}
                    <span
                      className={`truncate ${review.isOverdue ? 'text-danger font-medium' : ''}`}
                    >
                      {dueCaption}
                    </span>
                  </span>
                </button>
              </motion.div>
            );
          })}
        </WidgetContentGrid>
      </div>
      <div className="px-4 pb-2 pt-2 border-t border-border shrink-0">
        <Button variant="ghost" size="sm" onPress={goToReviews}>
          {t('WIDGETS.MY_REVIEWS.VIEW_ALL')}
        </Button>
      </div>
    </div>
  );
}
