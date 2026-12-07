/**
 * useAssetCardActions — ONE hook wiring card actions to REAL mutations.
 *
 * Replaces the dead AssetActionsContext layer. A grid orchestrator calls
 * this once per grid and passes `getActions` down; per-card calls resolve
 * live state (favorited) in O(1) via a Set built from one useFavoriteStatus
 * query — never one query per card.
 *
 * Returns:
 * - getActions(data): resolved CardAction[] for the screen context
 * - dialogs: portal-hosted AddToCollectionDialog + DeleteConfirmationModal
 *   (render ONCE per grid, next to the grid)
 *
 * Wiring:
 * - open            → router navigate /assets/$assetId
 * - favorite        → useAddFavorite / useRemoveFavorite ({itemType:'asset'})
 * - download        → useDownloads (POST /downloads): the viewer copy, presigned and
 *                     started by the browser; greyed out without assets:download
 * - share           → useCreateShareLink → clipboard + toast
 * - addToCollection → AddToCollectionDialog (useBulkAddItemsToCollection; assets and segments)
 * - addToBin        → useAssetBinActions().addItem(cardDataToBinItem)
 * - delete          → DeleteConfirmationModal + useDeleteAsset (POST /assets/{id}/trash)
 * - requestBulkDelete → DeleteConfirmationModal + useBulkDeleteAssets (POST /assets/bulk/trash)
 *
 * Delete is gated on the CASL `delete` ability for each asset (permission set grants plus
 * the asset restrictions — e.g. processing and published assets cannot be deleted). An
 * asset the user may not delete gets the action GREYED OUT rather than hidden, so the
 * control stays discoverable; the server enforces `assets:delete` regardless.
 */

import { useCallback, useMemo, useState, type ReactNode } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { useAddFavorite, useRemoveFavorite } from '@/features/me/api/meHooks';
import { useFavoriteStatus } from '@/features/me/hooks/useFavoriteStatus';
import {
  useCreateShareLink,
  useDeleteAsset,
  useBulkDeleteAssets,
  MAX_BULK_DELETE,
  type BulkDeleteAssetResult,
} from '@/features/assets/api';
import { describeDeleteRefusal, refusalFromError } from '@/features/assets/utils/deleteRefusal';
import { useAssetPermissions, type AssetStatusType } from '@/authorization';
import { useAuthUser } from '@/features/auth';
import { useAssetBinActions } from '@/features/asset-bin';
import { useDownloads } from '@/features/downloads';
import { cardDataToBinItem, segmentToBinItem } from '@/features/asset-bin/utils/toBinItem';
import { DeleteConfirmationModal } from '@/shared/components/modals';
import { toast } from '@/shared/toast';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { AddToCollectionDialog } from './AddToCollectionDialog';
import type { CollectionItemInput } from '@/features/collections/api';
import {
  ACTIONS_BY_CONTEXT,
  ACTION_ICONS,
  ACTION_LABEL_KEYS,
  INLINE_ACTION_COUNT,
} from './registry';
import { serializeExtentParam } from '@/shared/types/ref';
import { toAssetSegmentRef, type SegmentCardRef } from '../segmentRef';
import type {
  AssetCardData,
  CardAction,
  CardScreenContext,
  SegmentCardAction,
  SegmentCardData,
} from '../types';

export interface UseAssetCardActionsResult {
  /** Resolve the concrete actions for one card. */
  getActions: (data: AssetCardData) => CardAction[];
  /**
   * Resolve the actions for one ASSET SEGMENT card. The subject is the
   * segment's own ref, so "add to bin" adds the moment and "open" opens the asset at it.
   * Only actions a surface can honour for a segment are returned; "open asset" is added
   * so the whole file is still one press away.
   */
  getSegmentActions: (data: SegmentCardData) => SegmentCardAction[];
  /** Hosted dialogs — render once per grid. */
  dialogs: ReactNode;
  /** Whether the user may delete this asset (CASL). */
  canDeleteAsset: (data: AssetCardData) => boolean;
  /**
   * Open the confirmation for deleting several assets. Only the ones the user may delete
   * are sent; the rest are reported as skipped.
   */
  requestBulkDelete: (assets: AssetCardData[]) => void;
}

