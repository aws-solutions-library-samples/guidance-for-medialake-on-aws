/**
 * StorageTierDialog — "Move to tier…".
 *
 * Picks a storage tier (online / nearline / offline) or, behind Advanced, an exact S3
 * class, previews the placement with `dryRun` (every file with its current and target
 * class and the cost warnings), and only then confirms. Asset-level by default moves the
 * source representations; `includeDerived` takes the proxies too. Hidden without
 * `assets:tier`; the caller gates it.
 */

import { useEffect, useState } from 'react';
import { AlertTriangle, Database } from 'lucide-react';
import { Button } from '@/config/design-system';
import {
  Checkbox,
  Dialog,
  Radio,
  RadioGroup,
  Select,
  SelectItem,
  Spinner,
} from '@/shared/components/ui/primitives';
import { toast } from '@/shared/toast';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import {
  SELECTABLE_STORAGE_CLASSES,
  useTierAsset,
  type StorageClass,
  type StorageTier,
  type TierItemOutcome,
  type TierResponse,
  type TierSelector,
} from '../../../api/storageTiering';

const TIERS: StorageTier[] = ['online', 'nearline', 'offline'];

export interface StorageTierDialogProps {
  isOpen: boolean;
  onClose: () => void;
  assetId: string;
  /** One representation, or the whole asset when absent. */
  representationId?: string;
  /** The deck or asset name, for the title. */
  subjectName: string;
  /** The connector's tier → class mapping, when known (shown beside each tier). */
  classes?: Partial<Record<StorageTier, string>>;
}

