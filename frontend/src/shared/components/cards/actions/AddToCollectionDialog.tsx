/**
 * AddToCollectionDialog — pick a collection, add asset(s) to it.
 *
 * Three things this has to get right, all learned from the v1 equivalent:
 *
 * 1. **Search must match the full path, not just the name.** Once collections
 *    nest, several can share a leaf name ("Finals" under two campaigns), and a
 *    name-only filter makes them indistinguishable. Each row therefore shows its
 *    ancestor path and the query is matched against it.
 * 2. **Creating a collection has to be possible from here.** Being told "no
 *    collections match" with no way forward is the most common dead end in this
 *    flow, so a new collection can be created inline and is auto-selected.
 * 3. **Use the bulk endpoint.** Adding N assets previously fired N requests from
 *    a `Promise.allSettled` loop; `POST /{id}/items` takes up to 250 in one call
 *    and reports added / skipped / failed separately, so an already-present asset
 *    is not miscounted as a failure.
 *
 * Hosted once per grid by useAssetCardActions (`dialogs`), not per card.
 */

import { useMemo, useState } from 'react';
import { FolderIcon, FolderPlusIcon, SearchIcon, XIcon } from 'lucide-react';
import { clsx } from 'clsx';
import { Button, Dialog, Input, Spinner } from '@/shared/components/ui/primitives';
import { useAddItems, useCollections, useCreateCollection } from '@/features/collections/api';
import { addFailureReasonKeys } from '@/features/collections/api/itemFailures';
import type { Collection } from '@/features/collections/types';
import type { Ref } from '@/shared/types/ref';
import { toast } from '@/shared/toast';
import { useI18n } from '@/i18n';

export interface AddToCollectionDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /**
   * Items to add (one for a card action, many for bulk selection): whole assets or
   * asset segments as platform refs.
   */
  items: Ref[];
}

/** Ancestor names for a collection, nearest-root first. */
function pathOf(collection: Collection, byId: Map<string, Collection>): string[] {
  const names: string[] = [];
  let current: Collection | undefined = collection;
  const seen = new Set<string>();
  while (current && !seen.has(current.id)) {
    seen.add(current.id);
    names.unshift(current.name);
    current = current.parentId ? byId.get(current.parentId) : undefined;
  }
  // Drop the collection's own name; the row renders that separately.
  return names.slice(0, -1);
}