/**
 * The reason shared by the most refused assets in a bulk result — or "you don't have
 * permission" when the client skipped more assets than the server refused. Exported for tests.
 */
export function mostCommonRefusal(
  t: (key: string, options?: Record<string, unknown>) => string,
  results: BulkDeleteAssetResult[],
  skippedForPermission: number
): string {
  const counts = new Map<string, number>();
  for (const r of results) {
    if (r.result === 'deleted') continue;
    const sentence = describeDeleteRefusal(t, r);
    counts.set(sentence, (counts.get(sentence) ?? 0) + 1);
  }
  if (skippedForPermission > 0) {
    const forbidden = t('CARD_ACTIONS.DELETE_FORBIDDEN');
    counts.set(forbidden, (counts.get(forbidden) ?? 0) + skippedForPermission);
  }
  let best = t('CARD_ACTIONS.DELETE_FAILED');
  let bestCount = 0;
  for (const [sentence, n] of counts) {
    if (n > bestCount) {
      best = sentence;
      bestCount = n;
    }
  }
  return best;
}

/** A surface that can hold an asset segment: receives the ref and the card it came from. */
export type SegmentTarget = (segment: SegmentCardRef, data: SegmentCardData) => void;

export interface SegmentTargets {
  bin: SegmentTarget | null;
  collection: SegmentTarget | null;
  share: SegmentTarget | null;
}

/**
 * The deep link to a segment: its asset, focused on the extent (`seg=`), with the lane it
 * came from as a hint (`lane=`). Identity is the asset + extent; the
 * lane only steers which tab opens.
 */
export function segmentDeepLink(segment: SegmentCardRef, origin: string): string {
  const params = new URLSearchParams({ seg: serializeExtentParam(segment.ref.extent) });
  const lane = segment.provenance[0]?.namespace;
  if (lane) params.set('lane', lane);
  return `${origin}/assets/${encodeURIComponent(segment.ref.assetId)}?${params.toString()}`;
}

/**
 * Resolve the segment targets this build can honour: the bin (phase 6), collections
 * (phase 7) and share links (phase 10) all take a segment ref.
 */
function useSegmentTargets(
  openCollectionDialog: (items: CollectionItemInput[]) => void,
  shareSegment: (segment: SegmentCardRef) => Promise<void>
): SegmentTargets {
  const { addItem } = useAssetBinActions();
  return useMemo(
    () => ({
      bin: (segment, data) => addItem(segmentToBinItem(segment, data)),
      collection: (segment) =>
        openCollectionDialog([
          {
            ref: segment.ref,
            ...(segment.provenance.length ? { provenance: segment.provenance } : {}),
          },
        ]),
      share: (segment) => void shareSegment(segment),
    }),
    [addItem, openCollectionDialog, shareSegment]
  );
}

/**
 * @param assetIds The assets this grid shows. Their favorite state is looked up
 *   directly (`useFavoriteStatus`), so hearts are right however many favorites the
 *   user has.
 */
