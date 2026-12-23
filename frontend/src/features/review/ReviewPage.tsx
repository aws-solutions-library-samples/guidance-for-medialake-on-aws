/**
 * ReviewPage — Content Reviews landing page.
 *
 * Server state comes from TanStack Query hooks: the caller's queues and saved
 * filters for the sidebar, a queue's open reviews in queue order
 * (`GET reviews/queues/{id}/reviews`, never re-sorted), a filter's matches
 * (`GET reviews/filters/{id}/reviews`), and the caller's own requests
 * (`GET reviews?requestedBy=me`). Next Review claims the next review
 * the caller can take from the selected queue, or from the first queue they are a
 * member of (`POST reviews/queues/{id}/next`); Ctrl/Cmd+Shift+N triggers it.
 */

import { useEffect, useMemo, useRef } from 'react';
import { Search, SkipForward, UsersRound } from 'lucide-react';
import { useNavigate } from '@tanstack/react-router';
import {
  Button,
  Input,
  Kbd,
  Spinner,
  Surface,
  ToggleButton,
  ToggleButtonGroup,
  toast,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useDuplicateReviewList } from '@/features/duplicate-review';
import { QueueSidebar } from './components/QueueSidebar';
import { ReviewFilters } from './components/ReviewFilters';
import { ReviewStatsCards } from './components/ReviewStatsCards';
import { ReviewTable } from './components/ReviewTable';
import {
  useFilterReviews,
  useNextReview,
  useQueueReviews,
  useRequestedByMeReviews,
  useReviewFiltersList,
  useReviewQueues,
  useReviewTypes,
  type QueueAssignedFilter,
} from './api';
import type { Review, ReviewListSummary, ReviewStats } from './types/review';
import {
  useQueueAssignedFilter,
  useReviewListActions,
  useReviewListSelection,
  useReviewPriorityFilter,
  useReviewSearchText,
  useReviewStatusFilter,
  useReviewTypeFilter,
} from './stores/reviewListStore';
import { modShortcutLabel } from '@/shared/utils/platform';
import { IDENTITY_QUEUE_ID } from './utils/queues';

/** Platform-aware Next Review shortcut label (⌘⇧N on macOS, Ctrl+Shift+N elsewhere). */
function nextReviewShortcut(): string {
  return modShortcutLabel('n', { shift: true });
}

/**
 * Tile values from the server's whole-collection summary (`meta.summary`).
 * Never counted client-side from the loaded page — a page of N would disagree
 * with the sidebar badges and the collection totals. `null` (projection down)
 * renders em-dashes, matching the badge "—" convention.
 */
function statsFromSummary(summary: ReviewListSummary | null | undefined): ReviewStats | null {
  if (!summary) return null;
  return {
    total: summary.total,
    pending: summary.pending,
    inProgress: summary.inProgress,
    approved: summary.approved + summary.partiallyApproved,
    rejected: summary.rejected,
  };
}

