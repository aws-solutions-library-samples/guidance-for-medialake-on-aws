/**
 * OrphanedCollectionsList: the tenant admin's view of collections whose owner left.
 *
 * Reads `GET collections/orphaned` a cursor page at a time and offers Reassign per row. The
 * route guards it with `collections:admin`; the service checks the role again.
 */

import { useState } from 'react';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { Button, Skeleton } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { formatRelativeTime } from '@/shared/utils/format';
import { COLLECTION_DETAIL_ROUTE } from '../../paths';
import { useOrphanedCollections } from '../../api';
import { ReassignDialog } from './ReassignDialog';

interface Target {
  id: string;
  name: string;
}

export function OrphanedCollectionsList() {
  const { t } = useI18n(['collections', 'common']);
  const query = useOrphanedCollections();
  const [target, setTarget] = useState<Target | null>(null);

  const rows = query.data?.pages.flatMap((page) => page.data.items) ?? [];

  if (query.isLoading) {
    return (
      <div className="space-y-2" data-testid="orphans-loading">
        <Skeleton variant="rectangular" height="48px" />
        <Skeleton variant="rectangular" height="48px" />
      </div>
    );
  }

  if (query.isError) {
    return (
      <div className="flex flex-col items-start gap-2" role="alert">
        <p className="text-sm text-status-error-text">{t('ORPHANS.ERROR')}</p>
        <Button variant="outline" size="sm" onPress={() => void query.refetch()}>
          {t('common:ACTIONS.RETRY')}
        </Button>
      </div>
    );
  }

  if (rows.length === 0) {
    return (
      <p className="text-sm text-[var(--color-text-secondary)]" data-testid="orphans-empty">
        {t('ORPHANS.EMPTY')}
      </p>
    );
  }

  return (
    <div className="space-y-3">
      <ul className="divide-y divide-[var(--surface-border)]" aria-label={t('ORPHANS.TITLE')}>
        {rows.map((collection) => (
          <li
            key={collection.id}
            className="flex items-center justify-between gap-4 py-3"
            data-testid={`orphan-row-${collection.id}`}
          >
            <div className="min-w-0">
              <Link
                to={COLLECTION_DETAIL_ROUTE}
                params={{ collectionId: collection.id }}
                className="block truncate text-sm font-medium text-[var(--color-text)] underline"
              >
                {collection.name}
              </Link>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {t('ORPHANS.ROW_META', {
                  count: collection.counts.itemCount,
                  updated: formatRelativeTime(collection.updatedAt),
                })}
              </p>
            </div>
            <Button
              variant="outline"
              size="sm"
              onPress={() => setTarget({ id: collection.id, name: collection.name })}
              data-testid={`reassign-${collection.id}`}
            >
              {t('ORPHANS.REASSIGN.ACTION')}
            </Button>
          </li>
        ))}
      </ul>

      {query.hasNextPage && (
        <Button
          variant="ghost"
          size="sm"
          onPress={() => void query.fetchNextPage()}
          isPending={query.isFetchingNextPage}
          data-testid="orphans-load-more"
        >
          {t('ORPHANS.LOAD_MORE')}
        </Button>
      )}

      <ReassignDialog
        isOpen={target !== null}
        onClose={() => setTarget(null)}
        collectionId={target?.id ?? null}
        collectionName={target?.name}
      />
    </div>
  );
}
