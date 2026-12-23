/**
 * BulkStorageTierDialog — "Move to tier…" over many assets (asset-storage-tiering spec,
 * opened from the Asset Bin.
 *
 * The same tier picker as the single-asset dialog, sent to `POST assets/bulk/tier`. Every
 * selection is previewed with `dryRun` first, so the user confirms what they see: the route
 * decides at most {@link BULK_TIER_PREVIEW_MAX} assets per dry run, so a larger selection
 * is previewed in chunks with progress, and the list shows the first
 * {@link PREVIEW_ROWS_SHOWN} files with the rest counted. Above {@link BULK_TIER_MAX}
 * assets (the route's limit) nothing is sent. A queued bulk is decided by the worker and
 * its outcome arrives as a notification. Mount it per opening: it holds one request id per
 * mount, so a retried confirm re-presents the same bulk instead of queueing it twice. Hidden without
 * `assets:tier`; the caller gates it.
 */

import { useEffect, useState } from 'react';
import { Database } from 'lucide-react';
import { Button } from '@/config/design-system';
import { Dialog, Spinner } from '@/shared/components/ui/primitives';
import { toast } from '@/shared/toast';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import {
  BULK_TIER_MAX,
  BULK_TIER_PREVIEW_MAX,
  previewBulkTier,
  useBulkTier,
  type StorageClass,
  type StorageTier,
  type TierItemOutcome,
  type TierSelector,
} from '../../../api/storageTiering';
import { PreviewRow, TierSelectorFields } from './StorageTierDialog';

export interface BulkStorageTierDialogProps {
  isOpen: boolean;
  onClose: () => void;
  assetIds: string[];
  /** Asset names by id, to label preview rows. */
  names?: Record<string, string>;
}

const newRequestId = () => crypto.randomUUID();

/** Preview rows rendered; the rest are counted, so 10,000 files never render at once. */
const PREVIEW_ROWS_SHOWN = 200;

