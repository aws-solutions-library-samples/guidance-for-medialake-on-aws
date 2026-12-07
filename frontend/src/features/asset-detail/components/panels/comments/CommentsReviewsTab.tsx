/**
 * CommentsReviewsTab — the merged conversation tab.
 *
 * The All · Comments · Reviews chips. Comments remain a designed-but-unbuilt
 * empty shell. The Reviews section is now wired to the Review service:
 * when an `asset` is supplied it renders the asset's review timeline
 * (`GET reviews?assetId=`) plus a "Request Review" action that opens the
 * creation modal. When no asset is supplied (e.g. isolated rendering)
 * it falls back to the honest empty shell — no fetches, no mock threads.
 * Metadata candidate review (the ⚠ banners in Asset Metadata) is a SEPARATE
 * lane from formal review, and the on-screen note says so.
 */

import { memo, useMemo, useState } from 'react';
import { clsx } from 'clsx';
import { ClipboardCheck, Info, MessageSquare, Plus } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { ALL_CHIP_ID, PanelSectionToolbar } from '@/shared/components/panel';
import type { Asset } from '@/features/asset-detail/types/asset.types';
import { AssetReviewTimeline, RequestReviewDialog } from '@/features/review/components/request';
import { CommentsPanel, type Comment } from '@/features/comments';
import { useComments } from '@/features/comments/api/commentHooks';
import { useSegmentFocus } from '@/features/asset-detail/store/assetDetailStore';
import { extentWindowMs } from '@/features/asset-bin/utils/toBinItem';
import type { Ref } from '@/shared/types/ref';
import { useReviews } from '@/features/review';

type SectionFilter = typeof ALL_CHIP_ID | 'comments' | 'reviews';

export interface CommentsReviewsTabProps {
  /** The asset in view. When present, the Reviews section goes live. */
  asset?: Asset;
  /** Seek the player (seconds); a segment comment's extent chip uses it. */
  onSeek?: (seconds: number) => void;
}

function EmptySection({
  icon: Icon,
  title,
  note,
  testId,
}: {
  icon: typeof MessageSquare;
  title: string;
  note: string;
  testId: string;
}) {
  return (
    <section
      className="flex flex-col items-start gap-1.5 rounded-xl border border-border bg-surface/60 px-3 py-3"
      aria-label={title}
      data-testid={testId}
    >
      <span className="flex items-center gap-2 text-xs font-bold text-text">
        <Icon size={13} aria-hidden="true" className="text-text-tertiary" />
        {title}
      </span>
      <p className="text-[11px] text-text-tertiary">{note}</p>
    </section>
  );
}

/** Live Reviews section: asset timeline + Request Review entry. */
function ReviewsSection({ asset }: { asset: Asset }) {
  const { t } = useI18n(['assets', 'review']);
  const [requestOpen, setRequestOpen] = useState(false);

  return (
    <section
      className="flex flex-col gap-2 rounded-xl border border-border bg-surface/60 px-3 py-3"
      aria-label={t('DETAIL.SHELL.COMMENTS.REVIEWS_TITLE')}
      data-testid="reviews-section"
    >
      <div className="flex items-center justify-between gap-2">
        <span className="flex items-center gap-2 text-xs font-bold text-text">
          <ClipboardCheck size={13} aria-hidden="true" className="text-text-tertiary" />
          {t('DETAIL.SHELL.COMMENTS.REVIEWS_TITLE')}
        </span>
        <Button
          variant="primary"
          size="sm"
          onPress={() => setRequestOpen(true)}
          className="h-6 rounded-full px-2.5 text-[10px]"
        >
          <Plus size={12} aria-hidden="true" className="mr-1" />
          {t('review:REQUEST.OPEN')}
        </Button>
      </div>

      <AssetReviewTimeline assetId={asset.assetId} />

      <RequestReviewDialog
        isOpen={requestOpen}
        onClose={() => setRequestOpen(false)}
        assetId={asset.assetId}
        assetType={asset.type}
        ownerId={asset.createdBy}
      />
    </section>
  );
}

