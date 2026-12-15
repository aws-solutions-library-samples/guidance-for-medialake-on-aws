/**
 * ExcludedItemsPanel: "Removed by you".
 *
 * An item taken out by hand while a rule still matches it is kept out: the rule will not add it
 * back. This lists those items (`GET items/excluded`, paged) and Restore clears the exclusion.
 * Shown only when a collection has rules, and only to someone who can change its items.
 */

import { RotateCcw } from 'lucide-react';
import { Button, Spinner, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useExcludedItems, useHydratedItems, useRestoreItem } from '../api';
import { displayOf, toGridItem } from './gridItems';

export interface ExcludedItemsPanelProps {
  collectionId: string;
  canRestore: boolean;
}

export function ExcludedItemsPanel({ collectionId, canRestore }: ExcludedItemsPanelProps) {
  const { t } = useI18n(['collections', 'common']);
  const query = useExcludedItems(collectionId);
  const entries = query.data?.pages.flatMap((page) => page.data.items) ?? [];
  const { map } = useHydratedItems(entries);
  const restore = useRestoreItem();

  const onRestore = (refKey: string) =>
    restore.mutate(
      { collectionId, refKey },
      {
        onSuccess: () => toast.success(t('ITEMS.RESTORED')),
        onError: () => toast.error(t('ITEMS.RESTORE_ERROR')),
      }
    );

  return (
    <section
      className="rounded-md border border-[var(--color-border)] p-4"
      aria-labelledby="excluded-heading"
      data-testid="excluded-panel"
    >
      <h2 id="excluded-heading" className="text-sm font-medium text-[var(--color-text)]">
        {t('ITEMS.EXCLUDED_TITLE')}
      </h2>
      <p className="mt-1 text-xs text-[var(--color-text-secondary)]">{t('ITEMS.EXCLUDED_HINT')}</p>

      {query.isLoading ? (
        <div className="flex justify-center py-4">
          <Spinner />
        </div>
      ) : query.isError ? (
        <p role="alert" className="mt-2 text-sm text-[var(--color-danger)]">
          {t('ITEMS.EXCLUDED_ERROR')}
          <Button variant="ghost" size="sm" onPress={() => void query.refetch()}>
            {t('common:ACTIONS.RETRY')}
          </Button>
        </p>
      ) : entries.length === 0 ? (
        <p className="mt-2 text-sm text-[var(--color-text-secondary)]" data-testid="excluded-empty">
          {t('ITEMS.EXCLUDED_EMPTY')}
        </p>
      ) : (
        <ul className="mt-2 divide-y divide-[var(--color-border)]">
          {entries.map((entry) => {
            const item = toGridItem(entry);
            const display = displayOf(item, map[entry.refKey]);
            const name = display.state === 'no_access' ? t('ITEMS.STATE_NO_ACCESS') : display.name;
            return (
              <li
                key={entry.refKey}
                className="flex items-center justify-between gap-2 py-2"
                data-testid="excluded-item"
              >
                <span className="min-w-0 truncate text-sm text-[var(--color-text)]" title={name}>
                  {name}
                </span>
                {canRestore && (
                  <Button
                    variant="secondary"
                    size="sm"
                    onPress={() => onRestore(entry.refKey)}
                    isDisabled={restore.isPending}
                    aria-label={t('ITEMS.RESTORE_NAMED', { name })}
                    data-testid="restore-item"
                  >
                    <RotateCcw className="mr-1 h-4 w-4" aria-hidden="true" />
                    {t('ITEMS.RESTORE')}
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      )}

      {query.hasNextPage && (
        <Button
          variant="ghost"
          size="sm"
          className="mt-2"
          onPress={() => void query.fetchNextPage()}
          isDisabled={query.isFetchingNextPage}
        >
          {t('common:ACTIONS.LOAD_MORE')}
        </Button>
      )}
    </section>
  );
}