export function BulkStorageTierDialog({
  isOpen,
  onClose,
  assetIds,
  names,
}: BulkStorageTierDialogProps) {
  const { t } = useI18n(['assets', 'common']);
  const bulkMutation = useBulkTier();
  const [tier, setTier] = useState<StorageTier>('offline');
  const [advanced, setAdvanced] = useState(false);
  const [storageClass, setStorageClass] = useState<StorageClass>('DEEP_ARCHIVE');
  const [includeDerived, setIncludeDerived] = useState(false);
  const [preview, setPreview] = useState<TierItemOutcome[] | null>(null);
  const [decided, setDecided] = useState(0);
  // One id per mount: the caller mounts the dialog per opening, so a retried confirm
  // reuses the bulk while the next opening is a new request.
  const [requestId] = useState(newRequestId);

  const tooMany = assetIds.length > BULK_TIER_MAX;
  const selector: TierSelector = advanced ? { storageClass } : { tier };
  const selectorKey = `${advanced ? storageClass : tier}|${includeDerived}|${assetIds.join(',')}`;

  // Every change of selection re-previews, so the user confirms what they see. A large
  // selection is decided a chunk at a time; a change mid-way stops the old preview.
  useEffect(() => {
    if (!isOpen || tooMany || assetIds.length === 0) return;
    const signal = { cancelled: false };
    previewBulkTier(
      { assetIds, selector, includeDerived },
      {
        signal,
        onProgress: (n) => {
          if (!signal.cancelled) setDecided(n);
        },
      }
    )
      .then((items) => {
        if (!signal.cancelled) setPreview(items);
      })
      .catch((error: unknown) => {
        logger.error('[BulkStorageTierDialog] preview failed', { error });
        if (!signal.cancelled) toast.error(t('DETAIL.SHELL.FILES.TIER_DIALOG.PREVIEW_FAILED'));
      });
    return () => {
      signal.cancelled = true;
      // The next run (or a close) starts from an empty preview.
      setPreview(null);
      setDecided(0);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- selectorKey captures every input
  }, [isOpen, selectorKey, tooMany]);

  const items = preview ?? [];
  const count = (outcome: string) => items.filter((i) => i.outcome === outcome).length;
  const queuedFiles = count('queued');
  const canConfirm = !tooMany && !bulkMutation.isPending && queuedFiles > 0;

  const confirm = async () => {
    try {
      const data = await bulkMutation.mutateAsync({
        requestId,
        assetIds,
        selector,
        includeDerived,
      });
      if (data.reused) toast.info(t('BULK_TIER_DIALOG.REUSED_TOAST'));
      else toast.success(t('BULK_TIER_DIALOG.QUEUED_TOAST', { count: assetIds.length }));
      onClose();
    } catch (error) {
      logger.error('[BulkStorageTierDialog] placement failed', { error });
      toast.error(t('DETAIL.SHELL.FILES.TIER_DIALOG.FAILED'));
    }
  };

  const title = t('BULK_TIER_DIALOG.TITLE', { count: assetIds.length });

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md" aria-label={title}>
      <div className="flex flex-col gap-4" data-testid="bulk-storage-tier-dialog">
        <h2 className="flex items-center gap-2 text-base font-semibold text-text">
          <Database size={16} aria-hidden="true" />
          {title}
        </h2>

        <TierSelectorFields
          tier={tier}
          onTierChange={setTier}
          advanced={advanced}
          onAdvancedChange={setAdvanced}
          storageClass={storageClass}
          onStorageClassChange={setStorageClass}
          includeDerived={includeDerived}
          onIncludeDerivedChange={setIncludeDerived}
        />

        <section aria-live="polite" data-testid="tier-preview">
          {tooMany ? (
            <p className="text-sm text-danger" data-testid="bulk-tier-too-many">
              {t('BULK_TIER_DIALOG.TOO_MANY', { count: assetIds.length, max: BULK_TIER_MAX })}
            </p>
          ) : preview == null ? (
            <span className="flex items-center gap-2 text-sm text-text-secondary">
              <Spinner size="sm" />
              {assetIds.length > BULK_TIER_PREVIEW_MAX
                ? t('BULK_TIER_DIALOG.PREVIEW_PROGRESS', {
                    decided,
                    count: assetIds.length,
                  })
                : t('DETAIL.SHELL.FILES.TIER_DIALOG.PREVIEWING')}
            </span>
          ) : (
            <div className="flex flex-col gap-2">
              <p className="text-sm text-text" data-testid="bulk-tier-summary">
                {[
                  t('BULK_TIER_DIALOG.SUMMARY_QUEUED', { count: queuedFiles }),
                  t('BULK_TIER_DIALOG.SUMMARY_ALREADY', {
                    count: count('already_in_class') + count('already_readable'),
                  }),
                  t('BULK_TIER_DIALOG.SUMMARY_REFUSED', { count: count('refused') }),
                ].join(' · ')}
              </p>
              <ul className="max-h-64 divide-y divide-border overflow-y-auto rounded-md border border-border text-sm">
                {items.slice(0, PREVIEW_ROWS_SHOWN).map((item) => (
                  <PreviewRow
                    key={`${item.assetId}/${item.representationId}`}
                    item={item}
                    label={names?.[item.assetId] ?? item.assetId}
                  />
                ))}
                {items.length > PREVIEW_ROWS_SHOWN && (
                  <li className="p-2 text-text-secondary" data-testid="bulk-tier-more-rows">
                    {t('BULK_TIER_DIALOG.MORE_ROWS', { count: items.length - PREVIEW_ROWS_SHOWN })}
                  </li>
                )}
                {items.length === 0 && (
                  <li className="p-2 text-text-secondary">
                    {t('DETAIL.SHELL.FILES.TIER_DIALOG.NOTHING_TO_MOVE')}
                  </li>
                )}
              </ul>
            </div>
          )}
        </section>

        <footer className="flex justify-end gap-2">
          <Button size="sm" variant="secondary" onPress={onClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            size="sm"
            variant="primary"
            isDisabled={!canConfirm}
            onPress={confirm}
            data-testid="tier-confirm"
          >
            {t('DETAIL.SHELL.FILES.TIER_DIALOG.CONFIRM', { count: queuedFiles })}
          </Button>
        </footer>
      </div>
    </Dialog>
  );
}