export const CommentsReviewsTab = memo(function CommentsReviewsTab({
  asset,
  onSeek,
}: CommentsReviewsTabProps = {}) {
  const { t } = useI18n(['assets', 'review']);
  // The deep-linked / selected asset segment, as a ref the composer can attach to.
  // Only time-based focuses are rebuilt here (the store keeps milliseconds); a
  // page-range or region focus offers no composer subject.
  const segmentFocus = useSegmentFocus();
  const focusedSegment = useMemo<Ref | null>(() => {
    if (!asset || !segmentFocus || segmentFocus.assetId !== asset.assetId) return null;
    // A linked segment: comment on exactly that extent, so the comment keys to it.
    if (
      segmentFocus.extent &&
      (segmentFocus.extent.kind === 'time_range' || segmentFocus.extent.kind === 'time_point')
    ) {
      return { kind: 'asset_segment', assetId: asset.assetId, extent: segmentFocus.extent };
    }
    if (
      segmentFocus.kind === 'time_range' &&
      segmentFocus.startMs != null &&
      segmentFocus.endMs != null
    ) {
      return {
        kind: 'asset_segment',
        assetId: asset.assetId,
        extent: {
          kind: 'time_range',
          timeRange: {
            start_time: { value: segmentFocus.startMs, rate: 1000 },
            duration: { value: segmentFocus.endMs - segmentFocus.startMs, rate: 1000 },
          },
        },
      };
    }
    if (segmentFocus.kind === 'time_point' && segmentFocus.startMs != null) {
      return {
        kind: 'asset_segment',
        assetId: asset.assetId,
        extent: { kind: 'time_point', time: { value: segmentFocus.startMs, rate: 1000 } },
      };
    }
    return null;
  }, [asset, segmentFocus]);
  const openExtent = useMemo(
    () =>
      onSeek
        ? (comment: Comment) => {
            if (comment.subject.kind !== 'asset_segment') return;
            const window = extentWindowMs(comment.subject.extent);
            if (window) onSeek(window[0] / 1000);
          }
        : undefined,
    [onSeek]
  );
  const [filter, setFilter] = useState<SectionFilter>(ALL_CHIP_ID);
  const [query, setQuery] = useState('');
  const comments = useComments('asset', asset?.assetId);
  const reviews = useReviews(asset ? { assetId: asset.assetId } : {}, {
    enabled: Boolean(asset),
  });
  const knownEmpty =
    Boolean(asset) &&
    !comments.isLoading &&
    !comments.error &&
    !reviews.isLoading &&
    !reviews.error &&
    (comments.data?.length ?? 0) === 0 &&
    (reviews.data?.length ?? 0) === 0;

  const commentsTitle = t('DETAIL.SHELL.COMMENTS.COMMENTS_TITLE');
  const reviewsTitle = t('DETAIL.SHELL.COMMENTS.REVIEWS_TITLE');

  /**
   * The filter narrows by SECTION NAME, which is all this tab can honestly offer
   * today: comments are a designed-but-unbuilt shell, and the reviews timeline
   * fetches and renders its own rows. When threads ship, this is where their text
   * gets matched — the control is here so the section looks and behaves like
   * every other one rather than being the odd tab with no filter.
   */
  const matchesQuery = (title: string) =>
    query.trim() === '' || title.toLowerCase().includes(query.trim().toLowerCase());

  const filterActive = Boolean(asset) && !knownEmpty;
  const showComments = !filterActive || (filter !== 'reviews' && matchesQuery(commentsTitle));
  const showReviews = !filterActive || (filter !== 'comments' && matchesQuery(reviewsTitle));

  return (
    <div className="flex flex-col gap-3">
      {asset && !knownEmpty && (
        <PanelSectionToolbar
          query={query}
          onQueryChange={setQuery}
          filterPlaceholder={t('DETAIL.SHELL.COMMENTS.FILTER_PLACEHOLDER')}
          chips={[
            { id: 'comments', label: t('DETAIL.SHELL.COMMENTS.CHIP_COMMENTS') },
            { id: 'reviews', label: t('DETAIL.SHELL.COMMENTS.CHIP_REVIEWS') },
          ]}
          activeChip={filter}
          onChipChange={(id) => setFilter(id as SectionFilter)}
          chipGroupLabel={t('DETAIL.SHELL.COMMENTS.CHIP_GROUP_LABEL')}
          allChipLabel={t('DETAIL.SHELL.COMMENTS.CHIP_ALL')}
        />
      )}

      {showComments &&
        (asset ? (
          <CommentsPanel
            subjectType="asset"
            subjectId={asset.assetId}
            focusedSegment={focusedSegment}
            onOpenExtent={openExtent}
          />
        ) : (
          <EmptySection
            icon={MessageSquare}
            title={commentsTitle}
            note={t('DETAIL.SHELL.COMMENTS.COMMENTS_DEFERRED')}
            testId="comments-empty"
          />
        ))}

      {showReviews &&
        (asset ? (
          <ReviewsSection asset={asset} />
        ) : (
          <EmptySection
            icon={ClipboardCheck}
            title={reviewsTitle}
            note={t('DETAIL.SHELL.COMMENTS.REVIEWS_DEFERRED')}
            testId="reviews-empty"
          />
        ))}

      {!showComments && !showReviews && (
        <p className="p-2 text-sm text-text-tertiary" data-testid="comments-no-matches">
          {t('DETAIL.SHELL.COMMENTS.NO_MATCHES')}
        </p>
      )}

      <details
        className={clsx(
          'rounded-lg border border-border/60 bg-surface/40 px-2.5 py-2',
          'text-[10px] text-text-tertiary'
        )}
      >
        <summary className="flex min-h-6 cursor-pointer items-center gap-1.5 font-semibold text-text-secondary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-sm">
          <Info size={12} aria-hidden="true" />
          {t('DETAIL.SHELL.COMMENTS.GATING_INFO')}
        </summary>
        <p className="mt-1.5">{t('DETAIL.SHELL.COMMENTS.GATING_NOTE')}</p>
      </details>
    </div>
  );
});
