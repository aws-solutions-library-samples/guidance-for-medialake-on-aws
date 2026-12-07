/**
 * Status chip resolution — full priority table.
 *
 * Every AssetStatus maps to exactly one expected ChipKind (or null for
 * normal browsable states). This table IS the contract — a new status
 * added to the union fails compilation here until mapped.
 */

import { describe, it, expect } from 'vitest';
import type { AssetStatus } from '@/features/asset-detail/types/asset.types';
import { resolveStatusChip, CHIP_LABEL_KEYS, type ChipKind } from '../status/statusChip';

const TABLE: Record<AssetStatus, ChipKind | null> = {
  draft: null,
  uploading: 'processing',
  processing: 'processing',
  active: null,
  published: null,
  in_review: 'pending',
  approved: null,
  quarantined: 'restricted',
  archived: 'archived',
  deleted: 'deleted',
  trashed: 'deleted',
  purging: 'deleted',
  error: 'failed',
};

describe('resolveStatusChip', () => {
  it.each(Object.entries(TABLE))('%s → %s', (status, expected) => {
    expect(resolveStatusChip(status as AssetStatus)).toBe(expected);
  });

  it('undefined status renders no chip', () => {
    expect(resolveStatusChip(undefined)).toBeNull();
  });

  it('every chip kind has an i18n label key', () => {
    const kinds = new Set(Object.values(TABLE).filter((k): k is ChipKind => k !== null));
    for (const kind of kinds) {
      expect(CHIP_LABEL_KEYS[kind]).toMatch(/^STATUS\./);
    }
  });
});

describe('resolveStatusChip — upload in progress', () => {
  // An asset registered from the first part of its upload is `active` (it is catalogued)
  // while its storage is `receiving`, so without the storage status it looked ready.
  it.each(['active', 'draft', 'published', 'approved', 'processing', 'in_review', 'archived'])(
    '%s + receiving → receiving',
    (status) => {
      expect(resolveStatusChip(status as AssetStatus, 'receiving')).toBe('receiving');
    }
  );

  it.each([
    ['quarantined', 'restricted'],
    ['error', 'failed'],
    ['deleted', 'deleted'],
  ])('%s outranks receiving (%s)', (status, expected) => {
    expect(resolveStatusChip(status as AssetStatus, 'receiving')).toBe(expected);
  });

  it('any other storage status leaves the status mapping alone', () => {
    expect(resolveStatusChip('active', 'available')).toBeNull();
    expect(resolveStatusChip('active', null)).toBeNull();
    expect(resolveStatusChip(undefined, 'receiving')).toBe('receiving');
  });

  it('has a label key', () => {
    expect(CHIP_LABEL_KEYS.receiving).toBe('STATUS.RECEIVING');
  });
});
