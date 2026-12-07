/**
 * Status chip resolution — one PRIORITY chip per card, or none.
 *
 * Maps the 11-value AssetStatus union onto the card chip kinds. Statuses
 * that represent "normal, browsable" states (draft/active/published/
 * approved) render no chip at all — the chip exists to flag exceptions.
 *
 * Pure module — no React.
 */

import type { AssetStatus } from '@/features/asset-detail/types/asset.types';

export type ChipKind =
  | 'restricted'
  | 'processing'
  | 'receiving'
  | 'failed'
  | 'pending'
  | 'archived'
  | 'deleted';

/** The storage rollup of an asset whose upload is still arriving (S3 GetPart first-part
 *  intake): the asset exists and is catalogued, but only its first part has landed. */
export const RECEIVING_STORAGE_STATUS = 'receiving';

/**
 * Priority mapping — a status resolves to at most one chip.
 *
 * quarantined → restricted · error → failed · uploading|processing →
 * processing · in_review → pending · archived/deleted → muted chips ·
 * draft|active|published|approved → null (no chip).
 *
 * ``storageStatus`` is the asset's effective storage status. ``receiving`` (an upload
 * still in progress) outranks every browsable status, because the asset LOOKS ready
 * (status ``active``) while its bytes are incomplete; quarantine and error still win,
 * as they say something worse about the asset.
 */
export function resolveStatusChip(
  status: AssetStatus | undefined,
  storageStatus?: string | null
): ChipKind | null {
  if (status !== 'quarantined' && status !== 'error' && status !== 'deleted') {
    if (storageStatus === RECEIVING_STORAGE_STATUS) return 'receiving';
  }
  switch (status) {
    case 'quarantined':
      return 'restricted';
    case 'error':
      return 'failed';
    case 'uploading':
    case 'processing':
      return 'processing';
    case 'in_review':
      return 'pending';
    case 'archived':
      return 'archived';
    case 'deleted':
    case 'trashed':
    case 'purging':
      return 'deleted';
    default:
      return null;
  }
}

/** i18n keys (assets namespace) per chip kind. */
export const CHIP_LABEL_KEYS: Record<ChipKind, string> = {
  restricted: 'STATUS.RESTRICTED',
  processing: 'STATUS.PROCESSING',
  receiving: 'STATUS.RECEIVING',
  failed: 'STATUS.FAILED',
  pending: 'STATUS.PENDING_APPROVAL',
  archived: 'STATUS.ARCHIVED',
  deleted: 'STATUS.DELETED',
};