export function StorageTierDialog({
  isOpen,
  onClose,
  assetId,
  representationId,
  subjectName,
  classes,
}: StorageTierDialogProps) {
  const { t } = useI18n(['assets', 'common']);
  const tierMutation = useTierAsset(assetId);
  const [tier, setTier] = useState<StorageTier>('offline');
  const [advanced, setAdvanced] = useState(false);
  const [storageClass, setStorageClass] = useState<StorageClass>('DEEP_ARCHIVE');
  const [includeDerived, setIncludeDerived] = useState(false);
  const [preview, setPreview] = useState<TierResponse | null>(null);

  const selector: TierSelector = advanced ? { storageClass } : { tier };
  const selectorKey = `${advanced ? storageClass : tier}|${includeDerived}|${representationId ?? ''}`;

  // Every change of selection re-previews, so the user always confirms what they see.
  useEffect(() => {
    if (!isOpen) return;
    let cancelled = false;
    tierMutation
      .mutateAsync({ selector, includeDerived, dryRun: true, representationId })
      .then((data) => {
        if (!cancelled) setPreview(data);
      })
      .catch((error: unknown) => {
        logger.error('[StorageTierDialog] preview failed', { error });
        if (!cancelled) toast.error(t('DETAIL.SHELL.FILES.TIER_DIALOG.PREVIEW_FAILED'));
      });
    return () => {
      cancelled = true;
      // The next run (or a close) starts from an empty preview.
      setPreview(null);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- selectorKey captures every input
  }, [isOpen, selectorKey]);

  const queued = preview?.items.filter((i) => i.outcome === 'queued') ?? [];
  const canConfirm = preview != null && queued.length > 0 && !tierMutation.isPending;

  const confirm = async () => {
    try {
      const data = await tierMutation.mutateAsync({ selector, includeDerived, representationId });
      const n = data.items.filter((i) => i.outcome === 'queued').length;
      toast.success(t('DETAIL.SHELL.FILES.TIER_DIALOG.QUEUED_TOAST', { count: n }));
      onClose();
    } catch (error) {
      logger.error('[StorageTierDialog] placement failed', { error });
      toast.error(t('DETAIL.SHELL.FILES.TIER_DIALOG.FAILED'));
    }
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="md"
      aria-label={t('DETAIL.SHELL.FILES.TIER_DIALOG.TITLE', { name: subjectName })}
    >
      <div className="flex flex-col gap-4" data-testid="storage-tier-dialog">
        <h2 className="flex items-center gap-2 text-base font-semibold text-text">
          <Database size={16} aria-hidden="true" />
          {t('DETAIL.SHELL.FILES.TIER_DIALOG.TITLE', { name: subjectName })}
        </h2>

        <TierSelectorFields
          tier={tier}
          onTierChange={setTier}
          advanced={advanced}
          onAdvancedChange={setAdvanced}
          storageClass={storageClass}
          onStorageClassChange={setStorageClass}
          includeDerived={representationId ? undefined : includeDerived}
          onIncludeDerivedChange={setIncludeDerived}
          classes={classes}
        />

        <section aria-live="polite" data-testid="tier-preview">
          {preview == null ? (
            <span className="flex items-center gap-2 text-sm text-text-secondary">
              <Spinner size="sm" />
              {t('DETAIL.SHELL.FILES.TIER_DIALOG.PREVIEWING')}
            </span>
          ) : (
            <ul className="divide-y divide-border rounded-md border border-border text-sm">
              {preview.items.map((item) => (
                <PreviewRow key={item.representationId} item={item} />
              ))}
              {preview.items.length === 0 && (
                <li className="p-2 text-text-secondary">
                  {t('DETAIL.SHELL.FILES.TIER_DIALOG.NOTHING_TO_MOVE')}
                </li>
              )}
            </ul>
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
            {t('DETAIL.SHELL.FILES.TIER_DIALOG.CONFIRM', { count: queued.length })}
          </Button>
        </footer>
      </div>
    </Dialog>
  );
}

export interface TierSelectorFieldsProps {
  tier: StorageTier;
  onTierChange: (tier: StorageTier) => void;
  advanced: boolean;
  onAdvancedChange: (advanced: boolean) => void;
  storageClass: StorageClass;
  onStorageClassChange: (storageClass: StorageClass) => void;
  /** Absent hides the checkbox (a single representation has nothing derived to add). */
  includeDerived?: boolean;
  onIncludeDerivedChange: (includeDerived: boolean) => void;
  classes?: Partial<Record<StorageTier, string>>;
}

/** The tier (or, behind Advanced, exact class) picker both move dialogs share. */
export function TierSelectorFields({
  tier,
  onTierChange,
  advanced,
  onAdvancedChange,
  storageClass,
  onStorageClassChange,
  includeDerived,
  onIncludeDerivedChange,
  classes,
}: TierSelectorFieldsProps) {
  const { t } = useI18n('assets');
  return (
    <>
      {!advanced ? (
        <RadioGroup
          label={t('DETAIL.SHELL.FILES.TIER_DIALOG.TIER_LABEL')}
          value={tier}
          onChange={(value) => onTierChange(value as StorageTier)}
        >
          {TIERS.map((option) => (
            <Radio key={option} value={option} data-testid={`tier-option-${option}`}>
              <span className="flex flex-col">
                <span className="font-medium">{t(`STORAGE_TIER.${option.toUpperCase()}`)}</span>
                <span className="text-xs text-text-secondary">
                  {t(`STORAGE_TIER.${option.toUpperCase()}_HINT`)}
                  {classes?.[option] ? ` · ${classes[option]}` : ''}
                </span>
              </span>
            </Radio>
          ))}
        </RadioGroup>
      ) : (
        <div className="space-y-1.5">
          <span className="text-sm font-medium text-text">
            {t('DETAIL.SHELL.FILES.TIER_DIALOG.CLASS_LABEL')}
          </span>
          <Select
            items={SELECTABLE_STORAGE_CLASSES.map((c) => ({ id: c, name: c }))}
            selectedKey={storageClass}
            onSelectionChange={(k) => onStorageClassChange(k as StorageClass)}
            aria-label={t('DETAIL.SHELL.FILES.TIER_DIALOG.CLASS_LABEL')}
            data-testid="tier-class-select"
          >
            {(item: { id: string; name: string }) => (
              <SelectItem id={item.id}>{item.name}</SelectItem>
            )}
          </Select>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-4">
        <Checkbox
          isSelected={advanced}
          onChange={onAdvancedChange}
          data-testid="tier-advanced-toggle"
        >
          {t('DETAIL.SHELL.FILES.TIER_DIALOG.ADVANCED')}
        </Checkbox>
        {includeDerived !== undefined && (
          <Checkbox
            isSelected={includeDerived}
            onChange={onIncludeDerivedChange}
            data-testid="tier-include-derived"
          >
            {t('DETAIL.SHELL.FILES.TIER_DIALOG.INCLUDE_DERIVED')}
          </Checkbox>
        )}
      </div>
    </>
  );
}

/** One file's decision; `label` names the asset when several are previewed together. */
export function PreviewRow({ item, label }: { item: TierItemOutcome; label?: string }) {
  const { t } = useI18n('assets');
  return (
    <li className="flex flex-col gap-1 p-2" data-testid={`tier-preview-${item.representationId}`}>
      <span className="flex items-center justify-between gap-2">
        <span className="font-medium text-text">
          {label ? `${label} · ${item.representationId}` : item.representationId}
        </span>
        <span className="text-xs text-text-secondary">
          {item.currentStorageClass} → {item.targetStorageClass}
        </span>
      </span>
      <span
        className={
          item.outcome === 'refused'
            ? 'text-xs text-danger'
            : item.outcome === 'already_in_class'
              ? 'text-xs text-text-tertiary'
              : 'text-xs text-success'
        }
      >
        {t(`DETAIL.SHELL.FILES.TIER_DIALOG.OUTCOME_${item.outcome.toUpperCase()}`)}
        {item.reason ? ` · ${item.reason}` : ''}
      </span>
      {item.warnings.map((warning) => (
        <span key={warning.code} className="flex items-center gap-1 text-xs text-warning">
          <AlertTriangle size={11} aria-hidden="true" />
          {warning.message}
        </span>
      ))}
    </li>
  );
}
