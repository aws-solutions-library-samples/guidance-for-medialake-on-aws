/**
 * CardStatusChip — the single priority status chip (top-left of media).
 *
 * Colors come exclusively from the derived --card-status-* tokens
 * (deriveCardExtensionTokens in config/theme-resolver.ts), so every
 * theme × mode meets AA without per-theme tuning. archived/deleted use
 * the muted surface pair.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import type { AssetStatus } from '@/features/asset-detail/types/asset.types';
import { resolveStatusChip, CHIP_LABEL_KEYS, type ChipKind } from '../status/statusChip';

const CHIP_CLASSES: Record<ChipKind, string> = {
  restricted: 'bg-card-status-restricted text-card-status-restricted-text',
  processing: 'bg-card-status-processing text-card-status-processing-text',
  receiving: 'bg-card-status-processing text-card-status-processing-text',
  failed: 'bg-card-status-failed text-card-status-failed-text',
  pending: 'bg-card-status-pending text-card-status-pending-text',
  archived: 'bg-[var(--surface-bg)] text-[var(--color-text-secondary)]',
  deleted: 'bg-[var(--surface-bg)] text-[var(--color-text-secondary)]',
};

export interface CardStatusChipProps {
  status?: AssetStatus;
  /** The asset's effective storage status; ``receiving`` shows the Uploading chip. */
  storageStatus?: string | null;
  className?: string;
}

export function CardStatusChip({ status, storageStatus, className }: CardStatusChipProps) {
  const { t } = useI18n('assets');
  const kind = resolveStatusChip(status, storageStatus);
  if (!kind) return null;

  return (
    <span
      className={clsx(
        'pointer-events-none absolute left-2 top-2 z-10',
        'inline-flex items-center rounded-md px-1.5 py-0.5',
        'text-[10px] font-semibold uppercase tracking-wide',
        'backdrop-blur-sm',
        CHIP_CLASSES[kind],
        className
      )}
      data-slot="card-status-chip"
      data-status-kind={kind}
    >
      {t(CHIP_LABEL_KEYS[kind])}
    </span>
  );
}
