/**
 * RetrievalsCard — the profile page's retrievals.
 *
 * Every retrieval the user asked for, newest first, a page at a time: the ones still on
 * their way with the time S3 documents as the longest wait, and the finished ones with
 * how long the copy stays readable. Rows leave the list on their own once the copy can
 * no longer be readable. Each row links to its asset. Polls while one is in flight.
 *
 * A download's own retrievals are not listed here: the download shows its wait, so the
 * card says so and, for a user who can download, links to the Downloads card.
 *
 * Hidden without `assets:restore`, which every retrieval needs.
 */

import { motion } from 'framer-motion';
import clsx from 'clsx';
import { Archive } from 'lucide-react';
import { Link } from '@tanstack/react-router';
import { Button, Skeleton } from '@/config/design-system';
import { surfaceClasses } from '@/config/surface';
import { useStorageTieringPermissions } from '@/authorization';
import { useDownloadPermissions } from '@/features/downloads';
import { useI18n } from '@/i18n';
import { formatDateTime } from '@/shared/utils/format';
import { useMyRetrievals, type MyRetrieval } from '@/features/asset-detail/api/storageTiering';

import { retrievalRowState, type RetrievalRowState } from '../utils/retrievalState';

const PAGE = 25;

const STATE_CLASS: Record<RetrievalRowState, string> = {
  retrieving: 'text-primary',
  stalled: 'text-warning',
  retrieved: 'text-success',
  failed: 'text-danger',
  expired: 'text-text-tertiary',
  superseded: 'text-text-tertiary',
};

export function RetrievalsCard() {
  const { t } = useI18n(['assets', 'common']);
  const { canRetrieve } = useStorageTieringPermissions();
  const { canDownload } = useDownloadPermissions();
  const list = useMyRetrievals(PAGE, canRetrieve);

  if (!canRetrieve) return null;

  const items = list.data?.pages.flatMap((page) => page.items) ?? [];

  return (
    <motion.section
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      className={clsx(surfaceClasses('card'), 'p-5')}
      aria-labelledby="profile-retrievals-heading"
      data-testid="profile-retrievals-card"
    >
      <div className="flex items-center gap-2 mb-3">
        <Archive className="w-4 h-4 text-primary" aria-hidden="true" />
        <h2 id="profile-retrievals-heading" className="text-base font-semibold text-text">
          {t('MY_RETRIEVALS.TITLE')}
        </h2>
      </div>
      <p className="text-xs text-text-tertiary mb-3">
        {t('MY_RETRIEVALS.HINT')} {t('MY_RETRIEVALS.DOWNLOADS_NOTE')}
        {canDownload && (
          <>
            {' '}
            <a
              href="#downloads"
              className="text-primary hover:underline"
              data-testid="profile-retrievals-downloads-link"
            >
              {t('MY_RETRIEVALS.DOWNLOADS_LINK')}
            </a>
          </>
        )}
      </p>

      {list.isLoading ? (
        <div className="space-y-2">
          <Skeleton className="h-10 w-full" />
        </div>
      ) : list.isError ? (
        <div className="text-sm text-text-secondary">
          {t('MY_RETRIEVALS.LOAD_FAILED')}{' '}
          <Button size="sm" variant="ghost" onPress={() => void list.refetch()}>
            {t('common:ACTIONS.RETRY')}
          </Button>
        </div>
      ) : items.length === 0 ? (
        <p className="text-sm text-text-secondary">{t('MY_RETRIEVALS.EMPTY')}</p>
      ) : (
        <>
          <ul className="divide-y divide-border" aria-live="polite">
            {items.map((item) => (
              <RetrievalRow key={item.request.requestId + item.representationId} item={item} />
            ))}
          </ul>
          {list.hasNextPage && (
            <div className="mt-2 text-center">
              <Button
                size="sm"
                variant="ghost"
                onPress={() => void list.fetchNextPage()}
                isDisabled={list.isFetchingNextPage}
                data-testid="profile-retrievals-more"
              >
                {t('MY_RETRIEVALS.SHOW_MORE')}
              </Button>
            </div>
          )}
        </>
      )}
    </motion.section>
  );
}

function RetrievalRow({ item }: { item: MyRetrieval }) {
  const { t } = useI18n('assets');
  const state = retrievalRowState(item);
  const { retrievalTier, days, requestedAt, error } = item.request;
  const detail =
    state === 'retrieving' && item.estimatedReadyBy
      ? t('MY_RETRIEVALS.READY_BY', { date: formatDateTime(item.estimatedReadyBy) })
      : state === 'retrieved' && item.restoreExpiry
        ? t('MY_RETRIEVALS.READABLE_UNTIL', { date: formatDateTime(item.restoreExpiry) })
        : state === 'failed' && error
          ? error
          : null;
  const meta = [
    retrievalTier ? t(`MY_RETRIEVALS.SPEED_${retrievalTier.toUpperCase()}`) : null,
    days ? t('MY_RETRIEVALS.DAYS', { count: days }) : null,
    t('MY_RETRIEVALS.ASKED', { date: formatDateTime(requestedAt) }),
  ]
    .filter(Boolean)
    .join(' · ');

  return (
    <li
      className="flex flex-col gap-0.5 py-2"
      data-testid={`profile-retrieval-${item.request.requestId}`}
      data-state={state}
    >
      <span className="flex items-center justify-between gap-2">
        <Link
          to="/assets/$assetId"
          params={{ assetId: item.assetId }}
          className="truncate text-sm font-medium text-text hover:underline"
        >
          {item.assetTitle || item.assetId}
        </Link>
        <span className={clsx('shrink-0 text-xs font-medium', STATE_CLASS[state])}>
          {t(`MY_RETRIEVALS.STATE_${state.toUpperCase()}`)}
        </span>
      </span>
      {detail && <span className="text-xs text-text-secondary">{detail}</span>}
      <span className="text-xs text-text-tertiary">{meta}</span>
    </li>
  );
}
