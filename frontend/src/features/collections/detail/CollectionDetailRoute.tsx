/**
 * CollectionDetailRoute: what is inside a collection.
 *
 * - The header says what the collection is (`CollectionHeader`).
 * - Items are a paged, virtualized grid (`ItemsSection`) hydrated in batches, so an item can be
 *   gone, hidden or in the trash and says so.
 * - Items a person removed while a rule still matches them are listed in "Removed by you"
 *   (`ExcludedItemsPanel`) with Restore.
 * - Sub-collections come from the cursor-paged children route.
 * - The caller's `myPermission` decides every control.
 * - `useCollectionLive` keeps the open collection fresh from its realtime channel.
 */

import { useState } from 'react';
import { Link, useNavigate } from '@/shared/components/navigation/spaceLinks';
import {
  ChevronRight,
  FolderPlus,
  Pencil,
  RotateCcw,
  Share2,
  Sparkles,
  Star,
  Trash2,
} from 'lucide-react';
import { Button, Spinner, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import {
  useCollection,
  useCollectionAncestors,
  useCollectionChildren,
  useCollectionRules,
  isSettingUp,
  useFavoriteCollectionIds,
  useRecoverCollection,
  useSetCollectionFavorite,
} from '../api';
import { toCollectionSummaries, toCollectionSummary } from '../mappers';
import { useCollectionLive } from '../realtime';
import {
  CollectionFormDialog,
  CollectionRulesDialog,
  DeleteCollectionDialog,
  MoveCollectionDialog,
  ShareCollectionDialog,
} from '../components';
import { CollectionActionSlot } from '../actions';
import { COLLECTIONS_LIST_PATH, COLLECTION_DETAIL_ROUTE } from '../paths';
import { CollectionHeader } from './CollectionHeader';
import { ExcludedItemsPanel } from './ExcludedItemsPanel';
import { ItemsSection } from './ItemsSection';
import { LibraryPreparePanel } from '../components/LibraryPreparePanel';

export interface CollectionDetailRouteProps {
  collectionId: string;
}

/** A 403 on the collection or its ancestors is answered on the page ("no access"), not logged. */
const NO_ACCESS_IS_SHOWN = [403] as const;

export function CollectionDetailRoute({ collectionId }: CollectionDetailRouteProps) {
  const { t } = useI18n(['collections', 'common']);
  const navigate = useNavigate();

  useCollectionLive(collectionId);

  const { data: record, isLoading } = useCollection(collectionId, NO_ACCESS_IS_SHOWN);
  const favoriteIds = useFavoriteCollectionIds();
  const collection = record
    ? toCollectionSummary(record, { isFavorite: favoriteIds.has(record.id) })
    : undefined;

  // A deleted collection answers 404 for its children, rules and items: none is requested, and
  // none before the collection itself is known.
  const readsContents = record !== undefined && record.status !== 'deleted';
  const { data: ancestors } = useCollectionAncestors(collectionId, NO_ACCESS_IS_SHOWN);
  const { data: rules } = useCollectionRules(collectionId, { enabled: readsContents });
  const childrenQuery = useCollectionChildren(collectionId, { enabled: readsContents });
  const children = toCollectionSummaries(
    childrenQuery.data?.pages.flatMap((page) => page.data.items) ?? []
  );

  const setFavorite = useSetCollectionFavorite();
  const recover = useRecoverCollection();

  const [editOpen, setEditOpen] = useState(false);
  const [shareOpen, setShareOpen] = useState(false);
  const [rulesOpen, setRulesOpen] = useState(false);
  const [moveOpen, setMoveOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [childOpen, setChildOpen] = useState(false);

  if (isLoading) {
    return (
      <div className="flex flex-col items-center gap-3 py-16" data-testid="detail-loading">
        <Spinner />
        {isSettingUp(collectionId) && (
          <p className="text-sm text-[var(--color-text-secondary)]" data-testid="detail-setting-up">
            {t('DETAIL_V2.SETTING_UP')}
          </p>
        )}
      </div>
    );
  }

  if (!collection || !record) {
    return (
      <div className="py-16 text-center" data-testid="detail-not-found">
        <p className="text-sm text-[var(--color-text-secondary)]">{t('DETAIL.NOT_FOUND')}</p>
        <Link
          to={COLLECTIONS_LIST_PATH}
          className="mt-3 inline-block text-sm text-[var(--color-primary)]"
        >
          {t('DETAIL.BACK_TO_ALL')}
        </Link>
      </div>
    );
  }

  const hasRules = (rules?.length ?? 0) > 0;
  const isDeleted = collection.status === 'deleted';

  return (
    <div className="w-full animate-fade-in space-y-6">
      <nav
        className="flex flex-wrap items-center gap-1 text-sm"
        aria-label={t('DETAIL.BREADCRUMB')}
      >
        <Link
          to={COLLECTIONS_LIST_PATH}
          className="text-[var(--color-text-secondary)] hover:underline"
        >
          {t('TYPES.ALL')}
        </Link>
        {(ancestors ?? []).map((a) => (
          <span key={a.id} className="flex items-center gap-1">
            <ChevronRight className="h-3 w-3 text-[var(--color-text-secondary)]" />
            <Link
              to={COLLECTION_DETAIL_ROUTE}
              params={{ collectionId: a.id }}
              className="text-[var(--color-text-secondary)] hover:underline"
            >
              {a.name}
            </Link>
          </span>
        ))}
        <ChevronRight className="h-3 w-3 text-[var(--color-text-secondary)]" />
        <span className="text-[var(--color-text)]">{collection.name}</span>
      </nav>

      {isDeleted && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[var(--color-warning)] p-3"
          data-testid="detail-deleted-banner"
        >
          <p className="text-sm text-[var(--color-text)]">
            {t(
              collection.deletedHere ? 'DETAIL_V2.DELETED_BANNER' : 'DETAIL_V2.DELETED_ABOVE_BANNER'
            )}
          </p>
          {/* Only the deleted root can be recovered; a collection under it has nothing to undo. */}
          {collection.canDelete && collection.deletedHere && (
            <Button
              variant="secondary"
              size="sm"
              onPress={() =>
                recover.mutate(collectionId, {
                  onSuccess: () => toast.success(t('TREE_TOOLS.RECOVER_SUCCESS')),
                  onError: () => toast.error(t('TREE_TOOLS.RECOVER_ERROR')),
                })
              }
              isDisabled={recover.isPending}
              data-testid="detail-recover"
            >
              <RotateCcw className="mr-1 h-4 w-4" aria-hidden="true" />
              {t('TREE_TOOLS.RECOVER')}
            </Button>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 flex-1">
          <CollectionHeader
            collection={record}
            ancestors={ancestors ?? []}
            isShared={collection.isShared}
          />
        </div>

        {!isDeleted && (
          <div
            className="flex flex-wrap items-center gap-2"
            data-onboarding="collections-detail-actions"
          >
            <CollectionActionSlot slot="toolbar" collection={collection} />
            <Button
              variant="ghost"
              size="sm"
              onPress={() => setFavorite.mutate({ collectionId, favorite: !collection.isFavorite })}
              aria-label={collection.isFavorite ? t('CARD.UNPIN') : t('CARD.PIN')}
              data-testid="detail-favorite"
            >
              <Star className={`h-4 w-4 ${collection.isFavorite ? 'fill-current' : ''}`} />
            </Button>

            {collection.canEdit && (
              <>
                <Button
                  variant="secondary"
                  size="sm"
                  onPress={() => setChildOpen(true)}
                  data-testid="detail-add-child"
                >
                  <FolderPlus className="mr-1 h-4 w-4" />
                  {t('DETAIL.NEW_SUBCOLLECTION')}
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  onPress={() => setEditOpen(true)}
                  data-testid="detail-edit"
                >
                  <Pencil className="mr-1 h-4 w-4" />
                  {t('common:ACTIONS.EDIT')}
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  onPress={() => setRulesOpen(true)}
                  data-testid="detail-rules"
                >
                  <Sparkles className="mr-1 h-4 w-4" />
                  {t('SMART.RULES')}
                </Button>
                <Button variant="secondary" size="sm" onPress={() => setMoveOpen(true)}>
                  {t('MOVE.TITLE')}
                </Button>
              </>
            )}
            {collection.canShare && (
              <Button
                variant="secondary"
                size="sm"
                onPress={() => setShareOpen(true)}
                data-testid="detail-share"
              >
                <Share2 className="mr-1 h-4 w-4" />
                {t('SHARE.ADD')}
              </Button>
            )}
            {collection.canDelete && (
              <Button
                variant="danger"
                size="sm"
                onPress={() => setDeleteOpen(true)}
                data-testid="detail-delete"
              >
                <Trash2 className="mr-1 h-4 w-4" />
                {t('common:ACTIONS.DELETE')}
              </Button>
            )}
          </div>
        )}
      </div>

      {hasRules && (
        <section className="rounded-md border border-[var(--color-border)] p-4">
          <h2 className="text-sm font-medium text-[var(--color-text)]">{t('SMART.RULES')}</h2>
          <ul className="mt-2 space-y-1">
            {(rules ?? []).map((r) => (
              <li key={r.ruleId} className="text-sm text-[var(--color-text-secondary)]">
                <span className="text-[var(--color-text)]">{r.name}</span> ·{' '}
                {t(`SMART.STATE.${r.state.toUpperCase()}`)}
                {r.lastBackfill
                  ? ` · ${t('SMART.MATCH_COUNT', { count: r.lastBackfill.hitCount })}`
                  : ''}
              </li>
            ))}
          </ul>
        </section>
      )}

      {children.length > 0 && (
        <section>
          <h2 className="mb-3 text-lg font-semibold text-[var(--color-text)]">
            {t('DETAIL.SUBCOLLECTIONS')}
          </h2>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {children.map((c) => (
              <button
                key={c.id}
                type="button"
                onClick={() =>
                  navigate({ to: COLLECTION_DETAIL_ROUTE, params: { collectionId: c.id } })
                }
                className="rounded-md border border-[var(--color-border)] p-3 text-left hover:border-[var(--color-primary)]"
                data-testid="subcollection-card"
              >
                <p className="truncate text-sm font-medium text-[var(--color-text)]">{c.name}</p>
                <p className="text-xs text-[var(--color-text-secondary)]">
                  {t('COUNTS.ITEMS', { count: c.itemCount })}
                </p>
              </button>
            ))}
          </div>
          {childrenQuery.hasNextPage && (
            <Button
              variant="ghost"
              size="sm"
              className="mt-2"
              onPress={() => void childrenQuery.fetchNextPage()}
              isDisabled={childrenQuery.isFetchingNextPage}
            >
              {t('common:ACTIONS.LOAD_MORE')}
            </Button>
          )}
        </section>
      )}

      {isDeleted ? (
        <p
          className="py-8 text-center text-sm text-[var(--color-text-secondary)]"
          data-testid="detail-deleted-contents"
        >
          {t('DETAIL_V2.DELETED_CONTENTS')}
        </p>
      ) : (
        <>
          {/* A voice / character / style collection is a reference library: its provider
              resources are prepared here. Renders nothing for other types. */}
          <LibraryPreparePanel
            collectionId={collectionId}
            collectionTypeId={collection.typeId}
            canEdit={collection.canEdit}
          />
          <ItemsSection
            collection={{ id: collectionId, name: collection.name }}
            summary={collection}
            canContribute={collection.canContribute}
            hasRules={hasRules}
          />
        </>
      )}

      {hasRules && !isDeleted && (
        <ExcludedItemsPanel
          collectionId={collectionId}
          canRestore={collection.canContribute && !isDeleted}
        />
      )}

      <CollectionFormDialog
        isOpen={editOpen}
        onClose={() => setEditOpen(false)}
        collection={collection}
      />
      <CollectionFormDialog
        isOpen={childOpen}
        onClose={() => setChildOpen(false)}
        parentId={collectionId}
      />
      <ShareCollectionDialog
        isOpen={shareOpen}
        onClose={() => setShareOpen(false)}
        collectionId={collectionId}
        collectionName={collection.name}
      />
      <CollectionRulesDialog
        isOpen={rulesOpen}
        onClose={() => setRulesOpen(false)}
        collectionId={collectionId}
        collectionName={collection.name}
      />
      <MoveCollectionDialog
        isOpen={moveOpen}
        onClose={() => setMoveOpen(false)}
        collection={collection}
      />
      <DeleteCollectionDialog
        isOpen={deleteOpen}
        onClose={() => setDeleteOpen(false)}
        collectionId={collectionId}
        collectionName={collection.name}
        subCollectionCount={record.counts.subtreeCollectionCount}
        explainRootOnly
        onDeleted={() => navigate({ to: COLLECTIONS_LIST_PATH })}
      />
    </div>
  );
}