export function ReviewPage() {
  const { t } = useI18n(['review', 'common']);
  const navigate = useNavigate();

  // Live pending-duplicate count for the Duplicates entry beside the queues; null (shown
  // as a dash) until it is read.
  const { data: duplicateCandidates } = useDuplicateReviewList('pending');
  const pendingDuplicates = duplicateCandidates ? duplicateCandidates.length : null;

  // View state lives in a store so returning from a review keeps the reviewer's
  // selection, filters and search (the page unmounts while the workspace is open).
  const selection = useReviewListSelection();
  const queueAssigned = useQueueAssignedFilter();
  const statusFilter = useReviewStatusFilter();
  const priorityFilter = useReviewPriorityFilter();
  const typeFilter = useReviewTypeFilter();
  const searchText = useReviewSearchText();
  const {
    select,
    setQueueAssigned,
    setStatusFilter,
    setPriorityFilter,
    setTypeFilter,
    setSearchText,
  } = useReviewListActions();
  const debouncedSearch = useDebouncedValue(searchText.trim());

  // ── Server state ──
  const { data: queues, isLoading: queuesLoading } = useReviewQueues();
  const { data: savedFilters, isLoading: filtersLoading } = useReviewFiltersList();
  const { data: types } = useReviewTypes();

  const requestedFilters = useMemo(
    () => ({
      status: statusFilter,
      type: typeFilter,
      priority: priorityFilter,
      q: debouncedSearch || null,
    }),
    [statusFilter, typeFilter, priorityFilter, debouncedSearch]
  );

  const queueId = selection.kind === 'queue' ? selection.id : null;
  const filterId = selection.kind === 'filter' ? selection.id : null;
  const queueReviews = useQueueReviews(queueId, queueAssigned);
  const filterReviews = useFilterReviews(filterId, debouncedSearch || null);
  const requested = useRequestedByMeReviews(requestedFilters, selection.kind === 'requested');

  const active =
    selection.kind === 'queue'
      ? queueReviews
      : selection.kind === 'filter'
        ? filterReviews
        : requested;
  const reviews: Review[] = active.data?.items ?? [];
  const isLoading = active.isLoading;
  // A failed list read must not render as "no reviews": that tells a reviewer during an
  // outage that there is no work. Only show the error when nothing is loaded; a failed
  // background refetch keeps the rows already on screen.
  const loadFailed = active.isError && reviews.length === 0;

  const stats = statsFromSummary(active.data?.summary);
  const activeQueue = queueId ? queues?.find((q) => q.queueId === queueId) : undefined;
  const activeFilter = filterId ? savedFilters?.find((f) => f.filterId === filterId) : undefined;
  const heading =
    selection.kind === 'requested'
      ? t('QUEUES.REQUESTED_BY_ME')
      : (activeQueue?.name ?? activeFilter?.name ?? t('QUEUES.MY_REVIEWS'));
  const subheading = activeQueue?.description ?? activeFilter?.description ?? null;

  // ── Next Review: from the selected queue, else the first I am a member of ──
  const nextQueue = activeQueue ?? queues?.find((q) => q.isMember) ?? null;
  const nextReview = useNextReview();

  const goToNextReview = async () => {
    if (!nextQueue) {
      toast.info(t('NEXT_REVIEW.NO_QUEUE'));
      return;
    }
    let next: Review | null;
    try {
      next = await nextReview.mutateAsync(nextQueue.queueId);
    } catch {
      toast.error(t('NEXT_REVIEW.FAILED'));
      return;
    }
    if (next) {
      navigate({ to: '/review/$reviewId', params: { reviewId: next.reviewId } });
    } else {
      // Nothing left to take.
      toast.info(t('NEXT_REVIEW.EMPTY'));
    }
  };

  // Ctrl/Cmd+Shift+N keyboard shortcut for Next Review.
  const goNextRef = useRef(goToNextReview);
  useEffect(() => {
    goNextRef.current = goToNextReview;
  });
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && (e.key === 'N' || e.key === 'n')) {
        e.preventDefault();
        void goNextRef.current();
      }
    };
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, []);

  const openDetail = (review: Review) => {
    navigate({ to: '/review/$reviewId', params: { reviewId: review.reviewId } });
  };

  // Render

  return (
    <div className="w-full space-y-6">
      <header
        className="flex flex-wrap items-start justify-between gap-3"
        data-onboarding="review-header"
      >
        <div>
          <h1 className="text-3xl font-bold text-text">{t('PAGE.TITLE')}</h1>
          <p className="mt-1 text-sm text-text-secondary">{t('PAGE.SUBTITLE')}</p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="primary"
            size="md"
            onPress={() => void goToNextReview()}
            isDisabled={nextReview.isPending}
            data-onboarding="review-next"
            aria-label={
              nextQueue
                ? t('NEXT_REVIEW.FROM_QUEUE', { queue: nextQueue.name })
                : t('NEXT_REVIEW.ACTION')
            }
          >
            {nextReview.isPending ? <Spinner size="sm" /> : <SkipForward size={16} />}
            {t('NEXT_REVIEW.ACTION')}
            {/* Drawn in the button's own colours: the default kbd style (secondary text on a
                dark tint) measured 3.46:1 on the primary button; WCAG 1.4.3 needs 4.5:1. */}
            <Kbd className="ml-1 border-current bg-transparent text-current shadow-none">
              {nextReviewShortcut()}
            </Kbd>
          </Button>
        </div>
      </header>

      <ReviewStatsCards stats={stats} />

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <aside className="lg:col-span-3" data-onboarding="review-queue-list">
          <QueueSidebar
            queues={queues ?? []}
            filters={savedFilters ?? []}
            selection={selection}
            onSelect={select}
            isLoading={queuesLoading || filtersLoading}
            // Duplicate assets are listed with the queues and open their own page.
            duplicates={{
              count: pendingDuplicates,
              onOpen: () => void navigate({ to: '/assets/duplicate-review' }),
            }}
          />
        </aside>

        <section className="lg:col-span-9">
          <Surface variant="card" className="p-5">
            <div
              className="flex flex-wrap items-center justify-between gap-3 mb-5"
              data-onboarding="review-view-mode"
            >
              <div>
                <p className="text-lg font-semibold text-text">{heading}</p>
                {subheading && <p className="text-xs text-text-secondary">{subheading}</p>}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {/* The Identity queue's questions have a screen of their own; a row here
                    opens it on that question, and this opens it on the first. */}
                {queueId === IDENTITY_QUEUE_ID && (
                  <Button
                    variant="secondary"
                    size="sm"
                    onPress={() => navigate({ to: '/review/identity' })}
                  >
                    <UsersRound size={16} aria-hidden="true" />
                    {t('IDENTITY_SCREEN.OPEN_FROM_QUEUE')}
                  </Button>
                )}
                {selection.kind === 'queue' && (
                  <ToggleButtonGroup aria-label={t('QUEUE_VIEW.LABEL')}>
                    {(['all', 'waiting', 'assigned'] as QueueAssignedFilter[]).map((value) => (
                      <ToggleButton
                        key={value}
                        size="sm"
                        isSelected={queueAssigned === value}
                        onChange={() => setQueueAssigned(value)}
                      >
                        {t(`QUEUE_VIEW.${value.toUpperCase()}`)}
                      </ToggleButton>
                    ))}
                  </ToggleButtonGroup>
                )}
              </div>
            </div>

            {selection.kind !== 'queue' && (
              <div className="mb-5 flex flex-wrap items-end gap-3" data-onboarding="review-filters">
                {selection.kind === 'requested' && (
                  <ReviewFilters
                    status={statusFilter}
                    onStatusChange={setStatusFilter}
                    priority={priorityFilter}
                    onPriorityChange={setPriorityFilter}
                    typeId={typeFilter}
                    onTypeChange={setTypeFilter}
                    types={types ?? []}
                  />
                )}
                <div className="relative w-[240px]">
                  <Input
                    value={searchText}
                    onChange={setSearchText}
                    placeholder={t('PAGE.SEARCH_PLACEHOLDER')}
                    aria-label={t('PAGE.SEARCH_LABEL')}
                  />
                  <Search
                    size={14}
                    className="pointer-events-none absolute right-3 top-1/2 -translate-y-1/2 text-text-secondary"
                    aria-hidden="true"
                  />
                </div>
              </div>
            )}

            {isLoading ? (
              <div
                className="flex items-center justify-center py-12"
                role="status"
                aria-live="polite"
              >
                <Spinner size="lg" />
                <span className="sr-only">{t('PAGE.LOADING')}</span>
              </div>
            ) : loadFailed ? (
              <div className="flex flex-col items-center gap-3 py-10 text-center" role="alert">
                <p className="text-sm text-text">{t('PAGE.LOAD_FAILED')}</p>
                <Button
                  variant="outline"
                  size="sm"
                  isDisabled={active.isFetching}
                  onPress={() => void active.refetch()}
                >
                  {active.isFetching ? <Spinner size="sm" /> : null}
                  {t('common:ACTIONS.RETRY')}
                </Button>
              </div>
            ) : reviews.length > 0 ? (
              <>
                <ReviewTable reviews={reviews} onView={openDetail} />
                {active.hasNextPage && (
                  <div className="mt-4 flex justify-center">
                    <Button
                      variant="outline"
                      size="sm"
                      isDisabled={active.isFetchingNextPage}
                      onPress={() => void active.fetchNextPage()}
                    >
                      {active.isFetchingNextPage ? <Spinner size="sm" /> : null}
                      {t('PAGE.LOAD_MORE')}
                    </Button>
                  </div>
                )}
              </>
            ) : (
              <div className="py-10 text-center text-sm text-text-secondary" role="status">
                {t('PAGE.EMPTY')}
              </div>
            )}
          </Surface>
        </section>
      </div>
    </div>
  );
}
