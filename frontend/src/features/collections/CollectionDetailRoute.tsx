/**
 * CollectionDetailRoute — what is actually inside a collection.
 *
 * A few things about the data shape drive this screen:
 *
 * * **The API returns membership references, not assets.** `/assets` yields
 *   `{ assetId, addedAt, addedBy }` — the Collections service does not own asset
 *   data, so names and thumbnails are resolved client-side through the shared
 *   asset-enrichment hook (the same route cover art takes). That also means an
 *   asset can be *unresolvable* — deleted or not visible to this user — and the
 *   screen has to say so rather than render a broken tile.
 * * **Sub-collections are first-class.** A collection is a tree node, so the
 *   screen lists children and lets you walk into them, with a breadcrumb built
 *   from the denormalised ancestor path.
 * * **Rules only exist for dynamic and hybrid collections**, and how an asset
 *   arrived matters: a rule-added asset that is removed by hand gets a tombstone
 *   so the evaluator never re-adds it. Removing is therefore a meaningful,
 *   sticky action and is labelled as such.
 */

import { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate } from '@tanstack/react-router';
import {
  ChevronRight,
  FolderPlus,
  Pencil,
  Play,
  Share2,
  Sparkles,
  Star,
  Trash2,
} from 'lucide-react';
import { Badge, Button, Spinner, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useAssetDisplayEnrichment } from '@/features/dashboard/hooks/useFavoriteEnrichment';
import {
  useCollection,
  useCollectionAncestors,
  useCollectionItems,
  useCollectionChildren,
  useCollectionMembers,
  useCollectionRules,
  useEvaluateCollectionRules,
  usePrefetchShareablePrincipals,
  useRemoveItemFromCollection,
  useToggleCollectionFavorite,
} from './api';
import { CollectionItemTile } from './components/CollectionItemTile';
import {
  CollectionFormDialog,
  CollectionRulesDialog,
  DeleteCollectionDialog,
  MoveCollectionDialog,
  ShareCollectionDialog,
} from './components';

export interface CollectionDetailRouteProps {
  collectionId: string;
}