export function useAssetCardActions(
  context: CardScreenContext,
  assetIds: readonly string[]
): UseAssetCardActionsResult {
  const { t } = useI18n('assets');
  const navigate = useNavigate();

  // One lookup per grid for the assets it shows → O(1) membership per card.
  const { favoriteIds: favoriteSet, isKnown: isFavoriteKnown } = useFavoriteStatus(
    'asset',
    assetIds
  );

  const addFavorite = useAddFavorite();
  const removeFavorite = useRemoveFavorite();
  const { download, canDownload } = useDownloads();
  const createShareLink = useCreateShareLink();
  const deleteAsset = useDeleteAsset();
  const bulkDelete = useBulkDeleteAssets();
  const { addItem: addToBin } = useAssetBinActions();
  const { canDeleteThis } = useAssetPermissions();
  const tenantId = useAuthUser()?.tenantId ?? '';

  /**
   * Where a SEGMENT can go: the bin, collections and share links each hold the
   * segment ref. A target left `null` OMITS its action from a segment card rather than
   * silently redirecting it to the asset.
   */
  // Dialog state — hosted here, rendered once per grid via `dialogs`.
  const [collectionTargets, setCollectionTargets] = useState<CollectionItemInput[] | null>(null);
  /** Share a segment: the link records the segment as its subject; the copied URL opens it. */
  const shareSegment = useCallback(
    async (segment: SegmentCardRef) => {
      try {
        await createShareLink.mutateAsync({ assetId: segment.ref.assetId, subject: segment.ref });
        await navigator.clipboard.writeText(segmentDeepLink(segment, window.location.origin));
        toast.success(t('CARD_ACTIONS.SHARE_LINK_COPIED'));
      } catch (error) {
        logger.error('[CardActions] segment share failed', {
          assetId: segment.ref.assetId,
          error,
        });
        toast.error(t('CARD_ACTIONS.SHARE_FAILED'));
      }
    },
    [createShareLink, t]
  );
  const segmentTargets = useSegmentTargets(setCollectionTargets, shareSegment);
  const [deleteTarget, setDeleteTarget] = useState<AssetCardData | null>(null);
  const [bulkDeleteTargets, setBulkDeleteTargets] = useState<AssetCardData[] | null>(null);

  // The CASL instance check. Grants are conditioned on the user's tenant and the
  // restrictions on status, so both must be on the subject or the check cannot match.
  const canDeleteAsset = useCallback(
    (data: AssetCardData): boolean =>
      canDeleteThis({
        __typename: 'Asset',
        id: data.id,
        tenantId,
        ownerId: data.owner?.id ?? '',
        status: (data.status ?? 'active') as AssetStatusType,
      }),
    [canDeleteThis, tenantId]
  );

  const handleFavorite = useCallback(
    async (data: AssetCardData) => {
      const isFavorited = favoriteSet.has(data.id);
      try {
        if (isFavorited) {
          await removeFavorite.mutateAsync({ itemType: 'asset', itemId: data.id });
        } else {
          await addFavorite.mutateAsync({ itemType: 'asset', itemId: data.id });
        }
      } catch (error) {
        logger.error('[CardActions] favorite toggle failed', { assetId: data.id, error });
        toast.error(t('CARD_ACTIONS.FAVORITE_FAILED'));
      }
    },
    [favoriteSet, addFavorite, removeFavorite, t]
  );

  // A card downloads what a viewer of the asset sees (the viewing proxy, else the
  // original). Errors are reported by useDownloads itself.
  const handleDownload = useCallback(
    (data: AssetCardData) => download([{ assetId: data.id }]),
    [download]
  );

  const handleShare = useCallback(
    async (data: AssetCardData) => {
      try {
        // Creates the share-link record; the copied URL is the asset deep
        // link (the backend share-links response carries no public URL yet).
        await createShareLink.mutateAsync({ assetId: data.id });
        await navigator.clipboard.writeText(`${window.location.origin}/assets/${data.id}`);
        toast.success(t('CARD_ACTIONS.SHARE_LINK_COPIED'));
      } catch (error) {
        logger.error('[CardActions] share failed', { assetId: data.id, error });
        toast.error(t('CARD_ACTIONS.SHARE_FAILED'));
      }
    },
    [createShareLink, t]
  );

  const handleDeleteConfirm = useCallback(() => {
    if (!deleteTarget) return;
    // Re-checked at confirm time: the dialog may have stayed open while the asset's
    // status (or the user's permissions) changed.
    if (!canDeleteAsset(deleteTarget)) {
      setDeleteTarget(null);
      return;
    }
    deleteAsset.mutate(deleteTarget.id, {
      onSuccess: () => toast.success(t('CARD_ACTIONS.DELETE_SUCCESS')),
      // Says WHY (e.g. "can't be deleted while it is Quarantined"), from the server's
      // code + status, rather than a bare "could not delete".
      onError: (error) => toast.error(describeDeleteRefusal(t, refusalFromError(error))),
      onSettled: () => setDeleteTarget(null),
    });
  }, [deleteTarget, deleteAsset, canDeleteAsset, t]);

  const requestBulkDelete = useCallback((assets: AssetCardData[]) => {
    if (assets.length > 0) setBulkDeleteTargets(assets);
  }, []);

  const handleBulkDeleteConfirm = useCallback(() => {
    if (!bulkDeleteTargets) return;
    const allowed = bulkDeleteTargets.filter(canDeleteAsset).slice(0, MAX_BULK_DELETE);
    const skipped = bulkDeleteTargets.length - allowed.length;
    if (allowed.length === 0) {
      setBulkDeleteTargets(null);
      return;
    }
    bulkDelete.mutate(
      allowed.map((a) => a.id),
      {
        onSuccess: (result) => {
          const failed = result.failed + result.notAttempted + skipped;
          if (failed === 0) {
            toast.success(t('CARD_ACTIONS.BULK_DELETE_SUCCESS', { count: result.deleted }));
            return;
          }
          // The most common reason, so a partial result says why without listing hundreds.
          const reason = mostCommonRefusal(t, result.results, skipped);
          toast.error(
            t('CARD_ACTIONS.BULK_DELETE_PARTIAL_REASON', {
              deleted: result.deleted,
              failed,
              reason,
            })
          );
        },
        onError: (error) => toast.error(describeDeleteRefusal(t, refusalFromError(error))),
        onSettled: () => setBulkDeleteTargets(null),
      }
    );
  }, [bulkDeleteTargets, bulkDelete, canDeleteAsset, t]);

  const getActions = useCallback(
    (data: AssetCardData): CardAction[] => {
      const ids = ACTIONS_BY_CONTEXT[context];
      // `open` renders as the centered primary "Details" button; the
      // remaining ids split inline icons / overflow menu by position.
      let secondaryIndex = 0;
      return ids.map((id) => {
        const placement =
          id === 'open'
            ? ('primary' as const)
            : secondaryIndex++ < INLINE_ACTION_COUNT
              ? ('inline' as const)
              : ('overflow' as const);
        const base = { id, icon: ACTION_ICONS[id], placement };

        switch (id) {
          case 'open':
            return {
              ...base,
              labelKey: ACTION_LABEL_KEYS.open,
              onAction: (d: AssetCardData) =>
                void navigate({ to: '/assets/$assetId', params: { assetId: d.id } }),
            };
          case 'favorite': {
            const isFavorited = favoriteSet.has(data.id);
            return {
              ...base,
              labelKey: isFavorited ? 'CARD_ACTIONS.UNFAVORITE' : ACTION_LABEL_KEYS.favorite,
              isActive: (d: AssetCardData) => favoriteSet.has(d.id),
              // Unknown until the lookup answers: a press now could add a duplicate.
              isDisabled: (d: AssetCardData) => !isFavoriteKnown(d.id),
              onAction: (d: AssetCardData) => void handleFavorite(d),
            };
          }
          case 'addToCollection':
            return {
              ...base,
              labelKey: ACTION_LABEL_KEYS.addToCollection,
              onAction: (d: AssetCardData) =>
                setCollectionTargets([{ ref: { kind: 'asset', assetId: d.id } }]),
            };
          case 'download':
            return {
              ...base,
              labelKey: ACTION_LABEL_KEYS.download,
              // Greyed out, not hidden, without assets:download.
              isDisabled: () => !canDownload,
              onAction: (d: AssetCardData) => {
                if (canDownload) void handleDownload(d);
              },
            };
          case 'share':
            return {
              ...base,
              labelKey: ACTION_LABEL_KEYS.share,
              onAction: (d: AssetCardData) => void handleShare(d),
            };
          case 'addToBin':
            return {
              ...base,
              labelKey: ACTION_LABEL_KEYS.addToBin,
              onAction: (d: AssetCardData) => addToBin(cardDataToBinItem(d)),
            };
          case 'delete':
            return {
              ...base,
              labelKey: ACTION_LABEL_KEYS.delete,
              variant: 'danger' as const,
              // Greyed out, not hidden: the user can see the action exists.
              isDisabled: (d: AssetCardData) => !canDeleteAsset(d),
              onAction: (d: AssetCardData) => {
                if (canDeleteAsset(d)) setDeleteTarget(d);
              },
            };
        }
      });
    },
    [
      context,
      favoriteSet,
      isFavoriteKnown,
      navigate,
      handleFavorite,
      handleDownload,
      canDownload,
      handleShare,
      addToBin,
      canDeleteAsset,
    ]
  );

  /**
   * Segment actions: a subset of the context's asset actions, re-targeted at the
   * segment ref. Favorite/download/delete are asset-level concepts (a segment is not a
   * stored thing to favourite, download or delete) and are not offered on a moment.
   * `addToBin` / `addToCollection` / `share` carry the ref and land in their phases of the
   * segments plan; until a surface accepts a segment it is omitted here rather than
   * silently acting on the asset — the defect this replaces.
   */
  const getSegmentActions = useCallback(
    (data: SegmentCardData): SegmentCardAction[] => {
      const segment = toAssetSegmentRef(data);
      if (!segment) return [];
      const extentParam = serializeExtentParam(segment.ref.extent);
      const openAt = (d: SegmentCardData) =>
        void navigate({
          to: '/assets/$assetId',
          params: { assetId: d.assetId },
          search: {
            source: 'search',
            t: (d.startMs ?? 0) / 1000,
            ...(d.endMs != null && d.endMs > (d.startMs ?? 0) ? { te: d.endMs / 1000 } : {}),
            seg: extentParam,
            ...(d.namespace ? { lane: d.namespace } : {}),
          },
        });
      const ids = ACTIONS_BY_CONTEXT[context];
      const out: SegmentCardAction[] = [];
      let secondaryIndex = 0;
      const place = () =>
        secondaryIndex++ < INLINE_ACTION_COUNT ? ('inline' as const) : ('overflow' as const);
      for (const id of ids) {
        if (id === 'open') {
          out.push({
            id,
            icon: ACTION_ICONS.open,
            placement: 'primary',
            labelKey: ACTION_LABEL_KEYS.open,
            onAction: openAt,
          });
          continue;
        }
        if (id === 'addToBin' && segmentTargets.bin) {
          out.push({
            id,
            icon: ACTION_ICONS.addToBin,
            placement: place(),
            labelKey: ACTION_LABEL_KEYS.addToBin,
            onAction: (d) => segmentTargets.bin?.(toAssetSegmentRef(d)!, d),
          });
        }
        if (id === 'addToCollection' && segmentTargets.collection) {
          out.push({
            id,
            icon: ACTION_ICONS.addToCollection,
            placement: place(),
            labelKey: ACTION_LABEL_KEYS.addToCollection,
            onAction: (d) => segmentTargets.collection?.(toAssetSegmentRef(d)!, d),
          });
        }
        if (id === 'share' && segmentTargets.share) {
          out.push({
            id,
            icon: ACTION_ICONS.share,
            placement: place(),
            labelKey: ACTION_LABEL_KEYS.share,
            onAction: (d) => segmentTargets.share?.(toAssetSegmentRef(d)!, d),
          });
        }
      }
      // The whole file, one press away — segment-only, never on an asset card.
      out.push({
        id: 'openAsset',
        icon: ACTION_ICONS.open,
        placement: place(),
        labelKey: 'CARD_ACTIONS.OPEN_ASSET',
        onAction: (d) => void navigate({ to: '/assets/$assetId', params: { assetId: d.assetId } }),
      });
      return out;
    },
    [context, navigate, segmentTargets]
  );

  const dialogs = (
    <>
      <AddToCollectionDialog
        isOpen={collectionTargets !== null}
        onClose={() => setCollectionTargets(null)}
        items={collectionTargets ?? []}
      />
      <DeleteConfirmationModal
        isOpen={deleteTarget !== null}
        onClose={() => setDeleteTarget(null)}
        onConfirm={handleDeleteConfirm}
        isDeleting={deleteAsset.isPending}
        itemName={deleteTarget?.filename}
      />
      <DeleteConfirmationModal
        isOpen={bulkDeleteTargets !== null}
        onClose={() => setBulkDeleteTargets(null)}
        onConfirm={handleBulkDeleteConfirm}
        isDeleting={bulkDelete.isPending}
        title={t('CARD_ACTIONS.BULK_DELETE_TITLE', { count: bulkDeleteTargets?.length ?? 0 })}
        description={t('CARD_ACTIONS.BULK_DELETE_DESCRIPTION', {
          count: bulkDeleteTargets?.length ?? 0,
        })}
      />
    </>
  );

  return {
    getActions,
    getSegmentActions,
    dialogs,
    canDeleteAsset,
    requestBulkDelete,
  };
}