export function AddToCollectionDialog({ isOpen, onClose, items }: AddToCollectionDialogProps) {
  const { t } = useI18n(['assets', 'collections', 'common']);
  const { data: collections, isLoading } = useCollections();
  const bulkAdd = useAddItems();
  const createCollection = useCreateCollection();

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [isCreating, setIsCreating] = useState(false);
  const [newName, setNewName] = useState('');

  const byId = useMemo(() => new Map((collections ?? []).map((c) => [c.id, c])), [collections]);

  const rows = useMemo(() => {
    const all = (collections ?? []).map((c) => ({ collection: c, path: pathOf(c, byId) }));
    const q = query.trim().toLowerCase();
    if (!q) return all;
    return all.filter(({ collection, path }) =>
      [...path, collection.name].join(' / ').toLowerCase().includes(q)
    );
  }, [collections, byId, query]);

  const handleConfirm = () => {
    if (!selectedId || items.length === 0) return;
    bulkAdd.mutate(
      { collectionId: selectedId, data: { items } },
      {
        onSuccess: (result) => {
          // The API distinguishes skipped (already a member) from failed, so an
          // idempotent re-add is not reported as an error.
          const added = result.summary.added;
          const skipped = result.summary.skipped;
          const failed = result.summary.failed;
          if (failed === 0 && added === 0 && skipped > 0) {
            // Nothing new: say so, rather than claim an add that did not happen.
            toast.info(t('CARD_ACTIONS.ADD_TO_COLLECTION_ALREADY', { count: skipped }));
          } else if (failed === 0) {
            toast.success(
              skipped > 0
                ? t('CARD_ACTIONS.ADD_TO_COLLECTION_SOME_ALREADY', { count: added, skipped })
                : t('CARD_ACTIONS.ADD_TO_COLLECTION_SUCCESS', { count: added })
            );
          } else {
            const reasons = addFailureReasonKeys(result.results).map((key) => t(key));
            const headline =
              added > 0
                ? t('CARD_ACTIONS.ADD_TO_COLLECTION_PARTIAL')
                : t('CARD_ACTIONS.ADD_TO_COLLECTION_FAILED');
            const message = [headline, ...reasons].join(' ');
            if (added > 0) toast.warning(message);
            else toast.error(message);
          }
          handleClose();
        },
        onError: () => toast.error(t('CARD_ACTIONS.ADD_TO_COLLECTION_FAILED')),
      }
    );
  };

  const handleCreate = () => {
    const name = newName.trim();
    if (!name) return;
    createCollection.mutate(
      { name },
      {
        onSuccess: (created) => {
          toast.success(t('collections:CREATE.SUCCESS'));
          // Select it immediately — creating it here means you intend to use it.
          setSelectedId(created.id);
          setNewName('');
          setIsCreating(false);
          setQuery('');
        },
        onError: () => toast.error(t('collections:CREATE.ERROR')),
      }
    );
  };

  const handleClose = () => {
    setSelectedId(null);
    setQuery('');
    setNewName('');
    setIsCreating(false);
    onClose();
  };

  const isSubmitting = bulkAdd.isPending;

  return (
    <Dialog
      isOpen={isOpen}
      onClose={handleClose}
      size="md"
      aria-label={t('CARD_ACTIONS.ADD_TO_COLLECTION_TITLE')}
    >
      <div className="flex flex-col gap-4 p-4">
        <h2 className="text-base font-semibold text-text">
          {t('CARD_ACTIONS.ADD_TO_COLLECTION_TITLE')}
        </h2>

        {/* Search + create toggle */}
        <div className="flex items-center gap-2">
          <div className="relative flex-1">
            <SearchIcon
              className="pointer-events-none absolute left-2 top-1/2 h-4 w-4 -translate-y-1/2 text-text-secondary"
              aria-hidden="true"
            />
            <Input
              aria-label={t('collections:SEARCH_PLACEHOLDER')}
              value={query}
              onChange={setQuery}
              placeholder={t('collections:SEARCH_PLACEHOLDER')}
              className="[&_input]:pl-8"
              data-testid="add-to-collection-search"
            />
            {query && (
              <button
                type="button"
                onClick={() => setQuery('')}
                aria-label={t('common:ACTIONS.CLEAR')}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-text-secondary hover:text-text"
              >
                <XIcon className="h-4 w-4" />
              </button>
            )}
          </div>
          <Button
            variant="secondary"
            size="sm"
            onPress={() => setIsCreating((v) => !v)}
            data-testid="add-to-collection-toggle-create"
          >
            <FolderPlusIcon className="mr-1 h-4 w-4" />
            {t('collections:CREATE.TITLE')}
          </Button>
        </div>

        {/* Inline create — the way out of "nothing matches". */}
        {isCreating && (
          <div className="flex items-end gap-2 rounded-lg border border-border p-3">
            <div className="flex-1">
              <Input
                label={t('collections:CREATE.NAME')}
                value={newName}
                onChange={setNewName}
                placeholder={t('collections:CREATE.NAME_PLACEHOLDER')}
                autoFocus
                data-testid="add-to-collection-new-name"
              />
            </div>
            <Button
              variant="primary"
              size="sm"
              onPress={handleCreate}
              isDisabled={!newName.trim() || createCollection.isPending}
              isPending={createCollection.isPending}
              data-testid="add-to-collection-create"
            >
              {t('common:ACTIONS.CREATE')}
            </Button>
          </div>
        )}

        {isLoading ? (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        ) : rows.length === 0 ? (
          <p className="py-4 text-sm text-text-secondary" data-testid="add-to-collection-empty">
            {query ? t('collections:NO_SEARCH_RESULTS') : t('CARD_ACTIONS.ADD_TO_COLLECTION_EMPTY')}
          </p>
        ) : (
          <ul className="max-h-72 space-y-1 overflow-y-auto scrollbar-thin" role="listbox">
            {rows.map(({ collection, path }) => (
              <li key={collection.id}>
                <button
                  type="button"
                  role="option"
                  aria-selected={selectedId === collection.id}
                  onClick={() => setSelectedId(collection.id)}
                  className={clsx(
                    'flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm',
                    'transition-colors duration-150',
                    selectedId === collection.id
                      ? 'bg-[var(--color-primary-subtle)] text-[var(--color-primary-text)]'
                      : 'text-text hover:bg-[var(--surface-bg-hover)]'
                  )}
                  data-testid="add-to-collection-option"
                >
                  <FolderIcon className="h-4 w-4 shrink-0" aria-hidden="true" />
                  <span className="min-w-0">
                    {/* Path disambiguates collections that share a leaf name. */}
                    {path.length > 0 && (
                      <span className="block truncate text-xs text-text-secondary">
                        {path.join(' / ')}
                      </span>
                    )}
                    <span className="block truncate">{collection.name}</span>
                  </span>
                  <span className="ml-auto shrink-0 text-xs text-text-secondary">
                    {collection.counts.itemCount}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}

        <div className="flex justify-end gap-2">
          <Button variant="ghost" onPress={handleClose} isDisabled={isSubmitting}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={handleConfirm}
            isDisabled={!selectedId || isSubmitting || items.length === 0}
            isPending={isSubmitting}
            data-testid="add-to-collection-confirm"
          >
            {t('CARD_ACTIONS.ADD_TO_COLLECTION')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