export function CollectionDetailRoute({ collectionId }: CollectionDetailRouteProps) {
  const { t } = useI18n(['collections', 'common']);
  const navigate = useNavigate();

  const { data: collection, isLoading } = useCollection(collectionId);

  // Warm the share picker's directory as soon as the collection opens, so the list
  // is in cache before anyone reaches for the share dialog. It is a cross-service
  // read on the server side and the slowest thing the dialog needs; fetching it on
  // dialog open means staring at a disabled field. Idempotent while fresh, so
  // moving between collections does not re-request it.
  const prefetchPrincipals = usePrefetchShareablePrincipals();
  useEffect(() => {
    prefetchPrincipals();
  }, [prefetchPrincipals]);
  const { data: ancestors } = useCollectionAncestors(collectionId);
  const { data: members } = useCollectionMembers(collectionId);
  const { data: rules } = useCollectionRules(collectionId);
  const { data: children } = useCollectionChildren(collectionId);
  const { data: memberships, isLoading: assetsLoading } = useCollectionItems(collectionId);

  const removeItem = useRemoveItemFromCollection();
  // Per-row pending state: one in-flight removal must not lock every other row's
  // Remove button (the mutation's isPending is shared across all calls).
  const [removingKeys, setRemovingKeys] = useState<ReadonlySet<string>>(() => new Set());
  const removeMember = (refKey: string) => {
    setRemovingKeys((prev) => new Set(prev).add(refKey));
    removeItem.mutate(
      { collectionId, refKey },
      {
        onSuccess: () => toast.success(t('DETAIL.ASSET_REMOVED')),
        onError: () => toast.error(t('DETAIL.ASSET_REMOVE_ERROR')),
        onSettled: () =>
          setRemovingKeys((prev) => {
            const next = new Set(prev);
            next.delete(refKey);
            return next;
          }),
      }
    );
  };
  const toggleFavorite = useToggleCollectionFavorite();
  const evaluateRules = useEvaluateCollectionRules();

  const [editOpen, setEditOpen] = useState(false);
  const [shareOpen, setShareOpen] = useState(false);
  const [rulesOpen, setRulesOpen] = useState(false);
  const [moveOpen, setMoveOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [childOpen, setChildOpen] = useState(false);

  // Items carry refs; resolve display data for their OWNING assets (a segment shows
  // its asset's poster and name beside its own extent).
  const assetIds = useMemo(
    () =>
      Array.from(
        new Set(
          (memberships ?? []).flatMap((m) => (m.ref.kind === 'entity' ? [] : [m.ref.assetId]))
        )
      ),
    [memberships]
  );
  const { byItemId, unavailableIds, isEnriching } = useAssetDisplayEnrichment(assetIds);

  if (isLoading) {
    return (
      <div className="flex justify-center py-16">
        <Spinner />
      </div>
    );
  }

  if (!collection) {
    return (
      <div className="py-16 text-center">
        <p className="text-sm text-[var(--color-text-secondary)]">{t('DETAIL.NOT_FOUND')}</p>
        <Link
          to="/collections/all"
          className="mt-3 inline-block text-sm text-[var(--color-primary)]"
        >
          {t('DETAIL.BACK_TO_ALL')}
        </Link>
      </div>
    );
  }

  const perms = collection.permissions;
  const membership = collection.membershipType ?? 'manual';
  const hasRules = membership === 'dynamic' || membership === 'hybrid';

  return (
    <div className="w-full animate-fade-in space-y-6">
      {/* Breadcrumb — built from the denormalised ancestor path. */}
      <nav
        className="flex flex-wrap items-center gap-1 text-sm"
        aria-label={t('DETAIL.BREADCRUMB')}
      >
        <Link to="/collections/all" className="text-[var(--color-text-secondary)] hover:underline">
          {t('TYPES.ALL')}
        </Link>
        {(ancestors ?? []).map((a) => (
          <span key={a.collectionId} className="flex items-center gap-1">
            <ChevronRight className="h-3 w-3 text-[var(--color-text-secondary)]" />
            <Link
              to="/collections/$collectionId"
              params={{ collectionId: a.collectionId }}
              className="text-[var(--color-text-secondary)] hover:underline"
            >
              {a.name}
            </Link>
          </span>
        ))}
        <ChevronRight className="h-3 w-3 text-[var(--color-text-secondary)]" />
        <span className="text-[var(--color-text)]">{collection.name}</span>
      </nav>

      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-3xl font-bold text-[var(--color-text)] md:text-4xl">
              {collection.name}
            </h1>
            <Badge variant={hasRules ? 'primary' : 'default'} data-testid="membership-badge">
              {membership === 'manual'
                ? t('CREATE.MANUAL')
                : membership === 'dynamic'
                  ? t('CREATE.SMART')
                  : t('CREATE.HYBRID')}
            </Badge>
            {collection.isShared && <Badge variant="default">{t('DETAIL.SHARED_BADGE')}</Badge>}
          </div>
          {collection.description && (
            <p className="mt-2 max-w-3xl text-[var(--color-text-secondary)]">
              {collection.description}
            </p>
          )}
          <p className="mt-2 text-sm text-[var(--color-text-secondary)]">
            {t('COUNTS.ITEMS', { count: collection.assetCount ?? 0 })}
            {(collection.subCollectionCount ?? 0) > 0 &&
              ` · ${t('COUNTS.COLLECTIONS', { count: collection.subCollectionCount })}`}
            {members &&
              members.length > 0 &&
              ` · ${t('DETAIL.SHARED_WITH', { count: members.length })}`}
          </p>
        </div>

        <div
          className="flex flex-wrap items-center gap-2"
          data-onboarding="collections-detail-actions"
        >
          <Button
            variant="ghost"
            size="sm"
            onPress={() =>
              toggleFavorite.mutate({
                collectionId,
                isFavorite: Boolean(collection.isFavorite),
              })
            }
            aria-label={collection.isFavorite ? t('CARD.UNPIN') : t('CARD.PIN')}
            data-testid="detail-favorite"
          >
            <Star className={`h-4 w-4 ${collection.isFavorite ? 'fill-current' : ''}`} />
          </Button>

          {perms?.canEdit && (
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
            </>
          )}
          {perms?.canEdit && hasRules && (
            <Button
              variant="secondary"
              size="sm"
              onPress={() => setRulesOpen(true)}
              data-testid="detail-rules"
            >
              <Sparkles className="mr-1 h-4 w-4" />
              {t('SMART.RULES')}
            </Button>
          )}
          {perms?.canShare && (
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
          {perms?.canDelete && (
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
      </div>

      {/* Smart-collection summary */}
      {hasRules && (
        <section className="rounded-md border border-[var(--color-border)] p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-medium text-[var(--color-text)]">{t('SMART.RULES')}</h2>
            {perms?.canEdit && (
              <Button
                variant="secondary"
                size="sm"
                onPress={() =>
                  evaluateRules.mutate(
                    { collectionId },
                    {
                      onSuccess: (r) =>
                        r.evaluated
                          ? toast.success(
                              t('SMART.EVALUATED', { added: r.added, removed: r.removed })
                            )
                          : toast.warning(t('SMART.NOT_EVALUATED')),
                      onError: () => toast.error(t('SMART.EVALUATE_ERROR')),
                    }
                  )
                }
                isDisabled={evaluateRules.isPending || !rules || rules.length === 0}
                isPending={evaluateRules.isPending}
                data-testid="detail-evaluate"
              >
                <Play className="mr-1 h-4 w-4" />
                {t('SMART.EVALUATE_NOW')}
              </Button>
            )}
          </div>
          {!rules || rules.length === 0 ? (
            <p className="mt-2 text-sm text-[var(--color-text-secondary)]">{t('SMART.NO_RULES')}</p>
          ) : (
            <ul className="mt-2 space-y-1">
              {rules.map((r) => (
                <li key={r.ruleId} className="text-sm text-[var(--color-text-secondary)]">
                  <span className="text-[var(--color-text)]">{r.name}</span>{' '}
                  {r.conditions
                    .map((c) => `${c.field} ${c.operator} ${String(c.value ?? '')}`.trim())
                    .join(` ${r.logicalOperator} `)}{' '}
                  · {t('SMART.MATCH_COUNT', { count: r.matchCount })}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {/* Sub-collections */}
      {children && children.length > 0 && (
        <section>
          <h2 className="mb-3 text-lg font-semibold text-[var(--color-text)]">
            {t('DETAIL.SUBCOLLECTIONS')}
          </h2>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {children.map((c) => (
              <button
                key={c.collectionId}
                type="button"
                onClick={() =>
                  navigate({
                    to: '/collections/$collectionId',
                    params: { collectionId: c.collectionId },
                  })
                }
                className="rounded-md border border-[var(--color-border)] p-3 text-left hover:border-[var(--color-primary)]"
                data-testid="subcollection-card"
              >
                <p className="truncate text-sm font-medium text-[var(--color-text)]">{c.name}</p>
                <p className="text-xs text-[var(--color-text-secondary)]">
                  {t('COUNTS.ITEMS', { count: c.assetCount ?? 0 })}
                </p>
              </button>
            ))}
          </div>
        </section>
      )}

      {/* Contents */}
      <section>
        <h2 className="mb-3 text-lg font-semibold text-[var(--color-text)]">
          {t('DETAIL.CONTENTS')}
        </h2>

        {assetsLoading ? (
          <div className="flex justify-center py-10">
            <Spinner />
          </div>
        ) : !memberships || memberships.length === 0 ? (
          <p className="py-10 text-center text-sm text-[var(--color-text-secondary)]">
            {hasRules ? t('DETAIL.EMPTY_SMART') : t('DETAIL.EMPTY_MANUAL')}
          </p>
        ) : (
          <ul
            className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4"
            data-testid="asset-grid"
          >
            {memberships.map((m) => {
              const ownerId = m.ref.kind === 'entity' ? '' : m.ref.assetId;
              return (
                <CollectionItemTile
                  key={m.refKey}
                  member={m}
                  info={byItemId?.get(ownerId)}
                  // Deleted or not visible to this user: say so instead of a broken tile.
                  unavailable={Boolean(unavailableIds?.has(ownerId))}
                  isEnriching={Boolean(isEnriching)}
                  collection={{ id: collectionId, name: collection.name }}
                  canEdit={Boolean(perms?.canEdit)}
                  removing={removingKeys.has(m.refKey)}
                  onRemove={() => removeMember(m.refKey)}
                />
              );
            })}
          </ul>
        )}

        {/* Removing a rule-added asset is sticky — worth saying once, here. */}
        {hasRules && memberships && memberships.length > 0 && (
          <p className="mt-3 text-xs text-[var(--color-text-secondary)]">
            {t('DETAIL.REMOVE_IS_STICKY')}
          </p>
        )}
      </section>

      {/* Dialogs */}
      <CollectionFormDialog
        isOpen={editOpen}
        onClose={() => setEditOpen(false)}
        collection={collection}
      />
      <CollectionFormDialog
        isOpen={childOpen}
        onClose={() => setChildOpen(false)}
        parentCollectionId={collectionId}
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
        membershipType={membership}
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
        subCollectionCount={collection.subCollectionCount ?? 0}
        // Nothing to return to once it is gone.
        onDeleted={() => navigate({ to: '/collections/all' })}
      />
    </div>
  );
}
